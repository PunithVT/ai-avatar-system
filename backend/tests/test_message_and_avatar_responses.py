"""Bounds on what a client may store, and avatar URLs a browser can open."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

import app.websocket as wsmod
from app.api.v1 import avatars
from app.models import Avatar, Session
from app.schemas import MAX_TEXT_INPUT_LEN, MessageResponse, SessionCreate

AVATAR_ID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
async def avatar(db_session, test_user):
    row = Avatar(
        id=AVATAR_ID,
        user_id=test_user.id,
        name="A",
        image_url=f"https://bucket/avatars/{AVATAR_ID}/image.jpg",
        thumbnail_url=f"https://bucket/avatars/{AVATAR_ID}/thumbnail.jpg",
        s3_key=f"avatars/{AVATAR_ID}/image.jpg",
        status="ready",
    )
    db_session.add(row)
    db_session.add(Session(id="s1", user_id=test_user.id, avatar_id=AVATAR_ID, status="active"))
    await db_session.commit()
    return row


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({"content": "x" * MAX_TEXT_INPUT_LEN}, 201),
        ({"content": "x" * (MAX_TEXT_INPUT_LEN + 1)}, 422),
        ({"content": ""}, 422),
        ({"content": "hi", "content_type": "audio"}, 201),
        ({"content": "hi", "content_type": "y" * 100}, 422),
    ],
)
async def test_rest_messages_are_bounded(
    client: AsyncClient, avatar, auth_headers, extra, expected
):
    r = await client.post(
        "/api/v1/messages/send", headers=auth_headers, json={"session_id": "s1", **extra}
    )
    assert r.status_code == expected, r.text[:200]


def test_both_message_paths_share_one_limit_and_replies_have_none():
    assert wsmod.MAX_TEXT_INPUT_LEN is MAX_TEXT_INPUT_LEN
    assert not MessageResponse.model_fields["content"].metadata


def test_session_settings_are_bounded():
    assert SessionCreate(avatar_id="a", settings={"language": "en"}).settings == {"language": "en"}
    with pytest.raises(ValueError):
        SessionCreate(avatar_id="a", settings={"k": "x" * 10_000})


# ── avatar URLs ──────────────────────────────────────────────────────────
@pytest.fixture
def signed(monkeypatch):
    """Storage whose plain URLs a browser cannot open, as on S3."""
    ttls = []

    async def serving_url(key, ttl_seconds=3600):
        ttls.append(ttl_seconds)
        return f"https://signed/{key}?sig=1"

    async def upload_file(data, key, content_type="", metadata=None):
        return f"https://bucket/{key}"

    monkeypatch.setattr(avatars.storage_service, "serving_url", serving_url)
    monkeypatch.setattr(avatars.storage_service, "upload_file", upload_file)
    return ttls


def _assert_signed(body: dict, avatar_id: str = AVATAR_ID) -> None:
    assert body["image_url"] == f"https://signed/avatars/{avatar_id}/image.jpg?sig=1"
    assert body["thumbnail_url"] == f"https://signed/avatars/{avatar_id}/thumbnail.jpg?sig=1"


async def test_every_avatar_endpoint_returns_urls_that_open(
    client: AsyncClient, db_session, avatar, auth_headers, signed, monkeypatch
):
    base = f"/api/v1/avatars/{AVATAR_ID}"
    _assert_signed((await client.get("/api/v1/avatars/", headers=auth_headers)).json()[0])
    _assert_signed((await client.get(base, headers=auth_headers)).json())
    _assert_signed((await client.put(f"{base}/voice", headers=auth_headers)).json())
    r = await client.patch(f"{base}/metadata", headers=auth_headers, json={"personality": "kind"})
    _assert_signed(r.json())
    r = await client.patch(f"{base}/name", headers=auth_headers, json={"name": "B"})
    _assert_signed(r.json())

    async def process(_src, out):
        with open(out, "wb") as f:
            f.write(b"jpeg")
        return out, {}

    monkeypatch.setattr(avatars.avatar_processor, "process_image", process)
    r = await client.post(
        "/api/v1/avatars/upload",
        headers=auth_headers,
        files={"file": ("f.jpg", b"\xff\xd8", "image/jpeg")},
        data={"name": "Face"},
    )
    assert r.status_code == 201, r.text
    _assert_signed(r.json(), r.json()["id"])

    assert min(signed) >= 12 * 3600, "a tab left open must not lose its pictures"
    stored = (await db_session.execute(select(Avatar.image_url, Avatar.thumbnail_url))).all()
    assert len(stored) == 2
    assert all(url.startswith("https://bucket/") for row in stored for url in row)


async def test_an_unusual_storage_key_falls_back_to_the_image(
    client: AsyncClient, db_session, avatar, auth_headers, signed
):
    avatar.s3_key = "legacy/face.png"
    await db_session.commit()
    body = (await client.get(f"/api/v1/avatars/{AVATAR_ID}", headers=auth_headers)).json()
    assert body["image_url"] == body["thumbnail_url"] == "https://signed/legacy/face.png?sig=1"
