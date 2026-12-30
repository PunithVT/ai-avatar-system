import logging
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.users import require_current_user
from app.database import get_db
from app.models import Avatar, Conversation, Message, Session, User
from app.schemas import SessionCreate, SessionResponse
from app.services.storage import storage_service
from app.websocket import websocket_manager

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/create", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    session_data: SessionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Create a new conversation session for the current user."""
    try:
        result = await db.execute(select(Avatar).where(Avatar.id == session_data.avatar_id))
        avatar = result.scalar_one_or_none()

        if not avatar:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found")

        if avatar.status != "ready":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Avatar is not ready"
            )

        # Ensure user owns this avatar (or is demo)
        uid = current_user.id
        if avatar.user_id != uid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised to use this avatar"
            )

        session = Session(
            user_id=uid,
            avatar_id=session_data.avatar_id,
            status="active",
            settings=session_data.settings or {},
        )

        db.add(session)
        await db.commit()
        await db.refresh(session)

        logger.info(f"Session created: {session.id} (user={uid})")
        return session

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create session"
        )


@router.get("/", response_model=List[SessionResponse])
async def list_sessions(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    q: Optional[str] = Query(None, max_length=200),
    include_empty: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """
    List sessions belonging to the current user, newest first.

    `q` keeps those whose avatar name, conversation title or id contains it.
    `include_empty=false` leaves out sessions nothing was ever said in: one is
    created each time a chat is opened, and they crowd real ones out of a page.
    """
    try:
        query = select(Session).where(Session.user_id == current_user.id)
        if not include_empty:
            # A conversation row counts too. It can outlive its messages (each
            # can be deleted singly), and hiding it would leave its title and
            # summary stored with no way to delete them.
            query = query.where(or_(Session.messages.any(), Session.conversations.any()))
        term = (q or "").strip()
        if term:
            query = query.where(
                or_(
                    Session.id.icontains(term, autoescape=True),
                    Session.avatar.has(Avatar.name.icontains(term, autoescape=True)),
                    Session.conversations.any(Conversation.title.icontains(term, autoescape=True)),
                )
            )
        result = await db.execute(
            # The id breaks ties: without it, rows with equal timestamps may
            # change places between two pages and be skipped or repeated.
            query.order_by(Session.started_at.desc(), Session.id.desc()).offset(skip).limit(limit)
        )
        return result.scalars().all()
    except Exception as e:
        logger.error(f"Failed to list sessions: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list sessions"
        )


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Get session by ID (must belong to current user)."""
    try:
        result = await db.execute(select(Session).where(Session.id == session_id))
        session = result.scalar_one_or_none()

        if not session:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

        if session.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorised to access this session",
            )

        return session
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to get session"
        )


@router.post("/{session_id}/end", response_model=SessionResponse)
async def end_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """End an active session."""
    try:
        result = await db.execute(select(Session).where(Session.id == session_id))
        session = result.scalar_one_or_none()

        if not session:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

        if session.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised to end this session"
            )

        session.status = "ended"
        session.ended_at = datetime.now(timezone.utc)

        await db.commit()
        await db.refresh(session)

        await websocket_manager.disconnect(session_id)

        logger.info(f"Session ended: {session_id}")
        return session

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to end session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to end session"
        )


_EXPORT_MAX_MESSAGES = 5000


@router.get("/{session_id}/export")
async def export_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """
    Export a session and its messages as a downloadable JSON file.

    Capped at _EXPORT_MAX_MESSAGES so a 50k-message session can't be used
    as a DoS amplifier (5 MB response per request × repeated calls).
    For larger sessions the user should narrow the export by date range
    once that endpoint exists.
    """
    try:
        result = await db.execute(select(Session).where(Session.id == session_id))
        session = result.scalar_one_or_none()
        if not session:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        if session.user_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised")

        msgs_result = await db.execute(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.created_at, Message.id)
            .limit(_EXPORT_MAX_MESSAGES + 1)  # +1 so we can detect truncation
        )
        messages = msgs_result.scalars().all()
        truncated = len(messages) > _EXPORT_MAX_MESSAGES
        if truncated:
            messages = messages[:_EXPORT_MAX_MESSAGES]

        payload = {
            "session": {
                "id": session.id,
                "avatar_id": session.avatar_id,
                "status": session.status,
                "started_at": session.started_at.isoformat() if session.started_at else None,
                "ended_at": session.ended_at.isoformat() if session.ended_at else None,
            },
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "content_type": m.content_type,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                    "latency": m.latency,
                }
                for m in messages
            ],
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "truncated": truncated,
            "max_messages": _EXPORT_MAX_MESSAGES if truncated else None,
        }
        headers = {
            "Content-Disposition": f'attachment; filename="session-{session.id[:8]}.json"',
            "Cache-Control": "no-store",
        }
        return JSONResponse(content=payload, headers=headers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to export session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export session",
        )


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Delete a session (must belong to current user)."""
    try:
        result = await db.execute(select(Session).where(Session.id == session_id))
        session = result.scalar_one_or_none()

        if not session:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

        if session.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorised to delete this session",
            )

        await db.delete(session)
        await db.commit()

        # Close any live socket, then remove the clips generated for this
        # session. Nothing else ever deleted them: every spoken sentence left
        # an MP4 behind permanently, still fetchable after the conversation
        # it belonged to was gone.
        await websocket_manager.disconnect(session_id)
        try:
            await storage_service.delete_prefix(f"videos/{session_id}/")
        except Exception as e:
            logger.warning(f"Could not delete media for session {session_id}: {e}")
        logger.info(f"Session deleted: {session_id}")

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to delete session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to delete session"
        )
