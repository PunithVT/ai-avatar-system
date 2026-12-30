"""
Voice management endpoints — clone, list, and delete voice profiles.

Voice profiles are stored as WAV reference files on disk plus an index.json
metadata file. Each profile is owned by the user who created it; the
list/get/delete endpoints filter by owner so users cannot see or mutate
someone else's voices.
"""

import asyncio
import io
import json
import logging
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import soundfile as sf
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import update

from app.api.v1.users import require_current_user
from app.config import settings
from app.media_safety import RECORDING_INPUT_ARGS
from app.models import User
from app.uploads import read_capped

logger = logging.getLogger(__name__)

router = APIRouter()

VOICE_DIR = Path("voice_profiles")
VOICE_DIR.mkdir(parents=True, exist_ok=True)

VOICE_INDEX = VOICE_DIR / "index.json"

# Serialize concurrent index reads/writes to prevent corruption
_index_lock = asyncio.Lock()

# Chatterbox recommends ≥10s reference audio for clean cloning, and most
# cloning quality plateaus well before 60s — anything longer just wastes disk
# and creates a DoS vector for large uploads.
MIN_DURATION_SECS = 10
MAX_DURATION_SECS = 60
# Chatterbox Multilingual supports 23 languages — keep this in sync with
# https://www.resemble.ai/introducing-chatterbox-multilingual-open-source-tts-for-23-languages/
_ALLOWED_LANGUAGES = {
    "ar",
    "da",
    "de",
    "el",
    "en",
    "es",
    "fi",
    "fr",
    "he",
    "hi",
    "it",
    "ja",
    "ko",
    "ms",
    "nl",
    "no",
    "pl",
    "pt",
    "ru",
    "sv",
    "sw",
    "tr",
    "zh",
}
_NAME_MAX_LEN = 100


def _read_index_unlocked() -> list[dict]:
    if VOICE_INDEX.exists():
        try:
            return json.loads(VOICE_INDEX.read_text())
        except Exception:
            return []
    return []


def _write_index_unlocked(data: list[dict]) -> None:
    # Write to a temp file then rename (atomic on POSIX)
    tmp = VOICE_INDEX.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str))
    tmp.replace(VOICE_INDEX)


async def _load_index() -> list[dict]:
    async with _index_lock:
        return await asyncio.to_thread(_read_index_unlocked)


async def _update_index(change) -> list[dict]:
    """
    Read, change and write the index as ONE step under the lock.

    `change` takes the current list and returns the new one. Loading and
    saving used to take the lock separately, so two requests could both read
    the same list and the second write silently discarded the first one's
    change — a just-cloned voice vanished from the index (its recording still
    on disk), or a deleted one came back.
    """
    async with _index_lock:
        current = await asyncio.to_thread(_read_index_unlocked)
        updated = change(current)
        await asyncio.to_thread(_write_index_unlocked, updated)
        return updated


def _owned(entry: dict, uid: str) -> bool:
    """
    True when `uid` owns this voice profile.

    Entries written before profiles carried a `user_id` have no owner and are
    deliberately unreachable rather than being granted to some default
    account — an unowned profile must not become readable by whoever asks
    first.
    """
    owner = entry.get("user_id")
    return owner is not None and owner == uid


class _UndecodableAudio(Exception):
    """The upload is not a recording we can read."""


def _store_reference(audio_bytes: bytes, wav_path: Path) -> float:
    """
    Decode an upload to `wav_path` and return its duration. Blocking.

    At most one second past the limit is ever decoded: enough to tell that a
    sample is too long, without a small, highly compressed upload expanding
    into hours of audio in memory or on disk.
    """
    limit = MAX_DURATION_SECS + 1
    try:
        # WAV, FLAC, OGG
        with sf.SoundFile(io.BytesIO(audio_bytes)) as f:
            data, samplerate = f.read(frames=limit * f.samplerate), f.samplerate
        sf.write(str(wav_path), data, samplerate)
    except Exception as sf_err:
        logger.debug(f"soundfile could not read audio, falling back to ffmpeg: {sf_err}")
        # A directory of its own, never VOICE_DIR: nothing the upload could
        # name is next to it (see app/media_safety.py).
        with tempfile.TemporaryDirectory(prefix="voice-upload-") as tmp:
            raw_path = Path(tmp) / "upload"
            raw_path.write_bytes(audio_bytes)
            try:
                subprocess.run(
                    # 24kHz mono — matches Chatterbox's recommended reference format
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-y",
                        *RECORDING_INPUT_ARGS,
                        "-i",
                        str(raw_path),
                        "-vn",
                        "-t",
                        str(limit),
                        "-ar",
                        "24000",
                        "-ac",
                        "1",
                        str(wav_path),
                    ],
                    capture_output=True,
                    check=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError as e:
                raise _UndecodableAudio(e.stderr.decode(errors="replace")[-2000:]) from e
            except subprocess.TimeoutExpired as e:
                raise _UndecodableAudio("ffmpeg timed out") from e
    try:
        return round(sf.info(str(wav_path)).duration, 1)
    except Exception as e:
        raise _UndecodableAudio(f"converted file is not a valid WAV: {e}") from e


