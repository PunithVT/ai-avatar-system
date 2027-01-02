"""
Moving avatars: footage instead of a still picture.

An avatar may come with two short clips of itself — LISTENING and TALKING —
that both begin and end in the same resting pose. The first loops while the
avatar is not speaking. The second is what a sentence is rendered over: the
lip-sync engine replaces the mouth and the footage supplies everything else
(hands, head, expression), carrying on from one sentence to the next.

This module prepares uploaded clips (`normalize_clip`), loads them for the
live stream (`load_motion`), and decides which picture the stream shows when
no sentence is playing (`MotionPlayer`). It knows nothing about WebRTC.
"""

from __future__ import annotations

import io
import logging
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

import numpy as np

from app.config import settings

logger = logging.getLogger(__name__)

KINDS = ("listening", "talking")

# As in app/media_safety.py: FFmpeg chooses a demuxer from a file's contents,
# and some are playlists that open other files. These cannot.
_VIDEO_OPTIONS = {"format_whitelist": "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm"}
# Whoever is watching sees the clip at AVATAR_MOTION_HEIGHT; this only bounds
# what it may cost to get there.
_MAX_SOURCE_PIXELS = 4096 * 2304
_MAX_SOURCE_FPS = 121
_MAX_DECODE_SECS = 120.0
MIN_CLIP_SECONDS = 1.0


class InvalidMotionError(ValueError):
    """The upload is not a clip we can use. The message is for the user."""


def normalize_clip(data: bytes, fit: Optional[tuple[int, int]] = None) -> tuple[bytes, dict]:
    """
    An uploaded video as the MP4 the rest of the system expects: H.264,
    AVATAR_FPS, no sound, at most AVATAR_MOTION_HEIGHT tall. Blocking.

    Re-encoding is also what makes the stored file safe to hand to the other
    decoders that will read it. `fit` is the (width, height) of a clip already
    prepared for the same avatar: this one is given the same size, and refused
    if its shape is different. Returns the MP4 and its width/height/frames.
    """
    import av

    fps = settings.AVATAR_FPS
    limit = settings.AVATAR_MOTION_MAX_SECONDS
    deadline = time.monotonic() + _MAX_DECODE_SECS
    out = io.BytesIO()
    written = 0
    size = fit
    try:
        with (
            av.open(
                io.BytesIO(data), mode="r", metadata_errors="ignore", options=dict(_VIDEO_OPTIONS)
            ) as source,
            av.open(out, mode="w", format="mp4") as target,
        ):
            if not source.streams.video:
                raise InvalidMotionError("The file has no video in it.")
            video = source.streams.video[0]
            video.thread_type = "AUTO"
            if video.width * video.height > _MAX_SOURCE_PIXELS:
                raise InvalidMotionError("The video's resolution is too high.")
            rate = float(video.average_rate or video.guessed_rate or fps)
            if not 1 <= rate <= _MAX_SOURCE_FPS:
                raise InvalidMotionError("The video has an unusual frame rate.")
            stream: Any = None
            for n, frame in enumerate(source.decode(video)):
                if time.monotonic() > deadline:
                    raise InvalidMotionError("The video took too long to read.")
                if n / rate > limit:
                    raise InvalidMotionError(f"The video is longer than {limit} seconds.")
                if frame.width * frame.height > _MAX_SOURCE_PIXELS:
                    raise InvalidMotionError("The video's resolution is too high.")
                if stream is None:
                    shape = frame.width / frame.height
                    if size is None:
                        height = min(frame.height, settings.AVATAR_MOTION_HEIGHT) & ~1
                        size = (max(2, round(height * shape) & ~1), max(2, height))
                    elif abs(shape - size[0] / size[1]) > 0.02:
                        raise InvalidMotionError(
                            "The two videos must have the same width-to-height shape."
                        )
                    stream = target.add_stream("libx264", rate=fps)
                    stream.width, stream.height = size
                    stream.pix_fmt = "yuv420p"
                    stream.options = {"crf": "15", "preset": "medium"}
                picture = frame.reformat(width=size[0], height=size[1], format="yuv420p")
                # Repeat or skip so that the clip keeps its real length.
                while written <= n * fps / rate + 1e-6:
                    copy = av.VideoFrame.from_ndarray(picture.to_ndarray(), format="yuv420p")
                    copy.pts = written
                    target.mux(stream.encode(copy))
                    written += 1
            if stream is None:
                raise InvalidMotionError("The file has no video in it.")
            target.mux(stream.encode(None))
    except InvalidMotionError:
        raise
    except (av.error.FFmpegError, OSError, ValueError) as e:
        raise InvalidMotionError("The file is not a video we can read.") from e
    if written < MIN_CLIP_SECONDS * fps:
        raise InvalidMotionError("The video is too short: at least one second is needed.")
    return out.getvalue(), {"width": size[0], "height": size[1], "frames": written}


# ── for the live stream ─────────────────────────────────────────────────────


