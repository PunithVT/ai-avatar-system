from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.models import Avatar, Conversation, Message, Session


@pytest.mark.asyncio
async def test_list_sessions(client: AsyncClient, auth_headers):
    """Test listing sessions endpoint."""
    response = await client.get("/api/v1/sessions/", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


@pytest.mark.asyncio
async def test_get_session_not_found(client: AsyncClient, auth_headers):
    """Test getting a non-existent session."""
    response = await client.get("/api/v1/sessions/nonexistent-id", headers=auth_headers)
    assert response.status_code == 404


async def _avatar(db_session, user_id: str, name: str) -> Avatar:
    avatar = Avatar(
        user_id=user_id,
        name=name,
        image_url="http://x/i.jpg",
        thumbnail_url="http://x/t.jpg",
        s3_key="avatars/x/image.jpg",
        status="ready",
    )
    db_session.add(avatar)
    await db_session.commit()
    return avatar


async def _session(db_session, avatar: Avatar, *, title=None, message=True, **fields) -> Session:
    session = Session(user_id=avatar.user_id, avatar_id=avatar.id, **fields)
    db_session.add(session)
    await db_session.commit()
    if message:
        db_session.add(Message(session_id=session.id, role="user", content="hi"))
    if title is not None:
        db_session.add(Conversation(session_id=session.id, title=title))
    await db_session.commit()
    return session


@pytest.mark.asyncio
async def test_list_can_leave_out_sessions_nothing_was_said_in(
    client: AsyncClient, db_session, test_user, auth_headers
):
    avatar = await _avatar(db_session, test_user.id, "Alex")
    spoken = await _session(db_session, avatar)
    # Every message deleted, but its title is still stored: still listed.
    titled = await _session(db_session, avatar, message=False, title="Kept")
    empty = await _session(db_session, avatar, message=False)

    async def ids(params):
        resp = await client.get("/api/v1/sessions/", params=params, headers=auth_headers)
        assert resp.status_code == 200
        return {s["id"] for s in resp.json()}

    assert await ids({"include_empty": "false"}) == {spoken.id, titled.id}
    assert await ids({}) == {spoken.id, titled.id, empty.id}


@pytest.mark.asyncio
async def test_pages_neither_skip_nor_repeat_sessions_with_equal_timestamps(
    client: AsyncClient, db_session, test_user, auth_headers
):
    avatar = await _avatar(db_session, test_user.id, "Alex")
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    # Ids inserted out of order, so insertion order cannot pass for sorted.
    for n in (3, 0, 4, 1, 2):
        await _session(db_session, avatar, id=f"s{n}", started_at=started, title=f"t{n}")

    seen = []
    titles = []
    for skip in (0, 2, 4):
        params = {"skip": skip, "limit": 2}
        resp = await client.get("/api/v1/sessions/", params=params, headers=auth_headers)
        page = [s["id"] for s in resp.json()]
        seen += page
        resp = await client.get(
            "/api/v1/conversations/", params={"session_id": page}, headers=auth_headers
        )
        titles.append({c["title"] for c in resp.json()})

    assert seen == ["s4", "s3", "s2", "s1", "s0"]
    # Each page's conversations are exactly those of its own sessions.
    assert titles == [{"t4", "t3"}, {"t2", "t1"}, {"t0"}]


@pytest.mark.asyncio
async def test_conversations_with_equal_timestamps_have_a_fixed_order(
    client: AsyncClient, db_session, test_user, auth_headers
):
    avatar = await _avatar(db_session, test_user.id, "Alex")
    session = await _session(db_session, avatar)
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for n in (1, 3, 0, 2):
        db_session.add(Conversation(id=f"c{n}", session_id=session.id, created_at=created))
        await db_session.commit()

    resp = await client.get("/api/v1/conversations/", headers=auth_headers)
    assert [c["id"] for c in resp.json()] == ["c3", "c2", "c1", "c0"]


@pytest.mark.asyncio
async def test_search_covers_sessions_beyond_the_first_page(
    client: AsyncClient, db_session, test_user, auth_headers
):
    alex = await _avatar(db_session, test_user.id, "Alex")
    nova = await _avatar(db_session, test_user.id, "Nova")
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    by_title = await _session(db_session, alex, title="Trip to 100% Lisbon", started_at=old)
    by_avatar = await _session(db_session, nova, title="Other", started_at=old)
    for _ in range(3):
        await _session(db_session, alex, title="Filler")
    stranger = await _avatar(db_session, "someone-else", "Nova")
    await _session(db_session, stranger, title="Lisbon")

    async def search(q):
        params = {"q": q, "limit": 2}
        resp = await client.get("/api/v1/sessions/", params=params, headers=auth_headers)
        assert resp.status_code == 200
        return [s["id"] for s in resp.json()]

    assert await search("lisbon") == [by_title.id]
    assert await search("nova") == [by_avatar.id]
    assert await search(by_title.id[:13]) == [by_title.id]
    # A wildcard is text to look for, not a pattern that matches everything.
    assert await search("0%") == [by_title.id]
    assert await search("_ova") == []


@pytest.mark.asyncio
async def test_conversations_filter_cannot_reach_another_users_session(
    client: AsyncClient, db_session, test_user, auth_headers
):
    theirs = await _avatar(db_session, "someone-else", "Nova")
    session = await _session(db_session, theirs, title="Private")
    resp = await client.get(
        "/api/v1/conversations/", params={"session_id": [session.id]}, headers=auth_headers
    )
    assert resp.json() == []
