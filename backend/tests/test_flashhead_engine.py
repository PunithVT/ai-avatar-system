"""
The optional FlashHead engine.

It needs an NVIDIA GPU, so nothing here shows that the picture is good or that
it keeps up with speech. Covered: the real worker script against a stand-in for
upstream's API (frame counts, colour order, no state carried between
sentences, interruption), how the animator starts it, and that every way of
not having it ends in the still image rather than a failed turn.
"""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from app.config import settings
from app.services.animator import AvatarAnimator

WORKER = Path(__file__).resolve().parent.parent / "flashhead_worker.py"

# Upstream's numbers for the Lite model: 33 frames a chunk, 9 of them overlap.
FPS, STEP = 25, 24


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    """
    `flash_head` and `torch` stand-ins. Every frame is a flat colour: red is
    the avatar's own red, green counts the chunks since the last reset (what
    would leak between sentences), blue is the frame's place in the chunk.
    """
    root = tmp_path_factory.mktemp("stub")
    pipeline = root / "flash_head" / "src" / "pipeline"
    pipeline.mkdir(parents=True)
    for d in (root / "flash_head", root / "flash_head" / "src", pipeline):
        (d / "__init__.py").write_text("")
    (pipeline / "flash_head_pipeline.py").write_text(
        "import flash_head.utils.facecrop\nCOMPILE_MODEL = COMPILE_VAE = True\n"
    )
    (root / "torch.py").write_text(
        textwrap.dedent(
            """
            import os
            class cuda:
                @staticmethod
                def is_available():
                    return not os.environ.get("NO_CUDA")
            def manual_seed(seed): pass
            """
        )
    )
    (root / "flash_head" / "inference.py").write_text(
        textwrap.dedent(
            """
            import os, sys
            import numpy as np
            from PIL import Image
            print("noise on stdout at import")

            class Video(np.ndarray):
                def cpu(self): return self
                def numpy(self): return np.asarray(self)

            class Generator:
                def manual_seed(self, seed): pass

            class Pipeline:
                generator = Generator()
                def reset_person_name(self, name):
                    self.red = self.cond_image_tensor_dict[name]
                    self.chunks = 0

            def get_pipeline(world_size, ckpt_dir, model_type, wav2vec_dir):
                assert (world_size, model_type) == (1, "lite")
                return Pipeline()

            def get_infer_params():
                return dict(frame_num=33, motion_frames_num=9, tgt_fps=25, sample_rate=16000,
                            cached_audio_duration=8, height=4, width=4)

            def get_base_data(p, cond_image_path_or_dir, base_seed, use_face_crop):
                print("PREPARED", cond_image_path_or_dir, file=sys.stderr)
                red = Image.open(cond_image_path_or_dir).convert("RGB").getpixel((0, 0))[0]
                p.cond_image_dict = {"a": None}
                p.cond_image_tensor_dict = {"a": red}
                p.ref_img_latent_dict = {"a": None}
                p.reset_person_name("a")

            def get_audio_embedding(p, audio, start, end):
                assert (len(audio), start, end) == (8 * 16000, 167, 200)
                return audio

            def run_pipeline(p, embedding):
                print("[generate] timings")
                p.chunks += 1
                if p.chunks == 2 and os.environ.get("CANCEL_FILE"):
                    open(os.environ["CANCEL_FILE"], "w").close()
                video = np.zeros((33, 4, 4, 3), np.float32)
                video[..., 0] = p.red
                video[..., 1] = p.chunks
                video[..., 2] = np.arange(33)[:, None, None]
                return video.view(Video)
            """
        )
    )
    return root


def _audio(path: Path, seconds: float) -> str:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i"]
        + [f"sine=300:duration={seconds}:sample_rate=24000", str(path)],
        check=True,
    )
    return str(path)


def _image(path: Path, red: int) -> str:
    from PIL import Image

    Image.new("RGB", (4, 4), (red, 0, 0)).save(path)
    return str(path)


def _run(stub, tmp_path, jobs, **env):
    init = {"ckpt_dir": "c", "wav2vec_dir": "w", "model_type": "lite"}
    return subprocess.run(
        [sys.executable, str(WORKER)],
        input="".join(json.dumps(line) + "\n" for line in [init, *jobs]),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env={"PYTHONPATH": str(stub), "PATH": "/usr/local/bin:/usr/bin:/bin", **env},
    )


def _job(tmp_path, name: str, image: str, audio: str) -> dict:
    return {
        "id": name,
        "image": image,
        "audio": audio,
        "output": str(tmp_path / f"{name}.mp4"),
        "frames_dir": str(tmp_path / f"{name}.frames"),
        "cancel_file": str(tmp_path / f"{name}.cancel"),
    }


def _frames(replies, job_id) -> np.ndarray:
    blocks = [
        np.fromfile(r["path"], np.uint8).reshape(r["count"], r["height"], r["width"], 3)
        for r in replies
        if r["id"] == job_id and r["status"] == "frames"
    ]
    return np.concatenate(blocks)


