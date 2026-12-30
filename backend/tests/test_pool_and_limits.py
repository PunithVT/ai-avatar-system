"""
What one user can take from everyone else: pooled database connections, the
event loop, and rate-limit allowances.
"""

import asyncio
import time

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.api.v1 import avatars, conversations, users, voices
from app.database import Base, get_db
from app.models import Avatar, Conversation, Message, Session, User
from app.tokens import create_access_token
from app.user_limits import ConcurrentLimit
from main import app

AVATAR_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
async def pooled(tmp_path):
    """The real app on a real connection pool, one session per request."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'pool.db'}",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=2,
        max_overflow=0,
        pool_timeout=2,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    async with sm() as db:
        db.add(
            User(
                id="u1",
                email="u1@example.com",
                username="u1user",
                hashed_password=users.get_password_hash("old-password-1"),
            )
        )
        db.add(
            Avatar(
                id=AVATAR_ID,
                user_id="u1",
                name="A",
                image_url="http://x/i.jpg",
                s3_key=f"avatars/{AVATAR_ID}/image.jpg",
                status="ready",
            )
        )
        await db.flush()
        db.add(Session(id="s1", user_id="u1", avatar_id=AVATAR_ID, status="active"))
        await db.flush()
        db.add(Message(session_id="s1", role="user", content="hello"))
        db.add(Conversation(id="c1", session_id="s1", title="Hi"))
        await db.commit()

    async def _get_db():
        async with sm() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u1'})}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=headers
    ) as client:
        yield client, engine, sm
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
def held(pooled):
    """Connections checked out at the moment each slow call was running."""
    _, engine, _ = pooled
    seen: list[int] = []
    return seen, lambda: seen.append(engine.pool.checkedout())


async def test_summarize_holds_no_connection_during_the_llm_call(pooled, held, monkeypatch):
    client, _, _ = pooled
    seen, record = held

    async def llm(**_):
        record()
        return " A summary. "

    monkeypatch.setattr(conversations.llm_service, "generate_response", llm)
    r = await client.post("/api/v1/conversations/c1/summarize")
    assert r.status_code == 200, r.text
    assert r.json()["summary"] == "A summary."
    assert seen == [0]
    listed = (await client.get("/api/v1/conversations/")).json()
    assert listed[0]["summary"] == "A summary."


async def test_summarize_of_a_conversation_deleted_meanwhile_is_404(pooled, monkeypatch):
    client, _, sm = pooled

    async def llm(**_):
        async with sm() as db:
            await db.execute(delete(Conversation).where(Conversation.id == "c1"))
            await db.commit()
        return "too late"

    monkeypatch.setattr(conversations.llm_service, "generate_response", llm)
    r = await client.post("/api/v1/conversations/c1/summarize")
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("change", ["delete", "edit"])
async def test_a_summary_of_a_message_changed_meanwhile_is_not_kept(pooled, monkeypatch, change):
    """Deleted has to mean the avatar no longer knows it."""
    client, _, sm = pooled
    async with sm() as db:
        message_id = (await db.execute(select(Message.id))).scalar_one()
    url = f"/api/v1/messages/{message_id}"

    async def llm(**_):
        r = await (
            client.delete(url)
            if change == "delete"
            else client.patch(url, json={"content": "something else"})
        )
        assert r.is_success, r.text
        return "They said hello."

    monkeypatch.setattr(conversations.llm_service, "generate_response", llm)
    r = await client.post("/api/v1/conversations/c1/summarize")
    assert r.status_code == 409, r.text
    async with sm() as db:
        assert (await db.execute(select(Conversation.summary))).scalar_one() is None


async def test_voice_preview_holds_no_connection_during_synthesis(
    pooled, held, monkeypatch, tmp_path
):
    from app.services.tts import tts_service

    client, _, _ = pooled
    seen, record = held
    wav = tmp_path / "v.wav"
    wav.write_bytes(b"x")

    async def index():
        return [{"id": "v1", "user_id": "u1", "wav_path": str(wav)}]

    async def synthesize(**_):
        record()
        return b"RIFF"

    monkeypatch.setattr(voices, "_load_index", index)
    monkeypatch.setattr(tts_service, "synthesize_bytes", synthesize)
    r = await client.post("/api/v1/voices/v1/synthesize")
    assert r.status_code == 200, r.text
    assert seen == [0]


async def test_voice_clone_holds_no_connection_while_decoding(pooled, held, monkeypatch, tmp_path):
    client, _, _ = pooled
    seen, record = held

    def store(audio_bytes, wav_path):
        record()
        return 12.0

    monkeypatch.setattr(voices, "_store_reference", store)
    monkeypatch.setattr(voices, "VOICE_INDEX", tmp_path / "index.json")
    r = await client.post(
        "/api/v1/voices/clone",
        files={"audio": ("a.wav", b"x" * 2000, "audio/wav")},
        data={"name": "Mine"},
    )
    assert r.status_code == 200, r.text
    assert seen == [0]


async def test_avatar_upload_holds_no_connection_while_processing(pooled, held, monkeypatch):
    client, _, _ = pooled
    seen, record = held

    async def process(_src, out):
        record()
        with open(out, "wb") as f:
            f.write(b"jpeg")
        return out, {}

    async def upload(_data, key, content_type="", metadata=None):
        record()
        return f"http://store/{key}"

    monkeypatch.setattr(avatars.avatar_processor, "process_image", process)
    monkeypatch.setattr(avatars.storage_service, "upload_file", upload)
    r = await client.post(
        "/api/v1/avatars/upload",
        files={"file": ("f.jpg", b"\xff\xd8", "image/jpeg")},
        data={"name": "Face"},
    )
    assert r.status_code == 201, r.text
    assert seen == [0, 0, 0]


@pytest.mark.parametrize("endpoint", ["login", "register", "change"])
async def test_password_hashing_blocks_neither_the_pool_nor_the_event_loop(
    pooled, held, monkeypatch, endpoint
):
    client, _, _ = pooled
    seen, record = held

    def slow(result):
        def _hash(*_):
            record()
            time.sleep(1.0)
            return result

        return _hash

    monkeypatch.setattr(users, "verify_password", slow(True))
    monkeypatch.setattr(users, "get_password_hash", slow("hash"))

    longest = 0.0

    async def heartbeat():
        nonlocal longest
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.005)
            longest = max(longest, time.monotonic() - before)

    beat = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    if endpoint == "login":
        r = await client.post(
            "/api/v1/users/login", data={"username": "u1@example.com", "password": "whatever-1"}
        )
    elif endpoint == "register":
        r = await client.post(
            "/api/v1/users/register",
            json={"email": "n@example.com", "username": "newbie", "password": "whatever-1"},
        )
    else:
        r = await client.put(
            "/api/v1/users/me",
            json={"password": "whatever-1", "current_password": "old-password-1"},
        )
    beat.cancel()
    assert r.status_code < 300, r.text
    assert seen == [0] * (2 if endpoint == "change" else 1)
    assert longest < 0.8, f"the event loop stalled for {longest:.2f}s"


async def test_a_registration_sent_twice_at_once_is_a_conflict_not_a_crash(pooled):
    client, _, _ = pooled
    body = {"email": "twice@example.com", "username": "twice", "password": "whatever-1"}
    replies = await asyncio.gather(
        *(client.post("/api/v1/users/register", json=body) for _ in range(2))
    )
    assert sorted(r.status_code for r in replies) == [201, 409]


def test_concurrent_limit_is_per_user_and_released():
    limit = ConcurrentLimit(1)
    with limit.slot("a"):
        with limit.slot("b"):
            pass
        with pytest.raises(HTTPException) as exc, limit.slot("a"):
            pass
        assert exc.value.status_code == 429
    with pytest.raises(RuntimeError), limit.slot("a"):
        raise RuntimeError
    with limit.slot("a"):
        pass
    assert limit._running == {}


async def test_one_user_cannot_pile_up_summaries(pooled, monkeypatch):
    client, _, _ = pooled
    release = asyncio.Event()

    async def llm(**_):
        await release.wait()
        return "s"

    monkeypatch.setattr(conversations.llm_service, "generate_response", llm)
    calls = [
        asyncio.create_task(client.post("/api/v1/conversations/c1/summarize")) for _ in range(3)
    ]
    done, _ = await asyncio.wait(calls, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    assert [t.result().status_code for t in done] == [429]
    release.set()
    assert sorted(r.status_code for r in await asyncio.gather(*calls)) == [200, 200, 429]


# ── sign-in rate limit ───────────────────────────────────────────────────
@pytest.fixture
async def limited(monkeypatch):
    from fastapi import FastAPI

    from app.middleware.rate_limiter import RateLimitMiddleware, cache_service

    monkeypatch.setattr(cache_service, "redis", None)
    small = FastAPI()
    small.add_middleware(
        RateLimitMiddleware, rate_per_minute=5, rate_per_hour=100, auth_rate_per_minute=2
    )

    @small.api_route("/{path:path}", methods=["GET", "POST"])
    async def anything(path: str):
        return {}

    async with AsyncClient(transport=ASGITransport(app=small), base_url="http://t") as c:
        yield c


@pytest.mark.parametrize("path", ["login", "register", "guest", "login/"])
async def test_a_token_buys_no_extra_sign_in_attempts(limited, path):
    codes = []
    for n in range(4):
        token = create_access_token(data={"sub": f"guest-{n}"})
        r = await limited.post(
            f"/api/v1/users/{path}", headers={"Authorization": f"Bearer {token}"}
        )
        codes.append(r.status_code)
    assert codes == [200, 200, 429, 429]
    assert r.headers["X-RateLimit-Limit"] == "2"


async def test_ordinary_traffic_and_sign_ins_do_not_share_an_allowance(limited):
    for _ in range(5):
        assert (await limited.get("/api/v1/avatars/")).status_code == 200
    assert (await limited.get("/api/v1/avatars/")).status_code == 429
    r = await limited.post("/api/v1/users/login")
    assert r.status_code == 200
    assert r.headers["X-RateLimit-Limit"] == "2"
