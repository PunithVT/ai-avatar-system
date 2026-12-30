"""
Who stays signed in, and for how long: guest renewal and retention, tokens
revoked by a password change, and accounts an operator deactivated.
"""

from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.websocket as wsmod
import main
from app.celery_app import _idle_guests
from app.config import settings
from app.models import Avatar, Message, Session, User
from app.tokens import create_access_token, decode_token, identity_from_token

OLD_PW = "testpassword123"  # conftest's test_user
NEW_PW = "a-brand-new-password"


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _guest(client: AsyncClient) -> str:
    token = (await client.post("/api/v1/users/guest")).json()["access_token"]
    client.cookies.clear()
    return token


def _lifetime(token: str) -> timedelta:
    expires = datetime.fromtimestamp(decode_token(token)["exp"], timezone.utc)
    return expires - datetime.now(timezone.utc)


# ── guest renewal ────────────────────────────────────────────────────────
async def test_a_guest_token_outlives_the_account_it_opens(client: AsyncClient):
    r = await client.post("/api/v1/users/guest")
    hours = settings.GUEST_RETENTION_HOURS + 24
    assert _lifetime(r.json()["access_token"]) > timedelta(hours=hours - 1)
    assert f"Max-Age={hours * 3600}" in r.headers["set-cookie"]


async def test_a_guest_renews_the_same_account(client: AsyncClient):
    token = await _guest(client)
    user_id = identity_from_token(token).user_id
    old = create_access_token({"sub": user_id}, expires_delta=timedelta(minutes=5))

    r = await client.post("/api/v1/users/refresh", headers=_bearer(old))

    assert r.status_code == 200, r.text
    assert set(r.json()) == {"access_token", "token_type"}
    renewed = r.json()["access_token"]
    assert identity_from_token(renewed).user_id == user_id
    assert _lifetime(renewed) > timedelta(hours=settings.GUEST_RETENTION_HOURS)
    assert renewed in r.headers["set-cookie"]


async def test_only_guests_can_renew(client: AsyncClient, auth_headers, monkeypatch):
    assert (await client.post("/api/v1/users/refresh")).status_code == 401
    r = await client.post("/api/v1/users/refresh", headers=auth_headers)
    assert r.status_code == 403
    assert "set-cookie" not in r.headers

    guest = _bearer(await _guest(client))
    monkeypatch.setattr(settings, "GUEST_ACCOUNTS_ENABLED", False)
    assert (await client.post("/api/v1/users/refresh", headers=guest)).status_code == 403


# ── guest retention ──────────────────────────────────────────────────────
async def _old_guest(db, uid: str, **kwargs) -> datetime:
    """A guest whose account, avatar and session are all long past retention."""
    old = datetime.now(timezone.utc) - timedelta(hours=settings.GUEST_RETENTION_HOURS * 3)
    db.add(
        User(
            id=uid,
            email=f"{uid}@guests.example.com",
            username=uid,
            hashed_password="*",
            is_guest=True,
            created_at=old,
            **kwargs,
        )
    )
    db.add(Avatar(id=f"av-{uid}", user_id=uid, name="a", image_url="u", s3_key="k", created_at=old))
    db.add(Session(id=f"s-{uid}", user_id=uid, avatar_id=f"av-{uid}", started_at=old))
    await db.commit()
    return old


async def _doomed(db) -> set:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.GUEST_RETENTION_HOURS)
    return set((await db.scalars(_idle_guests(cutoff))).all())


async def test_the_sweep_spares_every_kind_of_active_guest(db_session):
    now = datetime.now(timezone.utc)
    for uid in ("idle", "talks", "edits", "adds", "ended"):
        old = await _old_guest(db_session, uid)
    # Resumed an old session over the WebSocket: only messages are new.
    db_session.add(Message(session_id="s-talks", role="user", content="hi", created_at=now))
    db_session.add(Message(session_id="s-idle", role="user", content="hi", created_at=old))
    await db_session.execute(update(Avatar).where(Avatar.id == "av-edits").values(updated_at=now))
    db_session.add(Avatar(id="new", user_id="adds", name="a", image_url="u", s3_key="k"))
    await db_session.execute(update(Session).where(Session.id == "s-ended").values(ended_at=now))
    await db_session.commit()

    assert await _doomed(db_session) == {"idle"}