@router.post("/clone")
async def clone_voice(
    audio: UploadFile = File(..., description="Audio sample (WAV/WebM/MP3, 10–60 seconds)"),
    name: str = Form(..., description="Display name for the voice profile"),
    language: Optional[str] = Form("en"),
    current_user: User = Depends(require_current_user),
):
    """
    Accept an audio sample and create a named voice profile owned by the
    current user. The TTS service can later use the stored WAV as a speaker
    reference for zero-shot voice cloning.
    """
    name = name.strip()
    if not name or len(name) > _NAME_MAX_LEN:
        raise HTTPException(status_code=400, detail=f"Name must be 1–{_NAME_MAX_LEN} characters")

    lang = (language or "en").strip().lower()
    if lang not in _ALLOWED_LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language '{lang}'")

    voice_id = str(uuid.uuid4())
    # Streamed with a cap: reading the whole body first and checking the
    # length afterwards let a client force the server to buffer an arbitrarily
    # large upload before it was refused.
    audio_bytes = await read_capped(audio, settings.MAX_VOICE_UPLOAD_SIZE, what="Audio file")

    if len(audio_bytes) < 1000:
        raise HTTPException(status_code=400, detail="Audio sample too short or empty")

    wav_path = VOICE_DIR / f"{voice_id}.wav"
    try:
        # Decoding and re-encoding up to a minute of audio is real CPU time;
        # keep it off the event loop that is streaming every live conversation.
        duration = await asyncio.to_thread(_store_reference, audio_bytes, wav_path)
        if duration < MIN_DURATION_SECS:
            raise HTTPException(
                status_code=400,
                detail=f"Sample too short ({duration}s). Please record at least {MIN_DURATION_SECS} seconds.",
            )
        if duration > MAX_DURATION_SECS:
            raise HTTPException(
                status_code=400,
                detail=f"Sample too long. Maximum {MAX_DURATION_SECS} seconds allowed.",
            )
    except HTTPException:
        wav_path.unlink(missing_ok=True)
        raise
    except _UndecodableAudio as e:
        wav_path.unlink(missing_ok=True)
        logger.warning(f"Could not decode voice sample {voice_id}: {e}")
        raise HTTPException(
            status_code=422, detail="Could not decode audio. Please upload WAV or WebM."
        )
    except Exception:
        wav_path.unlink(missing_ok=True)
        logger.exception("Voice cloning storage error")
        raise HTTPException(status_code=500, detail="Failed to process audio")

    # Persist to index
    uid = current_user.id
    entry = {
        "id": voice_id,
        "name": name,
        "language": lang,
        "wav_path": str(wav_path),
        "duration": duration,
        "user_id": uid,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await _update_index(lambda index: [*index, entry])

    logger.info(f"Voice profile created: {name!r} ({voice_id}, {duration}s, user={uid})")
    return JSONResponse(
        {
            "id": voice_id,
            "name": name,
            "language": lang,
            "duration": duration,
            "created_at": entry["created_at"],
        }
    )


@router.get("/")
async def list_voices(current_user: User = Depends(require_current_user)):
    """List voice profiles owned by the current user."""
    uid = current_user.id
    return [
        {k: v for k, v in e.items() if k != "wav_path"}
        for e in await _load_index()
        if _owned(e, uid)
    ]


@router.get("/{voice_id}")
async def get_voice(
    voice_id: str,
    current_user: User = Depends(require_current_user),
):
    """Get a single voice profile by ID (must own it)."""
    uid = current_user.id
    for entry in await _load_index():
        if entry["id"] == voice_id:
            if not _owned(entry, uid):
                raise HTTPException(status_code=403, detail="Not authorised to access this voice")
            return {k: v for k, v in entry.items() if k != "wav_path"}
    raise HTTPException(status_code=404, detail="Voice profile not found")


# Hard cap for ad-hoc TTS preview requests. Long inputs would waste GPU time
# and let a malicious client churn the TTS engine.
_PREVIEW_TEXT_MAX_CHARS = 240
_PREVIEW_DEFAULT_TEXT = "Hello! This is a quick preview of my voice — what do you think?"


@router.post("/{voice_id}/synthesize")
async def synthesize_voice_preview(
    voice_id: str,
    text: Optional[str] = Form(default=None),
    language: Optional[str] = Form(default="en"),
    current_user: User = Depends(require_current_user),
):
    """
    Synthesize a short sample with this voice profile and return WAV audio.
    Useful for "hear what this voice sounds like" UX before committing the
    voice to an avatar.
    """
    uid = current_user.id
    entry = next((e for e in await _load_index() if e["id"] == voice_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Voice profile not found")
    if not _owned(entry, uid):
        raise HTTPException(status_code=403, detail="Not authorised to preview this voice")

    sample_text = (text or _PREVIEW_DEFAULT_TEXT).strip()
    if not sample_text:
        sample_text = _PREVIEW_DEFAULT_TEXT
    if len(sample_text) > _PREVIEW_TEXT_MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Preview text too long (max {_PREVIEW_TEXT_MAX_CHARS} chars)",
        )

    lang = (language or entry.get("language") or "en").strip().lower()
    if lang not in _ALLOWED_LANGUAGES:
        lang = "en"

    wav_path = entry.get("wav_path")
    if not wav_path or not Path(wav_path).exists():
        raise HTTPException(status_code=404, detail="Voice WAV missing on disk")

    try:
        from app.services.tts import tts_service

        audio_bytes = await tts_service.synthesize_bytes(
            text=sample_text,
            speaker_wav=wav_path,
            language=lang,
        )
    except Exception as e:
        logger.exception("Voice synthesis preview failed")
        raise HTTPException(status_code=500, detail=f"Synthesis failed: {e.__class__.__name__}")

    return Response(
        content=audio_bytes,
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{voice_id}/preview")
async def preview_voice(
    voice_id: str,
    current_user: User = Depends(require_current_user),
):
    """Stream the original reference WAV so the UI can preview a cloned voice."""
    uid = current_user.id
    for entry in await _load_index():
        if entry["id"] == voice_id:
            if not _owned(entry, uid):
                raise HTTPException(status_code=403, detail="Not authorised to access this voice")
            wav = Path(entry["wav_path"])
            if not wav.exists():
                raise HTTPException(status_code=404, detail="WAV file missing")
            return FileResponse(
                str(wav),
                media_type="audio/wav",
                filename=f"{entry['name']}.wav",
            )
    raise HTTPException(status_code=404, detail="Voice profile not found")


@router.delete("/{voice_id}")
async def delete_voice(
    voice_id: str,
    current_user: User = Depends(require_current_user),
):
    """Delete a voice profile (owner only), its audio file, and clear any avatar references."""
    uid = current_user.id
    index = await _load_index()
    entry = next((e for e in index if e["id"] == voice_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Voice profile not found")
    if not _owned(entry, uid):
        raise HTTPException(status_code=403, detail="Not authorised to delete this voice")

    # Remove WAV file
    Path(entry["wav_path"]).unlink(missing_ok=True)

    # Remove from index
    await _update_index(lambda current: [e for e in current if e["id"] != voice_id])

    # Clear voice_id from any avatars that reference this profile
    cleared = 0
    try:
        from app.database import AsyncSessionLocal
        from app.models import Avatar

        async with AsyncSessionLocal() as db:
            result = await db.execute(
                update(Avatar).where(Avatar.voice_id == voice_id).values(voice_id=None)
            )
            cleared = result.rowcount or 0
            await db.commit()
    except Exception as e:
        logger.warning(f"Could not clear avatar voice references for {voice_id}: {e}")

    logger.info(f"Voice profile deleted: {voice_id} (cleared from {cleared} avatar(s))")
    return {"deleted": voice_id, "avatars_cleared": cleared}