class Motion:
    """
    One avatar's footage, decoded: packed yuv420p frames, read-only and shared
    by every session that shows it.
    """

    def __init__(self, listening: list, talking: list, size: tuple[int, int]) -> None:
        self.listening, self.talking, self.size = listening, talking, size
        # Frames of the talking clip that look like its first: places where
        # the hands are back at rest and the gesture can end. Always has 0.
        w, h = size
        first = _thumbnail(talking[0], w, h)
        self.rest = [
            i
            for i, frame in enumerate(talking)
            if i == 0 or float(np.abs(_thumbnail(frame, w, h) - first).mean()) < 2.0
        ]

    def way_back(self, pose: int) -> tuple[int, int]:
        """The nearest rest to `pose`: (frames away, direction to play in)."""
        n = len(self.talking)
        ahead = min((r - pose) % n for r in self.rest)
        behind = min((pose - r) % n for r in self.rest)
        return (ahead, 1) if ahead <= behind else (behind, -1)


def _thumbnail(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    luma = frame.reshape(-1)[: width * height].reshape(height, width)
    h, w = height // 8 * 8, width // 8 * 8
    return luma[:h, :w].reshape(h // 8, 8, w // 8, 8).mean(axis=(1, 3))


# Decoded clips are large (a ten-second 512x768 clip is ~150 MB), so a few
# avatars' worth are kept and sessions share them.
_CACHE_SIZE = 3
_cache: "OrderedDict[tuple, Motion]" = OrderedDict()
_cache_lock = threading.Lock()


def load_motion(listening: str, talking: str) -> Motion:
    """Decode an avatar's two clips, or return them from memory. Blocking."""
    key = tuple((p, os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in (listening, talking))
    # Held while decoding, so that two sessions opening together decode once.
    with _cache_lock:
        hit = _cache.get(key)
        if hit is None:
            idle, size = _decode(listening)
            speech, other = _decode(talking)
            if size != other:
                raise ValueError("the avatar's two clips differ in size")
            hit = _cache[key] = Motion(idle, speech, size)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        return hit


def _decode(path: str) -> tuple[list, tuple[int, int]]:
    import av

    frames = []
    size = (0, 0)
    with av.open(str(Path(path)), options=dict(_VIDEO_OPTIONS)) as container:
        for frame in container.decode(video=0):
            size = (frame.width, frame.height)
            pixels = frame.to_ndarray(format="yuv420p")
            pixels.flags.writeable = False
            frames.append(pixels)
    if not frames:
        raise ValueError(f"no frames in {path}")
    return frames, size


# Pictures blended across a cut, and how fast the hands return to rest when
# speech ends (frames of footage per frame shown).
FADE_FRAMES = 6
RETURN_SPEED = 2


class MotionPlayer:
    """
    What one stream shows from moment to moment.

    The stream asks for `idle()` whenever it has no sentence to play and
    passes every sentence frame through `spoken()`. Between them they keep the
    picture continuous: when speech stops mid-gesture (the reply is over, or
    the user interrupted) the gesture is brought back to rest before the
    listening clip takes over, and any cut that is left is cross-faded.
    """

    def __init__(self, motion: Motion) -> None:
        self.motion = motion
        self._listen_at = 0
        # Position in the talking clip of the picture last shown, while it was
        # one; None once back to listening.
        self._pose: Optional[int] = None
        self._left = 0  # footage frames still to go before rest
        self._direction = 1
        self._returning = False
        self._last: Optional[np.ndarray] = None
        self._fade_from: Optional[np.ndarray] = None
        self._fade = 0

    def spoken(self, pixels: np.ndarray, pose: Optional[int]) -> np.ndarray:
        """A frame of a sentence; `pose` is where in the talking clip it is."""
        n = len(self.motion.talking)
        carries_on = (
            not self._returning
            and self._pose is not None
            and pose is not None
            and (pose - self._pose) % n == 1 % n
        )
        self._returning = False
        self._pose = pose
        return self._show(pixels, cut=not carries_on)

    def idle(self) -> np.ndarray:
        """The next picture when nothing is being said."""
        motion = self.motion
        if self._pose is not None:
            if not self._returning:
                self._left, self._direction = motion.way_back(self._pose)
                self._returning = True
            if self._left > 0:
                step = min(RETURN_SPEED, self._left)
                self._left -= step
                self._pose = (self._pose + step * self._direction) % len(motion.talking)
                return self._show(motion.talking[self._pose], cut=False)
            self._pose = None
            self._returning = False
            self._listen_at = 0
            return self._show(motion.listening[0], cut=True)
        self._listen_at = (self._listen_at + 1) % len(motion.listening)
        return self._show(motion.listening[self._listen_at], cut=False)

    def _show(self, pixels: np.ndarray, *, cut: bool) -> np.ndarray:
        if cut and self._last is not None:
            self._fade_from, self._fade = self._last, FADE_FRAMES
        if self._fade > 0 and self._fade_from is not None:
            share = self._fade * 256 // (FADE_FRAMES + 1)
            self._fade -= 1
            pixels = (
                (
                    self._fade_from.astype(np.uint16) * share
                    + pixels.astype(np.uint16) * (256 - share)
                )
                >> 8
            ).astype(np.uint8)
            if self._fade == 0:
                self._fade_from = None
        self._last = pixels
        return pixels