async def test_merely_using_the_api_keeps_a_guest(client: AsyncClient, db_session):
    """Reading history or managing voices leaves no rows behind."""
    await _old_guest(db_session, "reader")
    assert await _doomed(db_session) == {"reader"}

    headers = _bearer(create_access_token(data={"sub": "reader"}))
    assert (await client.get("/api/v1/sessions/", headers=headers)).status_code == 200

    assert await _doomed(db_session) == set()


async def test_guest_activity_is_not_written_on_every_request(client: AsyncClient, db_session):
    recent = datetime.now(timezone.utc) - timedelta(minutes=5)
    await _old_guest(db_session, "busy", updated_at=recent)
    headers = _bearer(create_access_token(data={"sub": "busy"}))
    await client.get("/api/v1/sessions/", headers=headers)
    seen = await db_session.scalar(select(User.updated_at).where(User.id == "busy"))
    assert seen.replace(tzinfo=timezone.utc) == recent


# ── password and email changes ───────────────────────────────────────────
async def test_a_password_change_revokes_every_older_token(
    client: AsyncClient, test_user, auth_headers
):
    r = await client.put(
        "/api/v1/users/me",
        headers=auth_headers,
        json={"password": NEW_PW, "current_password": OLD_PW},
    )
    assert r.status_code == 200, r.text
    fresh = r.json()["access_token"]
    assert fresh in r.headers["set-cookie"]
    client.cookies.clear()

    # `auth_headers` carries a token without a version, as all did before.
    assert (await client.get("/api/v1/users/me", headers=auth_headers)).status_code == 401
    assert (await client.get("/api/v1/users/me", headers=_bearer(fresh))).status_code == 200

    login = await client.post(
        "/api/v1/users/login", data={"username": test_user.email, "password": NEW_PW}
    )
    again = _bearer(login.json()["access_token"])
    client.cookies.clear()
    assert (await client.get("/api/v1/users/me", headers=again)).status_code == 200


async def test_other_updates_issue_no_token(client: AsyncClient, auth_headers):
    r = await client.put("/api/v1/users/me", headers=auth_headers, json={"full_name": "New"})
    assert r.json()["access_token"] is None
    assert "set-cookie" not in r.headers
    assert (await client.get("/api/v1/users/me", headers=auth_headers)).status_code == 200


async def test_a_guest_who_signs_up_gets_an_ordinary_token(client: AsyncClient):
    guest = await _guest(client)
    r = await client.put(
        "/api/v1/users/me",
        headers=_bearer(guest),
        json={"email": "signed-up@example.com", "password": NEW_PW},
    )
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    assert _lifetime(token) <= timedelta(hours=settings.JWT_EXPIRATION_HOURS)
    client.cookies.clear()
    assert (await client.get("/api/v1/users/me", headers=_bearer(guest))).status_code == 401
    assert (await client.get("/api/v1/users/me", headers=_bearer(token))).status_code == 200


@pytest.mark.parametrize("current", [None, "not-the-password"])
async def test_an_email_change_needs_the_current_password(
    client: AsyncClient, db_session, test_user, auth_headers, current
):
    body = {"email": "thief@example.com", "full_name": "Thief", "current_password": current}
    r = await client.put("/api/v1/users/me", headers=auth_headers, json=body)
    assert r.status_code == 403
    assert r.json()["detail"] == "Current password is incorrect"

    # Read from the database: nothing of a refused update may be saved.
    row = (
        await db_session.execute(select(User.email, User.full_name).where(User.id == test_user.id))
    ).one()
    assert tuple(row) == ("test@example.com", "Test User")


async def test_an_email_change_with_the_password_works(client: AsyncClient, auth_headers):
    r = await client.put(
        "/api/v1/users/me",
        headers=auth_headers,
        json={"email": "moved@example.com", "current_password": OLD_PW},
    )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "moved@example.com"


async def test_resending_the_same_email_needs_no_password(client: AsyncClient, auth_headers):
    r = await client.put(
        "/api/v1/users/me",
        headers=auth_headers,
        json={"email": "Test@Example.com", "full_name": "Renamed"},
    )
    assert r.status_code == 200, r.text


# ── open sockets ─────────────────────────────────────────────────────────
class FakeSocket:
    def __init__(self):
        self.codes: list[int] = []

    async def close(self, code: int = 1000):
        self.codes.append(code)


