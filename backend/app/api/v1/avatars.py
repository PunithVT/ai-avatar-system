import asyncio
import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.users import require_current_user
from app.config import settings
from app.database import get_db
from app.models import Avatar, User
from app.schemas import AvatarMetadataUpdate, AvatarRename, AvatarResponse
from app.services.avatar_processor import InvalidImageError, avatar_processor
from app.services.motion import InvalidMotionError, normalize_clip
from app.services.storage import storage_service
from app.uploads import read_capped
from app.user_limits import ConcurrentLimit

logger = logging.getLogger(__name__)
router = APIRouter()
TMPDIR = Path(tempfile.gettempdir())


# Signed URLs (S3 without CloudFront) stop working after this long. The page
# keeps the ones it was given, so an hour — the default for a clip that is
# played once — would break every picture in a tab left open.
_IMAGE_URL_TTL_SECS = 24 * 3600


async def _avatar_response(avatar: Avatar) -> AvatarResponse:
    """
    The avatar as the client sees it, with image URLs a browser can fetch.

    Built per response and never written to the row: the stored URLs are the
    plain bucket ones, which S3 answers with 403 because objects are private,
    and a signed URL in the database would be a dead link the next day.
    """
    image_url = await storage_service.serving_url(avatar.s3_key, _IMAGE_URL_TTL_SECS)
    # Every upload writes both files side by side. A row laid out any other
    # way has no thumbnail we can name, so it shows the image itself.
    directory, _, filename = avatar.s3_key.rpartition("/")
    if directory and filename == "image.jpg":
        thumbnail_url = await storage_service.serving_url(
            f"{directory}/thumbnail.jpg", _IMAGE_URL_TTL_SECS
        )
    else:
        thumbnail_url = image_url
    idle_video_url = None
    motion = _metadata(avatar).get("motion")
    if motion:
        idle_video_url = await storage_service.serving_url(motion["listening"], _IMAGE_URL_TTL_SECS)
    return AvatarResponse.model_validate(avatar).model_copy(
        update={
            "image_url": image_url,
            "thumbnail_url": thumbnail_url,
            "idle_video_url": idle_video_url,
        }
    )


def _metadata(avatar: Avatar) -> dict:
    meta = avatar.avatar_metadata or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    return meta if isinstance(meta, dict) else {}


async def _own_avatar(avatar_id: str, db: AsyncSession, user: User) -> Avatar:
    _validate_uuid(avatar_id)
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorised to modify this avatar")
    return avatar


def _validate_uuid(avatar_id: str) -> None:
    """
    Reject anything that isn't a UUID to keep S3 keys + filesystem paths safe.

    Returns 404 (not 400) for malformed IDs: a non-UUID can never name an
    existing avatar, so "not found" is the correct REST semantics and it
    avoids leaking the fact that IDs are UUIDs to a probing client.
    """
    try:
        uuid.UUID(avatar_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Avatar not found")


def _validate_extension(filename: Optional[str]) -> str:
    """
    Check the filename's extension against the configured allowlist and
    return the suffix to use for the temp file.

    Content-Type is client-supplied and trivially spoofed, so it is only a
    first filter; the authoritative check is that PIL can actually decode
    the bytes (see InvalidImageError).
    """
    allowed = {e.lower().lstrip(".") for e in settings.ALLOWED_EXTENSIONS}
    suffix = Path(filename or "avatar.jpg").suffix.lower()
    if suffix.lstrip(".") not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type. Allowed: {', '.join(sorted(allowed))}",
        )
    return suffix