# ── the worker ───────────────────────────────────────────────────────────
def test_frames_cover_the_audio_and_nothing_leaks_between_sentences(stub, tmp_path):
    audio = _audio(tmp_path / "a.wav", 2.3)
    one, two = _image(tmp_path / "one.png", 200), _image(tmp_path / "two.png", 90)
    jobs = [
        _job(tmp_path, "first", one, audio),
        _job(tmp_path, "other", two, audio),
        _job(tmp_path, "again", one, audio),
    ]
    proc = _run(stub, tmp_path, jobs)
    assert proc.returncode == 0, proc.stderr[-3000:]
    ready, *lines = proc.stdout.splitlines()
    assert ready == "READY", "upstream's prints must not reach the protocol"
    replies = [json.loads(line) for line in lines]
    assert [r["id"] for r in replies if r["status"] == "ok"] == ["first", "other", "again"]

    first = _frames(replies, "first")
    assert len(first) == 58, "2.3 s at 25 fps, without the padding of the last chunk"
    # BGR: blue is the place in the chunk, starting after the 9 overlap frames.
    assert first[0, 0, 0].tolist() == [9, 1, 200]
    assert first[STEP, 0, 0].tolist() == [9, 2, 200]
    assert _frames(replies, "other")[0, 0, 0].tolist() == [9, 1, 90]
    assert np.array_equal(_frames(replies, "again"), first)
    assert proc.stderr.count(f"PREPARED {one}") == 1, "an avatar is prepared once"

    import av

    with av.open(jobs[0]["output"]) as container:
        assert sum(1 for _ in container.decode(video=0)) == 58
        assert container.streams.audio


def test_an_interrupted_job_stops_and_the_next_one_runs(stub, tmp_path):
    image = _image(tmp_path / "a.png", 200)
    long = _job(tmp_path, "long", image, _audio(tmp_path / "long.wav", 5))
    short = _job(tmp_path, "short", image, _audio(tmp_path / "short.wav", 0.5))
    proc = _run(stub, tmp_path, [long, short], CANCEL_FILE=long["cancel_file"])
    replies = [json.loads(line) for line in proc.stdout.splitlines()[1:]]
    assert [(r["id"], r["status"]) for r in replies] == [
        ("long", "frames"),
        ("long", "cancelled"),
        ("short", "frames"),
        ("short", "ok"),
    ]
    assert "Traceback" not in proc.stderr


def test_a_bad_job_is_reported_and_the_worker_carries_on(stub, tmp_path):
    image = _image(tmp_path / "a.png", 200)
    (tmp_path / "bad.wav").write_text("not audio")
    bad = _job(tmp_path, "bad", image, str(tmp_path / "bad.wav"))
    good = _job(tmp_path, "good", image, _audio(tmp_path / "good.wav", 0.5))
    replies = [json.loads(x) for x in _run(stub, tmp_path, [bad, good]).stdout.splitlines()[1:]]
    assert replies[0]["status"] == "error" and "audio" in replies[0]["msg"]
    assert replies[-1]["status"] == "ok"


def test_without_cuda_the_worker_says_so_instead_of_becoming_ready(stub, tmp_path):
    proc = _run(stub, tmp_path, [], NO_CUDA="1")
    assert proc.returncode != 0 and proc.stdout == ""
    assert "needs an NVIDIA GPU" in proc.stderr


# ── the animator ─────────────────────────────────────────────────────────
@pytest.fixture
def make(monkeypatch, tmp_path):
    def _make(code=True, python=True, device="cuda") -> AvatarAnimator:
        root = tmp_path / "SoulX-FlashHead"
        if code:
            (root / "flash_head").mkdir(parents=True)
            (root / "flash_head" / "inference.py").write_text("")
        if python:
            (root / "venv" / "bin").mkdir(parents=True)
            (root / "venv" / "bin" / "python").symlink_to(sys.executable)
        monkeypatch.setattr(settings, "AVATAR_ENGINE", "flashhead")
        monkeypatch.setattr(settings, "FLASHHEAD_PATH", str(root))
        monkeypatch.setattr(settings, "FLASHHEAD_PYTHON", "")
        a = AvatarAnimator()
        a.device = device
        return a

    return _make


@pytest.mark.parametrize("missing", [{"code": False}, {"python": False}, {"device": "cpu"}])
async def test_without_what_it_needs_it_is_the_still_image(make, missing):
    a = make(**missing)
    assert await a.still_image_only() is True
    assert a.engine == "simple"


async def test_it_runs_under_its_own_interpreter(make, monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHONPATH", "/backend/packages")
    a = make()
    assert await a.still_image_only() is False
    argv, cwd, init, timeout = a._worker_launch()
    root = (tmp_path / "SoulX-FlashHead").resolve()
    # The symlink itself: resolved, it would be the interpreter outside the venv.
    assert argv == [str(root / "venv" / "bin" / "python"), str(WORKER)]
    assert cwd == root and init["model_type"] == "lite"
    assert timeout >= 600, "loading includes compiling the models"
    assert a._worker_env["PYTHONPATH"] == str(root)
    assert a.worker_state() == "flashhead (worker not started)"


async def test_animate_goes_through_the_worker_and_reports_the_engine(
    make, stub, monkeypatch, tmp_path
):
    """The parent and the real worker script together."""
    a = make()
    monkeypatch.setattr(settings, "FLASHHEAD_PYTHON", sys.executable)
    await a.initialize()
    a._worker_env["PYTHONPATH"] = str(stub)
    got, report = [], {}

    async def on_frames(batch):
        got.append(batch)

    out = str(tmp_path / "v.mp4")
    try:
        image, audio = _image(tmp_path / "a.png", 200), _audio(tmp_path / "a.wav", 2.3)
        assert await a.animate(image, audio, out, on_frames=on_frames, report=report) == out
        assert report == {"engine": "flashhead"}
        assert [len(b) for b in got] == [24, 24, 10]
        assert a.worker_state() == "flashhead (worker ready)" and a.lipsync_fps
    finally:
        await a.shutdown()
