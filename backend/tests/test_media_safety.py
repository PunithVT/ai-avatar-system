"""
Uploads are decoded as what they are supposed to be, and as nothing else.

These run the real decoders (PyAV, Pillow) on real files: whether a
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
from app.media_safety import RecordingTooLong, UndecodableRecording, decode_recording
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


# ── The decoder ──────────────────────────────────────────────────────────────


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["concat", "dash", "hls"])
def test_playlists_are_never_followed(tmp_path, monkeypatch, kind):
    """The victim is where the playlist says, so only the allowlist is in the way."""
    victim = _encode(_tone(tmp_path / "v.wav", 12), tmp_path / "victim.m4a", "-c:a", "aac")
    monkeypatch.chdir(tmp_path)  # bytes resolve relative names from here
    body = {
        "concat": "ffconcat version 1.0\nfile 'victim.m4a'\n",
        "hls": f"#EXTM3U\n#EXT-X-TARGETDURATION:12\n#EXTINF:12,\n{victim}\n#EXT-X-ENDLIST\n",
        "dash": '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" '
        'profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" '
        'mediaPresentationDuration="PT12S"><Period><AdaptationSet mimeType="audio/mp4">'
        '<Representation id="1" bandwidth="64000" codecs="mp4a.40.2">'
        f"<BaseURL>{victim}</BaseURL></Representation></AdaptationSet></Period></MPD>",
    }[kind]
    playlist = tmp_path / "upload.webm"
    playlist.write_bytes(body.encode())
    for source in (str(playlist), playlist.read_bytes()):
        with pytest.raises(UndecodableRecording):
            decode_recording(source, 16000, 60)


def test_the_concat_attack_works_without_the_allowlist(tmp_path, monkeypatch):
    """Guards the test above: it must be the allowlist that refuses, not a broken playlist."""
    import app.media_safety as media

    _tone(tmp_path / "victim.wav", 2)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(media, "_RECORDING_OPTIONS", {})
    assert len(decode_recording(_concat_playlist("victim.wav"), 16000, 60)) == 32000


@pytest.mark.parametrize("channels", [1, 2, 3, 6, 8])
@pytest.mark.parametrize("rate", [8000, 44100, 192000])
def test_any_rate_and_channel_count_becomes_mono(tmp_path, rate, channels):
    path = tmp_path / "s.wav"
    t = np.arange(rate) / rate
    sf.write(str(path), np.stack([0.3 * np.sin(2 * np.pi * 440 * t)] * channels, axis=1), rate)
    got = decode_recording(str(path), 16000, 5)
    assert got.dtype == np.int16 and got.ndim == 1
    assert len(got) == pytest.approx(16000, abs=50)
    spectrum = np.abs(np.fft.rfft(got))
    assert np.argmax(spectrum) * 16000 / len(got) == pytest.approx(440, abs=2)


def test_decoding_stops_at_the_limit(tmp_path):
    """An hour of silence is a small file; it must not be decoded to find out."""
    import av

    path = tmp_path / "long.flac"
    sf.write(str(path), np.zeros(8000 * 3600, np.int16), 8000)
    assert path.stat().st_size < 1_000_000
    frames = []
    real = av.AudioResampler

    class Counting:
        def __init__(self, **kw):
            self.inner = real(**kw)

        def resample(self, frame):
            frames.append(frame.samples if frame is not None else 0)
            return self.inner.resample(frame)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(av, "AudioResampler", Counting)
        with pytest.raises(RecordingTooLong):
            decode_recording(str(path), 16000, 10)
    assert sum(frames) < 8000 * 20


def test_a_recording_cut_off_mid_write_yields_what_it_holds(tmp_path):
    path = _tone(tmp_path / "s.flac", 4)
    data = path.read_bytes()
    got = decode_recording(data[: len(data) // 2], 16000, 60)
    assert 16000 < len(got) < 64000


def _wav_claiming(rate, seconds=1):
    """A valid WAV whose header says `rate`, whatever it was made at."""
    import struct

    buf = io.BytesIO()
    sf.write(buf, np.zeros(8000 * seconds, np.int16), 8000, format="WAV", subtype="PCM_16")
    data = bytearray(buf.getvalue())
    at = data.index(b"fmt ") + 12
    data[at : at + 8] = struct.pack("<II", rate, min(rate * 2, 2**32 - 1))
    return bytes(data)


@pytest.mark.parametrize("rate", [1, 3, 130_000_007])
def test_an_implausible_sample_rate_is_refused_before_converting(monkeypatch, rate):
    """150 bytes claiming 1 Hz made one frame hours long: a 2 GB allocation."""
    import av

    def never(**kw):
        raise AssertionError("a resampler was built for it")

    monkeypatch.setattr(av, "AudioResampler", never)
    with pytest.raises(UndecodableRecording, match="sample rate"):
        decode_recording(_wav_claiming(rate), 16000, 60)


def test_a_frame_longer_than_the_limit_is_not_converted(monkeypatch):
    import av

    class NoResample:
        def __init__(self, **kw):
            pass

        def resample(self, frame):
            raise AssertionError("converted before checking")

    monkeypatch.setattr(av, "AudioResampler", NoResample)
    with pytest.raises(RecordingTooLong):
        decode_recording(_wav_claiming(4000), 16000, 0.01)


@needs_ffmpeg
def test_only_a_file_that_keeps_changing_format_is_refused(tmp_path):
    """Every change builds a resampler: 134 KB of them held a thread for 20 s."""
    wav = _tone(tmp_path / "s.wav", 0.5)
    parts = [
        _encode(wav, tmp_path / f"{rate}.aac", "-ar", str(rate)).read_bytes()
        for rate in (32000, 44100)
    ]
    once = decode_recording(b"".join(parts), 16000, 60)
    assert len(once) == pytest.approx(16000, abs=3000), "both halves, one change"
    with pytest.raises(UndecodableRecording, match="keeps changing"):
        decode_recording(b"".join(parts * 10), 16000, 60)


def test_decoding_has_a_deadline(tmp_path, monkeypatch):
    import app.media_safety as media

    monkeypatch.setattr(media, "_MAX_DECODE_SECS", -1.0)
    with pytest.raises(UndecodableRecording, match="too long to decode"):
        decode_recording(str(_tone(tmp_path / "s.wav", 1)), 16000, 60)


@needs_ffmpeg
def test_damaged_packets_cost_only_themselves(tmp_path):
    src = _encode(_tone(tmp_path / "s.wav", 20), tmp_path / "s.aac").read_bytes()
    rng = np.random.default_rng(1)
    for _ in range(150):
        data = bytearray(src)
        data[int(rng.integers(len(data)))] ^= int(rng.integers(1, 256))
        assert len(decode_recording(bytes(data), 16000, 60)) > 16000 * 19


@pytest.mark.parametrize("junk", [b"", b"\0" * 4096, b"not audio " * 500])
def test_junk_is_undecodable(junk):
    with pytest.raises(UndecodableRecording):
        decode_recording(junk, 16000, 60)


# ── Voice cloning ────────────────────────────────────────────────────────────


async def test_a_playlist_cannot_copy_another_users_recording(
    client, auth_headers, voice_dir, monkeypatch
):
    """Reported by Ugur Celik (ucsurf): the upload came back as the victim's voice."""
    victim = _tone(voice_dir / f"{uuid.uuid4()}.wav", 12)
    monkeypatch.chdir(voice_dir)
    r = await _clone(client, auth_headers, _concat_playlist(victim.name))
    assert r.status_code == 422, r.text
    assert [p.name for p in voice_dir.iterdir()] == [victim.name], "nothing left behind"


