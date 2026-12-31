"""
Persistent SoulX-FlashHead worker.

Speaks the same line protocol as musetalk_worker.py (see its docstring), so
the animator drives both the same way:

  1. Start: one JSON line {"ckpt_dir": ..., "wav2vec_dir": ..., "model_type": "lite"}
  2. Loads and compiles the models once, writes "READY\\n".
  3. Loop: one JSON job line in, optional "frames" lines, one result line out.

It runs under FlashHead's OWN interpreter (torch 2.7), not the backend's
(torch 2.2, which MuseTalk needs), with the FlashHead checkout as its cwd:
upstream opens flash_head/configs/infer_params.yaml by relative path.
Nothing from the backend may be imported here.

The helpers that look like musetalk_worker.py's are copies on purpose: that
file imports MuseTalk at the top, which does not exist in this environment.
"""

import os
import sys

if __name__ == "__main__":
    # The parent reads this process's original stdout as a line protocol, and
    # upstream print()s timings on every denoising step. Keep the real stdout
    # for _reply() alone and send everything else to the stderr log.
    _PROTO = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
else:
    _PROTO = sys.stdout

import json  # noqa: E402
import math  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import traceback  # noqa: E402
import types  # noqa: E402
from collections import OrderedDict  # noqa: E402

import numpy as np  # noqa: E402

SEED = 42

# What pipeline.prepare_params() works out from the avatar image. It depends
# on nothing else, so it is kept per image instead of being redone for every
# sentence of a conversation.
_AVATAR_CACHE_SIZE = 8
_AVATAR_STATE = ("cond_image_dict", "cond_image_tensor_dict", "ref_img_latent_dict")
_avatar_cache: "OrderedDict[tuple, dict]" = OrderedDict()


class JobCancelled(Exception):
    """The parent abandoned this job; stop working on it."""


