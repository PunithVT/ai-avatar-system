"""
Decoding recordings people upload. The one place user audio meets FFmpeg.

FFmpeg picks a demuxer from a file's CONTENTS, whatever its name, and some
demuxers are playlists: a few lines of text naming other files or URLs, which
FFmpeg then opens and decodes as if they had been the upload. A `concat`
playlist sent to the voice-cloning endpoint came back as a copy of another
user's recording; a DASH manifest could name any path on the server. So the
containers a recording can really be are listed, and nothing else is opened.

The second danger is size. Silence compresses to almost nothing, and the
sample rate and channel count are whatever the file claims, so neither the
upload's size nor its duration bounds the memory it takes to decode. Audio is
therefore converted to mono at the caller's rate as it is read, and reading
stops at the caller's limit.
"""

import io
from typing import Union

import numpy as np

# Demuxer names, as FFmpeg spells them. None of these can refer to another
# file: MOV's external references are off by default in FFmpeg.
_RECORDING_OPTIONS = {
    "format_whitelist": "wav,flac,ogg,mp3,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,aac,amr,caf,aiff",
    "protocol_whitelist": "file",
}


class UndecodableRecording(ValueError):
    """The upload is not a recording we can read."""


class RecordingTooLong(ValueError):
    """The recording runs past the caller's limit."""


def decode_recording(source: Union[str, bytes], rate: int, max_seconds: float) -> np.ndarray:
    """
    Decode a path or encoded bytes to mono int16 samples at `rate`. Blocking.

    Raises UndecodableRecording, or RecordingTooLong as soon as the limit is
    passed (nothing beyond it is decoded). Damaged packets are skipped, so a
    recording cut off mid-write still yields what it holds.
    """
    import av

    max_samples = int(max_seconds * rate)
    pieces: list[np.ndarray] = []
    total = 0
    resampler = None
    layout_seen = None

    def take(frames) -> None:
        nonlocal total
        for frame in frames:
            samples = frame.to_ndarray().reshape(-1)
            pieces.append(samples)
            total += len(samples)
        if total > max_samples:
            raise RecordingTooLong(f"recording is longer than {max_seconds:.0f}s")

    try:
        with av.open(
            io.BytesIO(source) if isinstance(source, bytes) else source,
            mode="r",
            metadata_errors="ignore",
            options=dict(_RECORDING_OPTIONS),
        ) as container:
            if not container.streams.audio:
                raise UndecodableRecording("no audio in the file")
            for packet in container.demux(container.streams.audio[0]):
                try:
                    frames = packet.decode()
                except av.error.InvalidDataError:
                    continue
                for frame in frames:
                    # A stream may change format part-way; a resampler cannot.
                    layout = (frame.format.name, frame.layout.name, frame.sample_rate)
                    if layout != layout_seen:
                        if resampler is not None:
                            take(resampler.resample(None))
                        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
                        layout_seen = layout
                    take(resampler.resample(frame))
            if resampler is not None:
                take(resampler.resample(None))
    except (av.error.FFmpegError, OSError) as e:
        raise UndecodableRecording(str(e)) from e
    if not total:
        raise UndecodableRecording("no audio could be decoded")
    return np.concatenate(pieces)