@needs_ffmpeg
@pytest.mark.parametrize(
    "ext,args",
    [
        ("webm", ["-c:a", "libopus"]),
        ("mp4", ["-c:a", "aac", "-movflags", "frag_keyframe+empty_moov"]),  # Safari
        ("m4a", ["-c:a", "aac"]),
        ("mp3", []),
        ("aac", []),
        ("ogg", ["-c:a", "libopus"]),
        ("flac", []),
        ("wav", []),
    ],
)
async def test_real_recordings_become_voices(client, auth_headers, voice_dir, tmp_path, ext, args):
    src = _encode(_tone(tmp_path / "in.wav", 12), tmp_path / f"s.{ext}", *args)
    r = await _clone(client, auth_headers, src.read_bytes(), src.name)
    assert r.status_code == 200, r.text
    assert 11.9 <= r.json()["duration"] <= 12.2
    stored = sf.info(str(voice_dir / f"{r.json()['id']}.wav"))
    assert (stored.samplerate, stored.channels) == (24000, 1)


async def test_the_stored_voice_does_not_grow_with_the_uploads_format(tmp_path):
    """A small FLAC at an extreme rate with 8 channels was stored as a 600 MB WAV."""
    src = tmp_path / "s.flac"
    sf.write(str(src), np.zeros((192000 * 12, 8), np.int16), 192000)
    out = tmp_path / "out.wav"
    assert voices._store_reference(src.read_bytes(), out) == 12.0
    assert out.stat().st_size < 600_000


