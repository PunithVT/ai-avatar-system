"""
What FFmpeg may do with a recording someone uploaded.

FFmpeg picks a demuxer from a file's CONTENTS, whatever its name, and some
demuxers are playlists: a few lines of text naming other files or URLs, which
FFmpeg then opens and decodes as if they had been the upload. A `concat`
playlist sent to the voice-cloning endpoint came back as a copy of another
user's recording.

So every place that hands user bytes to FFmpeg — the binary, or PyAV, which is
the same library — names the containers a recording can really be, and allows
nothing but local files.
"""

import io
from typing import Union

# Demuxer names, as FFmpeg spells them. None of these can refer to another
# file: MOV's external references are off by default in FFmpeg.
_RECORDING_DEMUXERS = "wav,flac,ogg,mp3,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,aac,amr,caf,aiff"

# For PyAV: av.open(..., options=RECORDING_OPTIONS)
RECORDING_OPTIONS = {
    "format_whitelist": _RECORDING_DEMUXERS,
    "protocol_whitelist": "file",
}

# For the ffmpeg binary. Input options: they must come before their `-i`.
RECORDING_INPUT_ARGS = [arg for k, v in RECORDING_OPTIONS.items() for arg in (f"-{k}", v)]


def check_recording(source: Union[str, bytes]) -> None:
    """
    Raise unless `source` (a path, or the encoded bytes) is a real recording.

    For decoders that open the file themselves and take no options, such as
    faster-whisper's. Reads the header only.
    """
    import av

    with av.open(
        io.BytesIO(source) if isinstance(source, bytes) else source,
        mode="r",
        metadata_errors="ignore",
        options=dict(RECORDING_OPTIONS),
    ):
        pass
