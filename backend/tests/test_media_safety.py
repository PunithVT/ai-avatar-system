"""
Uploads are decoded as what they are supposed to be, and as nothing else.

These run the real decoders (ffmpeg, PyAV, Pillow) on real files: whether a
playlist is followed is decided inside FFmpeg, so a mocked command line would
prove only that we typed the flags.
"""

import io
import shutil
import subprocess
import uuid

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

import app.api.v1.voices as voices
from app.config import settings
from app.media_safety import check_recording
from app.services import avatar_processor as processor_module

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _tone(path, seconds, rate=24000):
    t = np.arange(int(seconds * rate)) / rate
    sf.write(str(path), 0.3 * np.sin(2 * np.pi * 440 * t), rate)
    return path


def _encode(src, dst, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *args, str(dst)], check=True)
    return dst


def _concat_playlist(name):
    return f"ffconcat version 1.0\nfile '{name}'\n# {'A' * 1000}\n".encode()


@pytest.fixture
def voice_dir(tmp_path, monkeypatch):
    d = tmp_path / "voice_profiles"
    d.mkdir()
    monkeypatch.setattr(voices, "VOICE_DIR", d)
    monkeypatch.setattr(voices, "VOICE_INDEX", d / "index.json")
    return d


async def _clone(client, headers, payload, filename="sample.webm"):
    return await client.post(
        "/api/v1/voices/clone",
        data={"name": "mine", "language": "en"},
        files={"audio": (filename, payload, "audio/webm")},
        headers=headers,
    )


# ── Voice cloning ────────────────────────────────────────────────────────────


@needs_ffmpeg
async def test_a_playlist_cannot_copy_another_users_recording(client, auth_headers, voice_dir):
    """Reported by Ugur Celik (ucsurf): the upload came back as the victim's voice."""
    victim = _tone(voice_dir / f"{uuid.uuid4()}.wav", 12)
    r = await _clone(client, auth_headers, _concat_playlist(victim.name))
    assert r.status_code == 422, r.text
    assert [p.name for p in voice_dir.iterdir()] == [victim.name], "nothing left behind"


@needs_ffmpeg
@pytest.mark.parametrize(
    "ext,args",
    [
        ("webm", ["-c:a", "libopus"]),
        ("mp4", ["-c:a", "aac"]),  # Safari's MediaRecorder
        ("m4a", ["-c:a", "aac"]),
        ("mp3", []),
        ("aac", []),
        ("ogg", ["-c:a", "libopus"]),
        ("flac", []),
    ],
)
async def test_real_recordings_still_become_voices(
    client, auth_headers, voice_dir, tmp_path, ext, args
):
    src = _encode(_tone(tmp_path / "s.wav", 12), tmp_path / f"s.{ext}", *args)
    r = await _clone(client, auth_headers, src.read_bytes(), src.name)
    assert r.status_code == 200, r.text
    assert 11.9 <= r.json()["duration"] <= 12.2
    assert sf.info(str(voice_dir / f"{r.json()['id']}.wav")).duration == pytest.approx(12, abs=0.2)


@needs_ffmpeg
@pytest.mark.parametrize("ext", ["flac", "webm"])
async def test_a_long_recording_is_refused_without_decoding_all_of_it(tmp_path, ext):
    """Silence compresses to almost nothing; an hour of it must not reach the disk."""
    src = tmp_path / f"long.{ext}"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        + ["-t", "600", str(src)],
        check=True,
    )
    out = tmp_path / "out.wav"
    duration = voices._store_reference(src.read_bytes(), out)
    assert voices.MAX_DURATION_SECS < duration <= voices.MAX_DURATION_SECS + 1.1


@pytest.mark.parametrize("seconds,said", [(2, "too short"), (70, "too long")])
async def test_a_refused_length_leaves_no_file(
    client, auth_headers, voice_dir, tmp_path, seconds, said
):
    payload = _tone(tmp_path / "s.wav", seconds, rate=8000).read_bytes()
    r = await _clone(client, auth_headers, payload, "s.wav")
    assert r.status_code == 400 and said in r.json()["detail"]
    assert list(voice_dir.iterdir()) == []


# ── Voice messages (Whisper opens these through PyAV) ────────────────────────


def test_a_playlist_is_not_a_voice_message(tmp_path, monkeypatch):
    from app.services.stt import STTService

    _tone(tmp_path / "other.wav", 1)
    playlist = tmp_path / "input.webm"
    playlist.write_bytes(_concat_playlist("other.wav"))
    monkeypatch.chdir(tmp_path)  # bytes resolve against the working directory

    class Model:
        def transcribe(self, *a, **k):
            raise AssertionError("the playlist reached the decoder")

    stt = STTService()
    stt.model = Model()
    for source in (str(playlist), playlist.read_bytes()):
        with pytest.raises(sf.LibsndfileError):
            stt._transcribe_sync(source, "en")


@needs_ffmpeg
@pytest.mark.parametrize("ext", ["webm", "mp4", "ogg", "wav"])
def test_real_voice_messages_pass(tmp_path, ext):
    wav = _tone(tmp_path / "s.wav", 1)
    src = wav if ext == "wav" else _encode(wav, tmp_path / f"m.{ext}")
    check_recording(str(src))
    check_recording(src.read_bytes())


# ── Avatar photos ────────────────────────────────────────────────────────────


async def _upload(client, headers, payload, name="me.jpg"):
    return await client.post(
        "/api/v1/avatars/upload",
        data={"name": "me"},
        files={"file": (name, payload, "image/jpeg")},
        headers=headers,
    )


def _image_bytes(fmt, size=(300, 400), **kw):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, format=fmt, **kw)
    return buf.getvalue()


@pytest.mark.parametrize("fmt", ["EPS", "TIFF", "GIF", "BMP"])
async def test_only_advertised_formats_are_decoded(client, auth_headers, fmt):
    """An EPS named .jpg used to be handed to Ghostscript."""
    r = await _upload(client, auth_headers, _image_bytes(fmt))
    assert r.status_code == 400 and "not a valid image" in r.json()["detail"]


async def test_a_truncated_photo_is_the_clients_error(client, auth_headers):
    noise = np.random.default_rng(0).integers(0, 255, (300, 300, 3), np.uint8)
    buf = io.BytesIO()
    Image.fromarray(noise).save(buf, format="PNG")
    r = await _upload(client, auth_headers, buf.getvalue()[:5000], "me.png")
    assert r.status_code == 400, r.text


async def test_an_image_too_large_to_decode_is_refused(client, auth_headers, monkeypatch):
    monkeypatch.setattr(processor_module, "MAX_IMAGE_PIXELS", 100_000)
    r = await _upload(client, auth_headers, _image_bytes("PNG"), "me.png")
    assert r.status_code == 400 and "too large" in r.json()["detail"]


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_advertised_formats_open(tmp_path, fmt):
    path = tmp_path / "me.jpg"
    path.write_bytes(_image_bytes(fmt))
    assert processor_module._open_image(str(path)).size == (300, 400)
    assert len(settings.ALLOWED_EXTENSIONS) >= 3


def test_a_phone_photo_is_turned_upright(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to view
    path = tmp_path / "me.jpg"
    path.write_bytes(_image_bytes("JPEG", exif=exif))
    assert processor_module._open_image(str(path)).size == (400, 300)
