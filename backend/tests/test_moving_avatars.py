"""
Moving avatars: footage instead of a still (services/motion.py), from the
upload to the stream and the lip-sync worker.
"""

import asyncio
import importlib.util
import io
import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest

import app.websocket as wsmod
from app.config import settings
from app.services import motion as motion_mod
from app.services.motion import (
    FADE_FRAMES,
    InvalidMotionError,
    Motion,
    MotionPlayer,
    load_motion,
    normalize_clip,
)
from app.services.webrtc import AUDIO_RATE, AvatarStream
from tests.test_animator_protocol import animator  # noqa: F401  (fixture)

W, H = 32, 48


def _video(seconds=2.0, size=(64, 96), rate=25, fmt="mp4", codec="libx264", sound=False) -> bytes:
    import av

    out = io.BytesIO()
    with av.open(out, mode="w", format=fmt) as c:
        s = c.add_stream(codec, rate=rate)
        s.width, s.height, s.pix_fmt = size[0], size[1], "yuv420p"
        a = c.add_stream("aac", rate=48000, layout="mono") if sound else None
        for i in range(int(seconds * rate)):
            f = av.VideoFrame.from_ndarray(
                np.full((size[1], size[0], 3), i * 3 % 255, np.uint8), format="rgb24"
            )
            c.mux(s.encode(f))
        c.mux(s.encode(None))
        if a is not None:
            tone = av.AudioFrame.from_ndarray(np.zeros((1, 48000), np.float32), "fltp", "mono")
            tone.sample_rate = 48000
            c.mux(a.encode(tone))
            c.mux(a.encode(None))
    return out.getvalue()