@pytest.mark.parametrize(
    "seconds,status,said", [(2, 400, "too short"), (60.5, 200, ""), (70, 400, "too long")]
)
async def test_length_limits(client, auth_headers, voice_dir, tmp_path, seconds, status, said):
    payload = _tone(tmp_path / "s.wav", seconds, rate=8000).read_bytes()
    r = await _clone(client, auth_headers, payload, "s.wav")
    assert r.status_code == status, r.text
    if status != 200:
        assert said in r.json()["detail"]
        assert list(voice_dir.iterdir()) == [], "a refused sample leaves no file"


# ── Voice messages ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("problem", ["playlist", "too long"])
async def test_a_bad_voice_message_is_refused_with_a_reason(tmp_path, monkeypatch, problem):
    """Through the socket handler, with only the model faked."""
    import base64

    import app.services.stt as stt_module
    from app import websocket as wsmod

    class Model:
        calls = 0

        def transcribe(self, *a, **k):
            Model.calls += 1
            raise AssertionError("reached the model")

    monkeypatch.setattr(wsmod.stt_service, "provider", "whisper")
    monkeypatch.setattr(wsmod.stt_service, "model", Model())
    monkeypatch.setattr(stt_module, "MAX_RECORDING_SECS", 1)
    monkeypatch.setattr(wsmod, "_private_session_dir", lambda session_id, data: tmp_path)
    _tone(tmp_path / "other.wav", 0.5)
    payload = (
        _concat_playlist("other.wav")
        if problem == "playlist"
        else _tone(tmp_path / "long.wav", 3).read_bytes()
    )
    sent = []

    async def send(session_id, message):
        sent.append(message)

    mgr = wsmod.ConnectionManager()
    monkeypatch.setattr(mgr, "send_message", send)
    await mgr._handle_audio_inner("s", base64.b64encode(payload).decode())
    assert Model.calls == 0
    assert sent[-1]["type"] == "error"
    assert ("too long" if problem == "too long" else "Could not read") in sent[-1]["message"]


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


@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_phone_photo_is_turned_upright(tmp_path, orientation):
    """Against Pillow's own implementation, for every orientation there is."""
    from PIL import ImageOps

    corner = np.zeros((40, 60, 3), np.uint8)
    corner[:15, :25] = 255
    exif = Image.Exif()
    exif[0x0112] = orientation
    path = tmp_path / "me.png"
    Image.fromarray(corner).save(path, exif=exif)
    want = np.array(ImageOps.exif_transpose(Image.open(path)))
    assert np.array_equal(np.array(processor_module._open_image(str(path))), want)


def test_the_stored_photo_carries_no_rotation_tag(tmp_path):
    """Upright pixels plus the old tag would be turned twice by a browser."""
    exif = Image.Exif()
    exif[0x0112] = 6
    src, out = tmp_path / "me.jpg", tmp_path / "out.jpg"
    src.write_bytes(_image_bytes("JPEG", exif=exif))
    processor_module.avatar_processor._process_image_sync(str(src), str(out))
    assert 0x0112 not in Image.open(out).getexif()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
@pytest.mark.parametrize("damage", ["odd tag", "garbage"])
def test_damaged_exif_does_not_refuse_a_good_photo(tmp_path, fmt, damage):
    import struct

    if damage == "odd tag":  # orientation 6, then Make stored as a rational
        entries = struct.pack("<HHII", 0x0112, 3, 1, 6) + struct.pack("<HHII", 0x010F, 5, 1, 38)
        exif = b"Exif\0\0II*\0\x08\0\0\0\x02\0" + entries + b"\0" * 4 + struct.pack("<II", 1, 2)
    else:
        exif = b"Exif\0\0" + b"\xff\x13garbage" * 4
    path = tmp_path / "me.jpg"
    path.write_bytes(_image_bytes(fmt, exif=exif))
    size = processor_module._open_image(str(path)).size
    assert size == ((400, 300) if damage == "odd tag" else (300, 400))