@router.post("/upload", response_model=AvatarResponse, status_code=status.HTTP_201_CREATED)
async def upload_avatar(
    name: str = Form(..., min_length=1, max_length=settings.MAX_AVATAR_NAME_LEN),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Upload and process an avatar image."""
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image (JPG, PNG, WEBP)")

    # Processing and storing the image can take seconds. The pool is shared by
    # every request, so hand the connection back until there is a row to save.
    await db.commit()

    suffix = _validate_extension(file.filename)
    file_data = await read_capped(file, settings.MAX_UPLOAD_SIZE, what="File")

    avatar_id = str(uuid.uuid4())
    temp_orig = TMPDIR / f"{avatar_id}_original{suffix}"
    temp_processed = TMPDIR / f"{avatar_id}_processed.jpg"
    metadata: dict = {}

    try:
        await asyncio.to_thread(temp_orig.write_bytes, file_data)

        _, metadata = await avatar_processor.process_image(str(temp_orig), str(temp_processed))

        processed_bytes = await asyncio.to_thread(temp_processed.read_bytes)
        image_key = f"avatars/{avatar_id}/image.jpg"
        image_url = await storage_service.upload_file(
            processed_bytes, image_key, content_type="image/jpeg"
        )

        # Resolve the thumbnail path defensively: an empty/missing value would
        # make Path("") == Path(".") (the cwd), so guard against it explicitly
        # and fall back to the processed image when there's no real thumbnail.
        thumb_value = metadata.get("thumbnail_path") or ""
        thumb_file = Path(thumb_value) if thumb_value else None
        thumb_key = f"avatars/{avatar_id}/thumbnail.jpg"
        thumb_bytes = (
            await asyncio.to_thread(thumb_file.read_bytes)
            if thumb_file and thumb_file.is_file()
            else processed_bytes
        )
        thumbnail_url = await storage_service.upload_file(
            thumb_bytes, thumb_key, content_type="image/jpeg"
        )

    except HTTPException:
        raise
    except InvalidImageError as e:
        # Client sent something that isn't an acceptable image — their fault,
        # not ours.
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Avatar processing error: {e}")
        raise HTTPException(status_code=500, detail="Failed to process avatar")
    finally:
        temp_orig.unlink(missing_ok=True)
        temp_processed.unlink(missing_ok=True)
        # is_file() guards against the Path("") == "." footgun — never unlink
        # a directory.
        thumb_value = metadata.get("thumbnail_path") or ""
        if thumb_value:
            thumb_file = Path(thumb_value)
            if thumb_file.is_file():
                thumb_file.unlink(missing_ok=True)

    # A server temp path is of no use to a client and has no business in the
    # database or the API response.
    metadata.pop("thumbnail_path", None)

    avatar = Avatar(
        id=avatar_id,
        user_id=current_user.id,
        name=name,
        image_url=image_url,
        thumbnail_url=thumbnail_url,
        s3_key=image_key,
        status="ready",
        avatar_metadata=metadata,
    )
    db.add(avatar)
    await db.commit()
    await db.refresh(avatar)

    logger.info(f"Avatar created: {avatar_id} for user {current_user.id}")
    return await _avatar_response(avatar)


@router.get("/", response_model=List[AvatarResponse])
async def list_avatars(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """List avatars belonging to the current user."""
    uid = current_user.id
    result = await db.execute(
        select(Avatar)
        .where(Avatar.user_id == uid)
        .offset(skip)
        .limit(limit)
        .order_by(Avatar.created_at.desc())
    )
    return [await _avatar_response(avatar) for avatar in result.scalars().all()]


@router.get("/{avatar_id}", response_model=AvatarResponse)
async def get_avatar(
    avatar_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    _validate_uuid(avatar_id)
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorised to access this avatar")
    return await _avatar_response(avatar)


@router.put("/{avatar_id}/voice", response_model=AvatarResponse)
async def set_avatar_voice(
    avatar_id: str,
    voice_id: Optional[str] = Query(
        default=None,
        description="Voice profile ID to assign. Omit or pass an empty string to unassign.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Assign (or clear) a voice profile on an avatar."""
    _validate_uuid(avatar_id)
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorised to modify this avatar")

    normalized = (voice_id or "").strip() or None
    if normalized is not None:
        # The voice must exist and belong to the caller. This used to store
        # any string, and a session then resolved it with no owner check — so
        # anyone who learned another user's voice id could make their own
        # avatar speak in that person's cloned voice.
        from app.api.v1.voices import _load_index, _owned

        entry = next((e for e in await _load_index() if e.get("id") == normalized), None)
        if entry is None or not _owned(entry, current_user.id):
            raise HTTPException(status_code=404, detail="Voice profile not found")

    try:
        avatar.voice_id = normalized
        await db.commit()
        await db.refresh(avatar)
        logger.info(f"Avatar {avatar_id} voice set to: {normalized!r}")
        return await _avatar_response(avatar)
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to set voice for avatar {avatar_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to update avatar voice")


# Each of these decodes and encodes two videos.
_motion_limit = ConcurrentLimit(1)


def _motion_prefix(avatar: Avatar) -> str:
    return f"avatars/{avatar.id}/motion/"


@router.put("/{avatar_id}/motion", response_model=AvatarResponse)
async def set_avatar_motion(
    avatar_id: str,
    listening: UploadFile = File(...),
    talking: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """
    Make an avatar move: a clip of it listening and one of it talking.

    Both should begin and end in the same pose, so that they loop and follow
    each other without a visible cut. Replaces any clips the avatar had.
    """
    await _own_avatar(avatar_id, db, current_user)
    # As in upload_avatar: this takes a while, and the pool is shared.
    await db.commit()

    with _motion_limit.slot(current_user.id):
        # Talking first: it decides the size, and the other is fitted to it.
        prepared = {}
        size = None
        for kind, upload in (("talking", talking), ("listening", listening)):
            data = await read_capped(
                upload, settings.MAX_MOTION_UPLOAD_SIZE, what=f"The {kind} video"
            )
            try:
                clip, info = await asyncio.to_thread(normalize_clip, data, size)
            except InvalidMotionError as e:
                raise HTTPException(status_code=400, detail=f"The {kind} video: {e}")
            size = (info["width"], info["height"])
            prepared[kind] = clip

        # Never the same name twice: browsers, the CDN and the lip-sync
        # worker all keep copies.
        version = uuid.uuid4().hex[:12]
        keys = {kind: f"avatars/{avatar_id}/motion/{version}_{kind}.mp4" for kind in prepared}
        for kind, clip in prepared.items():
            await storage_service.upload_file(clip, keys[kind], content_type="video/mp4")

        avatar = await _own_avatar(avatar_id, db, current_user)
        existing = _metadata(avatar)
        avatar.avatar_metadata = {**existing, "motion": keys}
        await db.commit()
        await db.refresh(avatar)

    await _forget_clips(existing.get("motion"))
    logger.info(f"Avatar {avatar_id} now moves ({size[0]}x{size[1]})")
    return await _avatar_response(avatar)


@router.delete("/{avatar_id}/motion", response_model=AvatarResponse)
async def remove_avatar_motion(
    avatar_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Go back to the still picture."""
    avatar = await _own_avatar(avatar_id, db, current_user)
    existing = _metadata(avatar)
    avatar.avatar_metadata = {k: v for k, v in existing.items() if k != "motion"}
    await db.commit()
    await db.refresh(avatar)
    await _forget_clips(existing.get("motion"))
    return await _avatar_response(avatar)


async def _forget_clips(motion: Optional[dict]) -> None:
    """Delete clips no row points at any more. Best effort."""
    for key in (motion or {}).values():
        try:
            await storage_service.delete_file(key)
        except Exception as e:
            logger.warning(f"Could not delete {key}: {e}")


@router.patch("/{avatar_id}/metadata", response_model=AvatarResponse)
async def update_avatar_metadata(
    avatar_id: str,
    payload: AvatarMetadataUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Merge an allowlist of metadata fields into avatar_metadata."""
    _validate_uuid(avatar_id)
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorised to modify this avatar")

    existing: dict = avatar.avatar_metadata or {}
    if isinstance(existing, str):
        import json as _json

        try:
            existing = _json.loads(existing)
        except Exception:
            existing = {}

    # Only merge fields the caller actually set (exclude_unset=True keeps the
    # PATCH semantics — omitted fields are left untouched, not nulled out).
    update_data = payload.model_dump(exclude_unset=True)
    try:
        # Assign a NEW dict — mutating the ORM-held dict in place and
        # re-assigning the same object defeats SQLAlchemy's change detection
        # (old is new → no UPDATE emitted), so the metadata silently never
        # persisted even though the endpoint returned 200.
        avatar.avatar_metadata = {**existing, **update_data}
        await db.commit()
        await db.refresh(avatar)
        logger.info(f"Avatar {avatar_id} metadata updated: {list(update_data.keys())}")
        return await _avatar_response(avatar)
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to update metadata for avatar {avatar_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to update avatar metadata")


@router.patch("/{avatar_id}/name", response_model=AvatarResponse)
async def rename_avatar(
    avatar_id: str,
    payload: AvatarRename,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    """Rename an avatar."""
    _validate_uuid(avatar_id)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorised to modify this avatar")
    try:
        avatar.name = name
        await db.commit()
        await db.refresh(avatar)
        logger.info(f"Avatar {avatar_id} renamed to: {name!r}")
        return await _avatar_response(avatar)
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to rename avatar {avatar_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to rename avatar")


@router.delete("/{avatar_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_avatar(
    avatar_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_current_user),
):
    _validate_uuid(avatar_id)
    result = await db.execute(select(Avatar).where(Avatar.id == avatar_id))
    avatar = result.scalar_one_or_none()
    if not avatar:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorised to delete this avatar")

    from app.models import Session as SessionModel

    session_ids = (
        (await db.execute(select(SessionModel.id).where(SessionModel.avatar_id == avatar_id)))
        .scalars()
        .all()
    )

    # Delete the DB row first (sessions/messages/conversations cascade), THEN
    # the stored files — if the DB delete fails we haven't orphaned the row by
    # removing its image out from under it.
    try:
        await db.delete(avatar)
        await db.commit()
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to delete avatar {avatar_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete avatar")

    try:
        await storage_service.delete_file(avatar.s3_key)
        await storage_service.delete_file(avatar.s3_key.replace("image.jpg", "thumbnail.jpg"))
        await storage_service.delete_prefix(_motion_prefix(avatar))
        # The sessions cascaded away with the row; their generated clips are
        # storage objects, which no cascade reaches.
        for sid in session_ids:
            await storage_service.delete_prefix(f"videos/{sid}/")
    except Exception as e:
        # Row is gone. Anything left is swept by the media retention task.
        logger.warning(f"Could not delete stored files for avatar {avatar_id}: {e}")

    logger.info(f"Avatar deleted: {avatar_id}")