@pytest.fixture
def sockets(monkeypatch):
    """Two users connected, `u1` twice."""
    manager = wsmod.ConnectionManager()
    monkeypatch.setattr(wsmod, "websocket_manager", manager)

    def connect(session_id: str, user_id: str) -> FakeSocket:
        ws = FakeSocket()
        manager.active_connections[session_id] = ws
        manager.session_data[session_id] = {"user_id": user_id}
        return ws

    return manager, connect


async def test_a_password_change_closes_that_users_sockets(
    client: AsyncClient, test_user, auth_headers, sockets
):
    manager, connect = sockets
    first, second = connect("a", test_user.id), connect("b", test_user.id)
    other = connect("c", "someone-else")

    await client.put("/api/v1/users/me", headers=auth_headers, json={"full_name": "New"})
    assert first.codes == []

    r = await client.put(
        "/api/v1/users/me",
        headers=auth_headers,
        json={"password": NEW_PW, "current_password": OLD_PW},
    )
    assert r.status_code == 200, r.text
    # 1012, first: a code the client reconnects on. 4401 would sign it out.
    assert (first.codes[0], second.codes[0]) == (1012, 1012)
    assert other.codes == []
    assert set(manager.active_connections) == {"c"}


async def test_deactivating_an_account_closes_its_open_sockets(
    db_session, test_engine, test_user, sockets, monkeypatch
):
    monkeypatch.setattr(
        "app.database.AsyncSessionLocal", async_sessionmaker(test_engine, class_=AsyncSession)
    )
    manager, connect = sockets
    ws, other = connect("a", test_user.id), connect("b", "someone-else")
    assert await manager.drop_deactivated() == 0

    await db_session.execute(update(User).values(is_active=False))
    await db_session.commit()

    assert await manager.drop_deactivated() == 1
    assert ws.codes[0] == 4403
    assert other.codes == []


async def test_the_keepalive_loop_checks_for_deactivated_accounts(sockets, monkeypatch):
    import asyncio

    manager, _ = sockets
    checked = asyncio.Event()

    async def drop():
        checked.set()
        return 0

    monkeypatch.setattr(manager, "drop_deactivated", drop)
    monkeypatch.setattr(settings, "WS_PING_INTERVAL", 0.01)
    manager.start_cleanup_task()
    try:
        await asyncio.wait_for(checked.wait(), timeout=5)
    finally:
        await manager.stop_cleanup_task()


async def test_handshake_refuses_deactivated_accounts_and_revoked_tokens(
    db_session, test_engine, test_user, monkeypatch
):
    monkeypatch.setattr(
        main, "AsyncSessionLocal", async_sessionmaker(test_engine, class_=AsyncSession)
    )
    db_session.add(
        Avatar(id="av", user_id=test_user.id, name="a", image_url="u", s3_key="k", status="ready")
    )
    db_session.add(Session(id="s1", user_id=test_user.id, avatar_id="av"))
    await db_session.commit()
    token = create_access_token(data={"sub": test_user.id})
    assert await main._ws_handshake("s1", token) == (test_user.id, 0)

    await db_session.execute(update(User).values(is_active=False))
    await db_session.commit()
    assert await main._ws_handshake("s1", token) == (None, 4403)

    await db_session.execute(update(User).values(is_active=True, token_version=1))
    await db_session.commit()
    assert await main._ws_handshake("s1", token) == (None, 4401)
    current = create_access_token(data={"sub": test_user.id, "ver": 1})
    assert await main._ws_handshake("s1", current) == (test_user.id, 0)


@pytest.mark.parametrize("version", ["1", None, True, 1.0])
def test_a_malformed_token_version_is_not_a_token(version):
    assert identity_from_token(create_access_token({"sub": "u", "ver": version})) is None


# ── migration ────────────────────────────────────────────────────────────
def test_the_migration_gives_existing_accounts_version_zero(tmp_path):
    """The version a token without a `ver` claim counts as: nobody is signed out."""
    import os
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    db = tmp_path / "scratch.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db}"}

    def alembic(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=Path(__file__).resolve().parent.parent,
            env=env,
            check=True,
            capture_output=True,
        )

    alembic("upgrade", "0004")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO users (id, email, username, hashed_password) VALUES ('u', 'e', 'n', 'h')"
        )
    alembic("upgrade", "0005")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT token_version FROM users").fetchall() == [(0,)]
