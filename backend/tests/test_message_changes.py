"""
Editing or deleting a message through the API while its conversation is open.

The endpoints changed only the database row. The open conversation kept its
own copy, went on sending the original to the model, and could write it into
the stored summary, where it outlived a reload.
"""

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models import Avatar, Conversation, Message, Session
from app.websocket import _llm_view, websocket_manager


class FakeWS:
    async def accept(self):
        pass

    async def send_json(self, msg):
        pass

    async def close(self, code=1000):
        pass


@pytest.fixture
async def chat(client, test_engine, db_session, test_user, auth_headers, monkeypatch):
    """A real session, open on the app's own manager, on the test database."""
    monkeypatch.setattr(
        "app.database.AsyncSessionLocal",
        async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False),
    )
    monkeypatch.setattr(settings, "CONVERSATION_MEMORY", True)

    async def image(avatar):
        return "avatar.jpg"

    monkeypatch.setattr(websocket_manager, "_resolve_local_image", image)
    avatar = Avatar(user_id=test_user.id, name="A", image_url="u", s3_key="k", status="ready")
    db_session.add(avatar)
    await db_session.commit()
    session = Session(user_id=test_user.id, avatar_id=avatar.id, status="active")
    db_session.add(session)
    await db_session.commit()

    class Chat:
        sid = session.id
        conversation = Conversation(session_id=session.id, title="T", message_count=0)

        async def open(self):
            await websocket_manager.connect(self.sid, FakeWS(), user_id=test_user.id)

        def sent_to_the_model(self):
            data = websocket_manager.session_data[self.sid]
            return str(_llm_view(data["messages"])) + str(data["memory_summary"])

        async def say(self, role, content):
            """As a turn does: in the history and, under the same id, stored."""
            entry = {"id": f"id-{content}", "role": role, "content": content}
            websocket_manager.session_data[self.sid]["messages"].append(entry)
            await websocket_manager._persist_message(
                self.sid, role, content, message_id=entry["id"]
            )
            return entry["id"]

        async def edit(self, message_id, content):
            resp = await client.patch(
                f"/api/v1/messages/{message_id}", json={"content": content}, headers=auth_headers
            )
            assert resp.status_code == 200 and resp.json()["content"] == content

        async def delete(self, message_id):
            resp = await client.delete(f"/api/v1/messages/{message_id}", headers=auth_headers)
            assert resp.status_code == 204

        async def stored_summary(self):
            await db_session.refresh(self.conversation)
            return self.conversation.summary

    c = Chat()
    db_session.add(c.conversation)
    await db_session.commit()
    yield c
    await websocket_manager.disconnect(c.sid)


async def test_an_edit_and_a_deletion_reach_the_open_conversation(chat):
    await chat.open()
    pin = await chat.say("user", "my PIN is 1234")
    name = await chat.say("user", "my name is Bob")

    await chat.edit(name, "my name is Sam")
    await chat.delete(pin)

    seen = chat.sent_to_the_model()
    assert "Sam" in seen
    assert "Bob" not in seen and "1234" not in seen


async def test_they_reach_messages_restored_after_a_reconnect_and_their_summary(chat, db_session):
    pin = Message(session_id=chat.sid, role="user", content="my PIN is 1234")
    db_session.add(pin)
    chat.conversation.summary = "Their PIN is 1234."
    await db_session.commit()
    await chat.open()
    assert "1234" in chat.sent_to_the_model()

    await chat.delete(pin.id)
    assert "1234" not in chat.sent_to_the_model()
    assert await chat.stored_summary() is None

    # And it stays gone.
    await asyncio.sleep(0)
    await chat.open()
    assert "1234" not in chat.sent_to_the_model()


async def test_a_summary_written_by_the_summarise_button_does_not_keep_it(chat, db_session):
    await chat.open()
    pin = await chat.say("user", "my PIN is 1234")
    chat.conversation.summary = "They shared a PIN, 1234."
    await db_session.commit()
    await chat.delete(pin)
    assert await chat.stored_summary() is None


async def test_with_the_conversation_closed_the_stored_summary_is_cleared(chat, db_session):
    pin = Message(session_id=chat.sid, role="user", content="my PIN is 1234")
    db_session.add(pin)
    chat.conversation.summary = "Their PIN is 1234."
    await db_session.commit()
    await chat.edit(pin.id, "never mind")
    assert await chat.stored_summary() is None