def _log(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def _reply(obj: dict) -> None:
    _PROTO.write(json.dumps(obj) + "\n")
    _PROTO.flush()


def _check_cancelled(job: dict) -> None:
    cancel_file = job.get("cancel_file")
    if cancel_file and os.path.exists(cancel_file):
        raise JobCancelled()


def _load_audio(path: str, sample_rate: int) -> np.ndarray:
    """The whole file as mono float32 at the model's sample rate."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(sample_rate), "-"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
    )  # fmt: skip
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not read the audio (exit {proc.returncode})")
    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    if not samples.size:
        raise RuntimeError("The audio is empty")
    return samples


def _encode_video(frames, audio_path: str, output_path: str, fps: int) -> None:
    """Encode BGR frames + the audio track into an MP4 in one ffmpeg pass."""
    h, w = frames[0].shape[:2]
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-i", audio_path,
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]  # fmt: skip
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=sys.stderr
    )
    try:
        for frame in frames:
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass  # ffmpeg died early; the return code below reports it
    rc = proc.wait()
    if rc != 0 or not os.path.isfile(output_path):
        raise RuntimeError(f"ffmpeg failed to encode the video (exit {rc})")


def _emit_frames(job_id, frames_dir: str, seq: int, block: np.ndarray) -> None:
    """Hand (n, H, W, 3) BGR frames to the parent, ahead of the video file."""
    path = os.path.join(frames_dir, f"{seq:06d}.bgr")
    # Renamed into place: the parent reads it the moment it sees the line.
    with open(path + ".tmp", "wb") as f:
        f.write(block.tobytes())
    os.replace(path + ".tmp", path)
    n, h, w = block.shape[:3]
    _reply(
        {
            "id": job_id,
            "status": "frames",
            "seq": seq,
            "count": n,
            "height": h,
            "width": w,
            "path": path,
        }
    )


def _use_avatar(fh, pipeline, image_path: str) -> None:
    """
    Point the pipeline at an avatar, at the start of a sentence.

    Every sentence starts from the photo itself, with the same seed. The
    pipeline carries the last frames of one chunk into the next, so without
    the reset a sentence would open on the end of whichever one ran before it
    — possibly another user's avatar.
    """
    import torch

    st = os.stat(image_path)
    key = (image_path, st.st_mtime_ns, st.st_size)
    state = _avatar_cache.get(key)
    if state is None:
        fh.get_base_data(
            pipeline, cond_image_path_or_dir=image_path, base_seed=SEED, use_face_crop=False
        )
        _avatar_cache[key] = {name: getattr(pipeline, name) for name in _AVATAR_STATE}
        while len(_avatar_cache) > _AVATAR_CACHE_SIZE:
            _avatar_cache.popitem(last=False)
    else:
        _avatar_cache.move_to_end(key)
        for name, value in state.items():
            setattr(pipeline, name, value)
        pipeline.reset_person_name(next(iter(state["cond_image_dict"])))
        pipeline.generator.manual_seed(SEED)
    # The VAE samples from the global generator, not the pipeline's own.
    torch.manual_seed(SEED)


def _generate(fh, pipeline, params: dict, samples: np.ndarray):
    """
    Yield (n, H, W, 3) uint8 BGR blocks covering the audio exactly.

    Follows upstream's "stream" mode: each chunk hears the last
    cached_audio_duration seconds, and its first motion_frames_num frames
    repeat the end of the chunk before it.
    """
    rate, fps = params["sample_rate"], params["tgt_fps"]
    overlap = params["motion_frames_num"]
    step = (params["frame_num"] - overlap) * rate // fps
    audio_end = params["cached_audio_duration"] * fps
    audio_start = audio_end - params["frame_num"]

    # The last chunk is padded with silence to a full one; the frames that
    # belong to the padding are not wanted.
    remaining = math.ceil(len(samples) * fps / rate)
    heard = np.zeros(params["cached_audio_duration"] * rate, dtype=np.float32)
    for start in range(0, len(samples), step):
        chunk = samples[start : start + step]
        chunk = np.pad(chunk, (0, step - len(chunk)))
        heard = np.concatenate([heard[step:], chunk])
        embedding = fh.get_audio_embedding(pipeline, heard, audio_start, audio_end)
        video = fh.run_pipeline(pipeline, embedding)[overlap:]
        block = video[:remaining].cpu().numpy().astype(np.uint8)
        remaining -= len(block)
        yield np.ascontiguousarray(block[..., ::-1])  # RGB -> BGR


def _run_job(job: dict, fh, pipeline, params: dict) -> None:
    _check_cancelled(job)
    samples = _load_audio(job["audio"], params["sample_rate"])
    _use_avatar(fh, pipeline, job["image"])

    frames_dir = job.get("frames_dir")
    if frames_dir:
        os.makedirs(frames_dir, exist_ok=True)
    blocks = []
    for seq, block in enumerate(_generate(fh, pipeline, params, samples)):
        # Before writing: the parent removes frames_dir when it abandons a job.
        _check_cancelled(job)
        blocks.append(block)
        if frames_dir:
            _emit_frames(job.get("id"), frames_dir, seq, block)
    frames = [frame for block in blocks for frame in block]
    _encode_video(frames, job["audio"], job["output"], params["tgt_fps"])


def _load(init: dict):
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("FlashHead needs an NVIDIA GPU; torch sees none")

    # Upstream imports its optional face-crop step unconditionally, and that
    # needs a mediapipe release no longer on PyPI. It is never used here:
    # avatars are cropped when they are uploaded.
    facecrop = types.ModuleType("flash_head.utils.facecrop")
    facecrop.process_image = None  # type: ignore[attr-defined]
    sys.modules["flash_head.utils.facecrop"] = facecrop

    from flash_head import inference as fh
    from flash_head.src.pipeline import flash_head_pipeline

    if not any(shutil.which(cc) for cc in ("cc", "gcc", "clang")):
        # torch.compile's GPU backend builds a small launcher with the system
        # compiler, and fails on the first job without one.
        _log("WARN: no C compiler found — models run uncompiled, which is slower")
        flash_head_pipeline.COMPILE_MODEL = False
        flash_head_pipeline.COMPILE_VAE = False

    pipeline = fh.get_pipeline(
        world_size=1,
        ckpt_dir=init["ckpt_dir"],
        model_type=init.get("model_type", "lite"),
        wav2vec_dir=init["wav2vec_dir"],
    )
    return fh, pipeline, fh.get_infer_params()


def _warm_up(fh, pipeline, params: dict) -> None:
    """
    Run one chunk of silence on a blank picture.

    torch.compile does its work on the first call, which can take minutes.
    Done before READY it is part of loading; left to the first job, it would
    run into that job's timeout and get the worker killed.
    """
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        image = os.path.join(tmp, "blank.png")
        Image.new("RGB", (params["width"], params["height"]), (128, 128, 128)).save(image)
        _use_avatar(fh, pipeline, image)
        for _ in _generate(fh, pipeline, params, np.zeros(params["sample_rate"] // 2, np.float32)):
            pass
    _avatar_cache.clear()


def main() -> None:
    init = json.loads(sys.stdin.readline())
    fh, pipeline, params = _load(init)
    _warm_up(fh, pipeline, params)
    _PROTO.write("READY\n")
    _PROTO.flush()

    for raw in sys.stdin:
        try:
            job = json.loads(raw)
        except json.JSONDecodeError:
            continue
        job_id = job.get("id")
        try:
            _run_job(job, fh, pipeline, params)
            _reply({"id": job_id, "status": "ok", "output": job["output"]})
        except JobCancelled:
            _reply({"id": job_id, "status": "cancelled"})
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            _reply({"id": job_id, "status": "error", "msg": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