def _flat(value, w=W, h=H):
    return np.full((h * 3 // 2, w), value, np.uint8)


# ── preparing uploads ────────────────────────────────────────────────────
def test_a_clip_is_scaled_retimed_and_silenced(monkeypatch):
    import av

    monkeypatch.setattr(settings, "AVATAR_MOTION_HEIGHT", 48)
    clip, info = normalize_clip(_video(2.0, (64, 96), rate=50, sound=True))
    assert info == {"width": 32, "height": 48, "frames": 50}
    with av.open(io.BytesIO(clip)) as c:
        assert not c.streams.audio
        assert c.streams.video[0].average_rate == 25
        assert sum(1 for _ in c.decode(video=0)) == 50


def test_the_second_clip_takes_the_first_ones_size_and_must_have_its_shape():
    _, info = normalize_clip(_video(1.0, (128, 192)), (64, 96))
    assert (info["width"], info["height"]) == (64, 96)
    with pytest.raises(InvalidMotionError, match="same width-to-height"):
        normalize_clip(_video(1.0, (96, 96)), (64, 96))


@pytest.mark.parametrize(
    "data, why",
    [
        (b"not a video at all", "not a video"),
        (b"ffconcat version 1.0\nfile /etc/passwd\n", "not a video"),
        (b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1/x.ts\n", "not a video"),
    ],
)
def test_what_is_not_a_video_is_refused(data, why):
    with pytest.raises(InvalidMotionError, match=why):
        normalize_clip(data)


def test_length_limits(monkeypatch):
    with pytest.raises(InvalidMotionError, match="too short"):
        normalize_clip(_video(0.4))
    monkeypatch.setattr(settings, "AVATAR_MOTION_MAX_SECONDS", 1)
    with pytest.raises(InvalidMotionError, match="longer than 1 seconds"):
        normalize_clip(_video(2.0))


def test_loaded_clips_are_shared_and_read_only(tmp_path):
    motion_mod._cache.clear()
    paths = []
    for kind in ("listening", "talking"):
        p = tmp_path / f"{kind}.mp4"
        p.write_bytes(normalize_clip(_video(1.0))[0])
        paths.append(str(p))
    first = load_motion(*paths)
    assert load_motion(*paths) is first
    assert first.size == (64, 96) and len(first.talking) == 25
    with pytest.raises(ValueError):
        first.talking[0][0, 0] = 1


# ── what is on screen ────────────────────────────────────────────────────
def _motion(listen=10, talk=40):
    # Listening is dark, talking is bright and brightest mid-gesture.
    listening = [_flat(10 + i) for i in range(listen)]
    talking = [_flat(100 + 3 * min(i, talk - i)) for i in range(talk)]
    return Motion(listening, talking, (W, H))


def test_listening_loops():
    player = MotionPlayer(_motion(listen=4))
    assert [int(player.idle()[0, 0]) for _ in range(6)] == [11, 12, 13, 10, 11, 12]


def test_a_gesture_cut_short_goes_back_to_rest_by_the_shorter_way():
    motion = _motion()
    for start, expected in ((6, [4, 2, 0]), (35, [37, 39, 0])):
        player = MotionPlayer(motion)
        for pose in range(start - 1, start + 1):
            player.spoken(_flat(200), pose)
        shown = [player.idle() for _ in range(3)]
        assert [int(s[0, 0]) for s in shown] == [int(motion.talking[p][0, 0]) for p in expected]
        # Then listening, faded in from where the gesture ended.
        after = [int(player.idle()[0, 0]) for _ in range(FADE_FRAMES + 1)]
        assert after == sorted(after, reverse=True) and after[-1] < 20 < after[0]


def test_consecutive_sentences_are_not_faded_and_a_jump_is():
    player = MotionPlayer(_motion())
    assert player.spoken(_flat(50), 38)[0, 0] == 50
    assert player.spoken(_flat(150), 39)[0, 0] == 150
    assert player.spoken(_flat(50), 0)[0, 0] == 50  # the clip came round again
    assert 50 < player.spoken(_flat(250), 20)[0, 0] < 100


async def _stream(motion):
    return await AvatarStream.create("unused", motion=motion)


async def test_the_stream_moves_while_idle_and_keeps_the_footage_shape():
    s = await _stream(_motion())
    assert s.size == (W, H)
    assert [int(s._take_video()[0, 0]) for _ in range(3)] == [11, 12, 13]
    await s.close()


async def test_a_sentence_picks_up_the_gesture_where_the_last_one_left_it(tmp_path):
    import soundfile as sf

    audio = tmp_path / "a.wav"
    sf.write(audio, np.zeros(AUDIO_RATE // 5, np.int16), AUDIO_RATE)  # 5 frames
    s = await _stream(_motion())
    assert s.next_pose() == 0
    for expected in (0, 5):
        assert s.next_pose() == expected
        clip = await s.begin_clip(str(audio), None, pose=s.next_pose())
        await clip.push(np.full((5, H, W, 3), 128, np.uint8))
        await clip.finish()
    assert [f.pose for f in s._video] == list(range(10))
    s.flush()
    assert s.next_pose() == 0, "interrupted: the next reply starts from rest"
    await s.close()


async def test_a_still_avatar_has_no_pose(tmp_path):
    s = AvatarStream(_flat(5, 32, 32), size=32, fps=25)
    assert s.next_pose() is None
    assert s._take_video()[0, 0] == 5
    await s.close()


# ── the worker ───────────────────────────────────────────────────────────
@pytest.fixture
def worker(monkeypatch):
    """musetalk_worker with a face parser that says "all of it is jaw"."""
    from PIL import Image

    stubs = {
        name: types.ModuleType(name)
        for name in (
            "musetalk",
            "musetalk.utils",
            "musetalk.utils.audio_processor",
            "musetalk.utils.blending",
            "musetalk.utils.face_parsing",
            "musetalk.utils.preprocessing",
            "musetalk.utils.utils",
            "transformers",
        )
    }
    stubs["musetalk.utils.audio_processor"].AudioProcessor = object
    stubs["musetalk.utils.face_parsing"].FaceParsing = object
    stubs["musetalk.utils.utils"].datagen = stubs["musetalk.utils.utils"].load_all_model = None
    stubs["transformers"].WhisperModel = object
    pre = stubs["musetalk.utils.preprocessing"]
    pre.coord_placeholder = (0.0, 0.0, 0.0, 0.0)
    pre.read_imgs = None
    pre.calls = []

    def boxes(paths, shift):
        pre.calls.append(len(paths))
        return [(20, 20, 44, 52)] * len(paths), None

    pre.get_landmark_and_bbox = boxes
    blending = stubs["musetalk.utils.blending"]
    blending.get_image = None

    def get_crop_box(box, expand):
        x, y, x1, y1 = box
        cx, cy, r = (x + x1) // 2, (y + y1) // 2, int(max(x1 - x, y1 - y) // 2 * expand)
        return [cx - r, cy - r, cx + r, cy + r], r

    blending.get_crop_box = get_crop_box
    blending.face_seg = lambda image, mode, fp: Image.new("L", image.size, 255)
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    path = Path(__file__).resolve().parent.parent / "musetalk_worker.py"
    spec = importlib.util.spec_from_file_location("musetalk_worker_motion", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.detector_calls = pre.calls
    return module


class _VAE:
    class vae:
        device = "cpu"

    made = 0

    def get_latents_for_unet(self, crop):
        import torch

        self.made += 1
        return torch.full((1, 8, 4, 4), float(crop.mean()))


def test_footage_is_prepared_once_and_then_read_back(worker, tmp_path):
    clip = tmp_path / "talk.mp4"
    clip.write_bytes(normalize_clip(_video(2.0))[0])
    job = {"motion": str(clip), "motion_cache": str(tmp_path / "c" / "talk.npz")}
    vae = _VAE()
    first = worker._prepare_motion(job, vae, None)
    assert len(first.latents) == 50 and vae.made == 50 and first.loops
    assert sum(worker.detector_calls) == 50

    worker._motion_cache.clear()  # as after a restart
    again = worker._prepare_motion(job, vae, None)
    assert vae.made == 50 and sum(worker.detector_calls) == 50, "read back, not made again"
    assert again.coords == first.coords
    assert all((a == b).all() for a, b in zip(again.latents, first.latents))
    assert all((a[0] == b[0]).all() and a[1] == b[1] for a, b in zip(again.masks, first.masks))

    (tmp_path / "c" / "talk.npz").write_bytes(b"torn")
    worker._motion_cache.clear()
    worker._prepare_motion(job, vae, None)
    assert vae.made == 100, "a damaged cache is made again, not fatal"


def test_face_boxes_are_steadied_and_gaps_filled(worker):
    none = (0.0, 0.0, 0.0, 0.0)
    jitter = [(100 + (i % 2) * 4, 50, 200, 180) for i in range(20)]
    jitter[7] = none
    steady = worker._steady_boxes(jitter)
    assert max(b[0] for b in steady) - min(b[0] for b in steady) <= 1
    with pytest.raises(RuntimeError, match="No face"):
        worker._steady_boxes([none] * 15 + [(1, 1, 9, 9)] * 5)


@pytest.mark.parametrize("box", [(20, 20, 44, 52), (2, 40, 40, 90)])
def test_blending_touches_only_the_mouth_and_survives_the_edge(worker, box):
    frame = np.random.default_rng(0).integers(0, 255, (96, 64, 3), np.uint8)
    before = frame.copy()
    x, y, x1, y1 = box
    mouth = np.full((y1 - y, x1 - x, 3), (1, 2, 3), np.uint8)
    out = worker._blend(frame, mouth, box, *worker._blend_mask(before, box, None))
    changed = np.argwhere((out != before).any(axis=2))
    assert len(changed)
    assert changed[:, 1].min() >= x - 2 and changed[:, 1].max() <= x1 + 2
    assert changed[:, 0].min() >= (y + y1) // 2 - 2, "the upper face is the footage's own"
    assert tuple(out[y1 - 4, (x + x1) // 2]) == (1, 2, 3)


# ── the animator and the API ─────────────────────────────────────────────
async def test_the_job_names_the_footage_and_where_to_start(animator, tmp_path, monkeypatch):  # noqa: F811
    seen = {}

    async def infer(image, audio, out, cache, on_frames=None, extra=None):
        seen.update(extra or {})
        return out

    async def prepared(path):
        seen["prepared"] = path

    monkeypatch.setattr(animator, "_worker_infer", infer)
    monkeypatch.setattr(animator, "prepare_motion", prepared)
    clip = tmp_path / "talk.mp4"
    await animator.animate(
        "a.jpg", "a.wav", str(tmp_path / "o.mp4"), motion_path=str(clip), motion_start=17
    )
    assert seen["prepared"] == str(clip)
    assert seen["motion"] == str(clip) and seen["motion_start"] == 17
    assert seen["motion_cache"].endswith(".npz")
    seen.clear()
    await animator.animate("a.jpg", "a.wav", str(tmp_path / "o.mp4"))
    assert not seen


class _Worker:
    """A running worker process: remembers what it is sent."""

    pid, returncode = 4321, None

    def __init__(self):
        self.stdin, self.jobs = self, []

    def write(self, line):
        self.jobs.append(json.loads(line))

    async def drain(self):
        pass


async def test_an_unusable_clip_is_only_tried_once_per_worker(animator, monkeypatch):  # noqa: F811
    worker = animator._worker_proc = _Worker()

    async def refused(*_):
        return {"status": "error", "msg": "No face in it"}

    monkeypatch.setattr(animator, "_read_result", refused)
    for _ in range(3):
        with pytest.raises(RuntimeError, match="No face in it"):
            await animator.prepare_motion("/clips/wall.mp4")
    assert len(worker.jobs) == 1
    worker.pid += 1  # a new one may do better
    with pytest.raises(RuntimeError):
        await animator.prepare_motion("/clips/wall.mp4")
    assert len(worker.jobs) == 2


async def test_interrupting_during_preparation_keeps_the_worker_reserved(
    animator,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    animator._worker_proc = _Worker()
    asked, done = asyncio.Event(), asyncio.Event()

    async def slow(*_):
        asked.set()
        await done.wait()
        return {"status": "ok"}

    monkeypatch.setattr(animator, "_read_result", slow)
    turn = asyncio.create_task(
        animator._animate_musetalk(
            "a.jpg", "a.wav", str(tmp_path / "o.mp4"), None, str(tmp_path / "t.mp4"), 0
        )
    )
    await asked.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert animator._worker_lock.locked(), "the worker is still busy"
    done.set()
    async with asyncio.timeout(2):
        while animator._worker_lock.locked():
            await asyncio.sleep(0)
    assert animator._motion_ready


@pytest.fixture
async def avatar(client, auth_headers):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (200, 150, 120)).save(buf, "PNG")
    r = await client.post(
        "/api/v1/avatars/upload",
        headers=auth_headers,
        data={"name": "Mover"},
        files={"file": ("a.png", buf.getvalue(), "image/png")},
    )
    assert r.status_code == 201, r.text
    assert r.json()["idle_video_url"] is None
    return r.json()


def _clips(listening=None, talking=None):
    return {
        "listening": ("l.mp4", listening or _video(1.0), "video/mp4"),
        "talking": ("t.mp4", talking or _video(1.2), "video/mp4"),
    }


async def test_clips_can_be_set_replaced_and_removed(client, auth_headers, avatar):
    from app.services.storage import storage_service

    url = f"/api/v1/avatars/{avatar['id']}/motion"
    r = await client.put(url, headers=auth_headers, files=_clips())
    assert r.status_code == 200, r.text
    first = r.json()["avatar_metadata"]["motion"]
    assert r.json()["idle_video_url"]
    paths = await wsmod.websocket_manager._resolve_motion(first)
    assert set(paths) == {"listening", "talking"}
    assert load_motion(paths["listening"], paths["talking"]).size == (64, 96)

    r = await client.put(url, headers=auth_headers, files=_clips())
    second = r.json()["avatar_metadata"]["motion"]
    assert second != first
    assert not Path(storage_service.get_local_path(first["talking"])).exists()

    # Editing other metadata leaves them, and cannot set them.
    meta = f"/api/v1/avatars/{avatar['id']}/metadata"
    r = await client.patch(meta, headers=auth_headers, json={"system_prompt": "hi"})
    assert r.json()["avatar_metadata"]["motion"] == second
    r = await client.patch(meta, headers=auth_headers, json={"motion": {"talking": "x"}})
    assert r.status_code == 422

    r = await client.delete(url, headers=auth_headers)
    assert "motion" not in r.json()["avatar_metadata"] and r.json()["idle_video_url"] is None
    assert not Path(storage_service.get_local_path(second["talking"])).exists()


async def test_deleting_the_avatar_deletes_its_clips(client, auth_headers, avatar):
    from app.services.storage import storage_service

    url = f"/api/v1/avatars/{avatar['id']}"
    r = await client.put(f"{url}/motion", headers=auth_headers, files=_clips())
    kept = Path(storage_service.get_local_path(r.json()["avatar_metadata"]["motion"]["talking"]))
    assert kept.exists()
    assert (await client.delete(url, headers=auth_headers)).status_code == 204
    assert not kept.exists()


async def test_bad_clips_are_explained_and_change_nothing(client, auth_headers, avatar):
    url = f"/api/v1/avatars/{avatar['id']}/motion"
    r = await client.put(url, headers=auth_headers, files=_clips(talking=b"nope"))
    assert r.status_code == 400 and "talking video" in r.json()["detail"]
    r = await client.put(url, headers=auth_headers, files=_clips(listening=_video(1.0, (96, 96))))
    assert r.status_code == 400 and "listening video" in r.json()["detail"]
    r = await client.get(f"/api/v1/avatars/{avatar['id']}", headers=auth_headers)
    assert r.json()["idle_video_url"] is None


async def test_someone_elses_avatar_cannot_be_given_clips(client, db_session, auth_headers, avatar):
    from app.models import Avatar, User

    other = User(email="other@example.com", username="other", hashed_password="x")
    db_session.add(other)
    await db_session.commit()
    row = await db_session.get(Avatar, avatar["id"])
    row.user_id = other.id
    await db_session.commit()
    url = f"/api/v1/avatars/{avatar['id']}/motion"
    assert (await client.put(url, headers=auth_headers, files=_clips())).status_code == 403
    assert (await client.delete(url, headers=auth_headers)).status_code == 403


async def test_missing_clips_leave_the_picture(tmp_path):
    assert await wsmod.websocket_manager._resolve_motion(None) is None
    assert (
        await wsmod.websocket_manager._resolve_motion({"listening": "gone", "talking": "gone"})
        is None
    )


def test_the_face_is_searched_for_near_the_last_one_then_everywhere(worker, monkeypatch):
    def square_at(x, y):
        frame = np.zeros((400, 300, 3), np.uint8)
        frame[y : y + 30, x : x + 20] = 255
        return frame

    searched = []

    def detector(paths, shift):
        out = []
        for path in paths:
            picture = worker.cv2.imread(path)
            searched.append(picture.shape[:2])
            ys, xs = np.nonzero(picture[..., 0])
            out.append(
                (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
                if len(xs)
                else (0.0, 0.0, 0.0, 0.0)
            )
        return out, None

    monkeypatch.setattr(worker, "get_landmark_and_bbox", detector)
    # Near, at the picture's edge-side of the area, gone from it, not there at all.
    frames = [square_at(105, 102), square_at(120, 110), square_at(250, 350)]
    frames.append(np.zeros((400, 300, 3), np.uint8))
    assert worker._find_faces(frames, (100, 100, 120, 130)) == [
        (105, 102, 125, 132),
        (120, 110, 140, 140),
        (250, 350, 270, 380),
        (0.0, 0.0, 0.0, 0.0),
    ]
    assert searched == [(90, 80)] * 4 + [(400, 300)] * 2
