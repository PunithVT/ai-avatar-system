"""
Persistent MuseTalk worker.

Lifecycle:
  1. Start: reads one JSON line {
       "unet_model_path": ...,
       "unet_config": ...,
       "whisper_dir": ...,
       "vae_type": ...,
       "use_float16": true/false   <- optional, default false (enable on GPU for ~2x speedup)
     }
  2. Loads all models once, writes "READY\\n" on the protocol channel.
  3. Loop: reads one JSON job line {
           "id": ..., "image": ..., "audio": ...,
           "output": ..., "coord_cache": ...,
           "cancel_file": ...,   <- if this path appears, drop the job
           "frames_dir": ...,    <- optional; see "Frames as they are made"
           "motion": ...,        <- optional; see "Moving avatars"
           "motion_cache": ..., "motion_start": ...}
           runs inference, writes {"id":...,"status":"ok","output":...}\\n
           or {"id":...,"status":"error","msg":...}\\n

Moving avatars
A job that names a "motion" video is rendered over that footage instead of
over the still image: frame i of the sentence is frame (motion_start + i) of
the video, which repeats from the top when it runs out (it is expected to loop
cleanly) with only the mouth replaced. Finding the face in every frame of it
takes far longer than a sentence may, so it is done once and kept in
"motion_cache"; {"id":..., "op": "prepare", "motion":..., "motion_cache":...}
does just that part, ahead of the first sentence.

Frames as they are made
A job that names a "frames_dir" also gets its composited frames one UNet
batch at a time, before the video file exists: each batch is written there as
<seq:06d>.bgr (raw uint8, BGR, shape (count, height, width, 3)) and announced
with {"id":...,"status":"frames","seq":k,"count":n,"height":H,"width":W,
"path":...}\\n. The file is complete when the line is sent (it is written
under another name and renamed). The MP4 and the final "ok" follow exactly as
without it. A job with no "frames_dir" writes and says nothing extra.

All paths may be absolute or relative to cwd (the MuseTalk repo root).

THE PROTOCOL CHANNEL IS NOT sys.stdout
The parent reads this process's original stdout as a line protocol. Upstream
MuseTalk prints to stdout freely — load_all_model() announces the UNet path
before any model is loaded, preprocessing prints "reading images..." on every
job — and each of those lines landed in the protocol stream. The parent took
the first one for the READY line, decided the worker had failed to start, and
killed it; lip-sync fell back to the static image on every sentence.

So before anything else is imported, the original stdout is duplicated onto a
private handle that only _reply() writes to, and fd 1 itself is pointed at
stderr. Every print() in every library — and anything a child process such as
ffmpeg writes — now goes to the stderr log, and cannot reach the parent.
"""

import os
import sys

if __name__ == "__main__":
    _PROTO = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
else:
    # Imported rather than run (the test suite loads the pure helpers this
    # way): leave the importing process's streams alone.
    _PROTO = sys.stdout

import concurrent.futures  # noqa: E402
import json  # noqa: E402
import pickle  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import traceback  # noqa: E402
from collections import OrderedDict  # noqa: E402
from typing import Any, List  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import torch  # noqa: E402
from musetalk.utils.audio_processor import AudioProcessor  # noqa: E402
from musetalk.utils.blending import get_image  # noqa: E402
from musetalk.utils.face_parsing import FaceParsing  # noqa: E402
from musetalk.utils.preprocessing import (  # noqa: E402
    coord_placeholder,
    get_landmark_and_bbox,
    read_imgs,
)
from musetalk.utils.utils import datagen, load_all_model  # noqa: E402
from transformers import WhisperModel  # noqa: E402

try:
    from musetalk.utils.blending import face_seg, get_crop_box  # noqa: E402
except ImportError:  # a clone without them: every frame goes through get_image
    face_seg = get_crop_box = None

FPS = 25
EXTRA_MARGIN = 10
BATCH_SIZE = 8
AUDIO_PAD_L = 2
AUDIO_PAD_R = 2


# Prepared avatars kept in memory: (coords, frames, VAE latents) per image.
# Face detection and the VAE encode depend only on the avatar image, which is
# the same for every sentence of a conversation, so redoing them per job was
# pure overhead on the path that decides time-to-first-frame.
_AVATAR_CACHE_SIZE = 8
_avatar_cache: "OrderedDict[tuple, tuple]" = OrderedDict()


class JobCancelled(Exception):
    """The parent abandoned this job; stop working on it."""


def _check_cancelled(job) -> None:
    """
    Stop if the parent has asked for this job to be dropped.

    The signal is a file, because this process is single-threaded and busy:
    it cannot read another line from stdin until the current job returns.
    Without a way to stop, a job whose caller had gone (the user spoke over
    the avatar) ran to completion anyway, and the reply the user was now
    actually waiting for queued behind work nobody would ever watch.
    """
    cancel_file = job.get("cancel_file")
    if cancel_file and os.path.exists(cancel_file):
        raise JobCancelled()


def _reply(obj: dict):
    _PROTO.write(json.dumps(obj) + "\n")
    _PROTO.flush()


class _VideoWriter:
    """
    Encodes BGR frames + the audio track into an MP4 in ONE ffmpeg pass, as
    the frames are made: by the time the last one exists the file is nearly
    done, instead of the whole encode starting there and holding up the next
    sentence.

    Frames are piped raw. argv list, not a shell string: a path containing a
    space used to split into two arguments, and os.system() ignored the exit
    code — a failed mux still reported "ok" with no output file.

    +faststart puts the index at the front so a browser can begin playback
    before the whole file has arrived.
    """

    def __init__(self, audio_path: str, output_path: str, fps: int = FPS) -> None:
        self._audio, self._output, self._fps = audio_path, output_path, fps
        self._proc: Any = None
        self._size = (0, 0)
        self._broken = False

    def write(self, frame) -> None:
        h, w = frame.shape[:2]
        if self._proc is None:
            self._size = (h, w)
            # libx264 with yuv420p needs even dimensions.
            pad = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            cmd = [
                "ffmpeg", "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
                "-r", str(self._fps), "-i", "-",
                "-i", self._audio,
                "-map", "0:v:0", "-map", "1:a:0",
                "-vf", f"{pad},format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart",
                self._output,
            ]  # fmt: skip
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=sys.stderr
            )
        if self._broken:
            return
        if (h, w) != self._size:
            frame = cv2.resize(frame, (self._size[1], self._size[0]))
        try:
            self._proc.stdin.write(np.ascontiguousarray(frame, dtype=np.uint8).tobytes())
        except BrokenPipeError:
            self._broken = True  # ffmpeg died early; finish() reports it

    def finish(self) -> None:
        if self._proc is None:
            raise RuntimeError("No frames to encode")
        try:
            self._proc.stdin.close()
        except BrokenPipeError:
            pass
        rc = self._proc.wait()
        if rc != 0 or not os.path.isfile(self._output):
            raise RuntimeError(f"ffmpeg failed to encode the video (exit {rc})")

    def abandon(self) -> None:
        """Stop without a result. Safe after finish(), and if nothing began."""
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait()


def _encode_video(frames, audio_path: str, output_path: str, fps: int = FPS) -> None:
    """Encode frames that are all in hand."""
    writer = _VideoWriter(audio_path, output_path, fps)
    try:
        for frame in frames:
            writer.write(frame)
        writer.finish()
    finally:
        writer.abandon()


class _Avatar:
    """
    An avatar ready to be spoken with: per frame of its footage (one, for a
    still image) the picture, the face box, the VAE latents of the face, and
    the mask its mouth is blended back in with.
    """

    def __init__(self, coords, frames, latents, masks=None, loops=False) -> None:
        self.coords, self.frames, self.latents = coords, frames, latents
        self.masks = masks if masks is not None else [None] * len(frames)
        # Footage that loops starts again from the top; a still image is the
        # same either way.
        self.loops = loops


def _blend_mask(frame, box, fp):
    """
    The mask get_image() blends a mouth in with, and the region it covers.

    It depends only on the avatar's own frame and face box, but get_image()
    works it out (a neural network, and 16 ms on a GPU) again for every frame
    it is given. Done once per avatar frame here. The arithmetic is
    get_image()'s, so the result is the same picture.
    """
    from PIL import Image

    (x, y, x1, y1) = box
    (x_s, y_s, x_e, y_e), _ = get_crop_box([x, y, x1, y1], 1.5)
    region = Image.fromarray(frame[:, :, ::-1]).crop((x_s, y_s, x_e, y_e))
    inside = (x - x_s, y - y_s, x1 - x_s, y1 - y_s)
    mask = Image.new("L", region.size, 0)
    mask.paste(face_seg(region, mode="jaw", fp=fp).crop(inside), inside)
    values = np.array(mask)
    values[: int(values.shape[0] * 0.5)] = 0  # upper half of the face stays
    blur = int(0.05 * region.size[0] // 2 * 2) + 1
    return cv2.GaussianBlur(values, (blur, blur), 0), (x_s, y_s, x_e, y_e)


def _blend(frame, mouth, box, mask, region):
    """get_image() with its mask already in hand. Draws on `frame`."""
    from PIL import Image

    h, w = frame.shape[:2]
    x, y, x1, y1 = box
    x_s, y_s, x_e, y_e = region
    # The region may hang over the edge of the picture; only what is inside
    # it is touched.
    left, top, right, bottom = max(0, x_s), max(0, y_s), min(w, x_e), min(h, y_e)
    target = Image.fromarray(np.ascontiguousarray(frame[top:bottom, left:right]))
    source = target.copy()
    source.paste(Image.fromarray(np.ascontiguousarray(mouth)), (x - left, y - top))
    part = mask[top - y_s : bottom - y_s, left - x_s : right - x_s]
    target.paste(source, (0, 0), Image.fromarray(np.ascontiguousarray(part)))
    frame[top:bottom, left:right] = np.asarray(target)
    return frame


def _prepare_avatar(image_path: str, coord_cache, vae):
    """
    Face box, source frame and VAE latents for an avatar image, cached.

    Keyed on path + mtime + size so replacing the image invalidates the entry.
    """
    try:
        st = os.stat(image_path)
        key = (image_path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (image_path, 0, 0)
    hit = _avatar_cache.get(key)
    if hit is not None:
        _avatar_cache.move_to_end(key)
        return hit

    input_img_list = [image_path]
    coord_list: List[Any]
    frame_list: List[Any]
    if coord_cache and os.path.exists(coord_cache):
        with open(coord_cache, "rb") as f:
            coord_list = list(pickle.load(f))
        frame_list = list(read_imgs(input_img_list))
    else:
        _coords, _frames = get_landmark_and_bbox(input_img_list, 0)
        coord_list, frame_list = list(_coords), list(_frames)
        if coord_cache:
            os.makedirs(os.path.dirname(coord_cache), exist_ok=True)
            with open(coord_cache, "wb") as f:
                pickle.dump(coord_list, f)

    if not frame_list or all(c == coord_placeholder for c in coord_list):
        raise RuntimeError("No face detected in avatar image")

    input_latent_list = []
    for bbox, frame in zip(coord_list, frame_list):
        if bbox == coord_placeholder:
            continue
        x1, y1, x2, y2 = bbox
        y2 = min(y2 + EXTRA_MARGIN, frame.shape[0])
        crop = cv2.resize(frame[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
        input_latent_list.append(vae.get_latents_for_unet(crop))  # type: ignore[arg-type]

    if not input_latent_list:
        raise RuntimeError("No valid face crops produced")

    prepared = _Avatar(coord_list, frame_list, input_latent_list)
    _avatar_cache[key] = prepared
    while len(_avatar_cache) > _AVATAR_CACHE_SIZE:
        _avatar_cache.popitem(last=False)
    return prepared


# Prepared footage kept in memory. Far bigger than stills: ten seconds at
# 512x768 is about 300 MB of frames.
_MOTION_CACHE_SIZE = 3
_motion_cache: "OrderedDict[tuple, _Avatar]" = OrderedDict()
# Faces are looked for in batches of this many frames, each written out for
# the detector (which reads files) and removed again.
_DETECT_CHUNK = 32
# Bump when what is stored changes.
_MOTION_CACHE_VERSION = 1


def _detect(frames):
    """MuseTalk's face box for each frame; it only takes files."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, frame in enumerate(frames):
            paths.append(os.path.join(tmp, f"{i:04d}.bmp"))
            cv2.imwrite(paths[-1], frame)
        return list(get_landmark_and_bbox(paths, 0)[0])


def _find_faces(frames, last):
    """
    Face boxes for consecutive frames, searched for around *last*, the box of
    the frame before them. The detector's cost is the area it searches, and a
    presenter's face is a small part of the picture. Frames where the face has
    left that area are searched whole.
    """
    missing = tuple(coord_placeholder)
    if last is None:
        return _detect(frames)
    height, width = frames[0].shape[:2]
    x1, y1, x2, y2 = (int(v) for v in last)
    around = max(x2 - x1, y2 - y1)
    left, top = max(0, x1 - around), max(0, y1 - around)
    right, bottom = min(width, x2 + around), min(height, y2 + around)
    found = [
        box if tuple(box) == missing else (box[0] + left, box[1] + top, box[2] + left, box[3] + top)
        for box in _detect([f[top:bottom, left:right] for f in frames])
    ]
    lost = [i for i, box in enumerate(found) if tuple(box) == missing]
    if lost:
        for i, box in zip(lost, _detect([frames[i] for i in lost])):
            found[i] = box
    return found


def _steady_boxes(boxes):
    """
    Face boxes for every frame of a loop: gaps filled from their neighbours
    and the detector's jitter averaged out, both across the loop's join. A box
    that twitches by a pixel or two makes the whole mouth shiver.
    """
    n = len(boxes)
    found = [i for i, b in enumerate(boxes) if tuple(b) != tuple(coord_placeholder)]
    if len(found) < 0.8 * n:
        raise RuntimeError(f"No face in {n - len(found)} of the motion video's {n} frames")
    values = np.array([boxes[i] for i in found], dtype=np.float64)
    at = np.arange(n)
    filled = np.stack([np.interp(at, found, values[:, k], period=n) for k in range(4)], axis=1)
    reach = min(3, (n - 1) // 2)
    steady = np.mean([np.roll(filled, s, axis=0) for s in range(-reach, reach + 1)], axis=0)
    return [tuple(int(round(v)) for v in box) for box in steady]


def _prepare_motion(job, vae, fp) -> _Avatar:
    """Everything a sentence needs of a motion video, from memory or disk if possible."""
    path, cache = job["motion"], job.get("motion_cache")
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size)
    hit = _motion_cache.get(key)
    if hit is not None:
        _motion_cache.move_to_end(key)
        return hit
    if face_seg is None:
        raise RuntimeError("this MuseTalk checkout is too old for moving avatars")

    frames: List[Any] = []
    capture = cv2.VideoCapture(path)
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(frame)
    capture.release()
    if not frames:
        raise RuntimeError("The motion video has no frames")

    stamp = [_MOTION_CACHE_VERSION, st.st_size, len(frames)]
    device = vae.vae.device
    boxes = latents = masks = None
    if cache and os.path.exists(cache):
        try:
            # Plain arrays only: nothing in the file is executed.
            with np.load(cache, allow_pickle=False) as kept:
                if kept["stamp"].tolist() == stamp:
                    boxes = [tuple(int(v) for v in b) for b in kept["boxes"]]
                    latents = list(torch.from_numpy(kept["latents"]).to(device).split(1))
                    masks = [
                        (kept[f"mask{i}"], tuple(int(v) for v in r))
                        for i, r in enumerate(kept["regions"])
                    ]
        except Exception as e:
            sys.stderr.write(f"WARN: ignoring unreadable motion cache: {e}\n")
            boxes = None
    if boxes is None:
        raw: List[Any] = []
        raw.extend(_find_faces(frames[:1], None))
        for start in range(1, len(frames), _DETECT_CHUNK):
            _check_cancelled(job)
            last = next((b for b in reversed(raw) if tuple(b) != tuple(coord_placeholder)), None)
            raw.extend(_find_faces(frames[start : start + _DETECT_CHUNK], last))
        boxes, latents, masks = [], [], []
        for (x1, y1, x2, y2), frame in zip(_steady_boxes(raw), frames):
            _check_cancelled(job)
            y2 = min(y2 + EXTRA_MARGIN, frame.shape[0])
            boxes.append((x1, y1, x2, y2))
            crop = cv2.resize(frame[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
            latents.append(vae.get_latents_for_unet(crop))
            masks.append(_blend_mask(frame, boxes[-1], fp))
        if cache:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            partial = f"{cache}.{os.getpid()}.npz"
            np.savez(
                partial,
                stamp=stamp,
                boxes=np.array(boxes),
                latents=torch.cat(latents).float().cpu().numpy(),
                regions=np.array([r for _, r in masks]),
                **{f"mask{i}": m for i, (m, _) in enumerate(masks)},
            )
            os.replace(partial, cache)

    prepared = _Avatar(boxes, frames, latents, masks, loops=True)
    _motion_cache[key] = prepared
    while len(_motion_cache) > _MOTION_CACHE_SIZE:
        _motion_cache.popitem(last=False)
    return prepared


def _decode(vae, latents):
    """
    vae.decode_latents(), with the conversion to 8-bit pixels done before the
    picture leaves the GPU instead of on the CPU, a frame's worth of floats
    at a time.
    """
    if not hasattr(vae, "scaling_factor"):
        return vae.decode_latents(latents)
    image = vae.vae.decode((latents / vae.scaling_factor).to(vae.vae.dtype)).sample
    image = ((image.float() / 2 + 0.5).clamp(0, 1) * 255).round().to(torch.uint8)
    return image.permute(0, 2, 3, 1).flip(-1).contiguous().cpu().numpy()  # RGB -> BGR


def _load_face_restorer(mode: str, model_path: str, device):
    """
    Load GFPGAN once, or return None.

    Never raises. Restoration is a quality nicety; a missing weight file or a
    dependency that moved must degrade to plain MuseTalk output rather than
    take down lip-sync, which is the actual feature. Failures are reported on
    stderr (which the parent captures to worker_stderr.log) and then dropped.
    """
    if mode != "gfpgan":
        return None
    if device.type != "cuda":
        # On CPU a MuseTalk turn already takes 30-90 s; adding a per-frame
        # restoration pass would make it unusable rather than nicer.
        sys.stderr.write("INFO: face restoration skipped — requires CUDA\n")
        sys.stderr.flush()
        return None
    if not os.path.isfile(model_path):
        sys.stderr.write(
            f"WARN: face restoration disabled — weights not found at {model_path}. "
            f"Run scripts/setup_face_restore.sh\n"
        )
        sys.stderr.flush()
        return None
    try:
        from gfpgan import GFPGANer

        restorer = GFPGANer(
            model_path=model_path,
            upscale=1,  # compositing is MuseTalk's job; only restore detail
            arch="clean",
            channel_multiplier=2,
            bg_upsampler=None,  # background is untouched original pixels already
        )
        sys.stderr.write("INFO: face restoration enabled (gfpgan)\n")
        sys.stderr.flush()
        return restorer
    except Exception as e:
        sys.stderr.write(f"WARN: face restoration disabled — {type(e).__name__}: {e}\n")
        sys.stderr.flush()
        return None


def _restore(restorer, frame):
    """
    Restore the face in a composited frame, or return it unchanged.

    Applied after MuseTalk has blended its generated mouth back in, so GFPGAN
    sees a complete face to detect. Running it on the raw generated region
    instead would be cheaper, but that region is a jaw/mouth crop and the face
    detector frequently finds nothing in it.

    only_center_face keeps it to the avatar rather than anyone in the
    background; paste_back composites the restored face into the frame.
    """
    if restorer is None:
        return frame
    try:
        _, _, restored = restorer.enhance(
            frame, has_aligned=False, only_center_face=True, paste_back=True
        )
        return restored if restored is not None else frame
    except Exception as e:
        # Per-frame failure must not abort the turn; one bad frame is invisible,
        # a failed turn is not.
        sys.stderr.write(f"WARN: face restoration failed on a frame: {e}\n")
        sys.stderr.flush()
        return frame


@torch.no_grad()
def _run_job(job, vae, unet, pe, audio_processor, whisper, fp, timesteps, device, restorer=None):
    # no_grad: this is pure inference. Without it autograd recorded the whole
    # UNet + VAE-decode graph for every batch — memory and time spent on
    # gradients nothing ever asked for.
    image_path = job["image"]
    audio_path = job["audio"]
    output_path = job["output"]

    _check_cancelled(job)
    if job.get("motion"):
        avatar = _prepare_motion(job, vae, fp)
    else:
        avatar = _prepare_avatar(image_path, job.get("coord_cache"), vae)

    # ── audio features ───────────────────────────────────────────────────────
    weight_dtype = unet.model.dtype
    whisper_input_features, librosa_length = audio_processor.get_audio_feature(audio_path)
    whisper_chunks = audio_processor.get_whisper_chunk(
        whisper_input_features,
        device,
        weight_dtype,
        whisper,
        librosa_length,
        fps=FPS,
        audio_padding_length_left=AUDIO_PAD_L,
        audio_padding_length_right=AUDIO_PAD_R,
    )

    n_source = len(avatar.latents)
    first = int(job.get("motion_start") or 0) % n_source if avatar.loops else 0
    if avatar.loops:
        order = [(first + i) % n_source for i in range(n_source)]
    else:
        # A still: its one frame, over and over.
        order = list(range(n_source)) + list(reversed(range(n_source)))

    # ── UNet inference, blended batch by batch ───────────────────────────────
    gen = datagen(
        whisper_chunks=whisper_chunks,
        vae_encode_latents=[avatar.latents[i] for i in order],
        batch_size=BATCH_SIZE,
        delay_frame=0,
        device=device,
    )
    frames_dir = job.get("frames_dir")
    if frames_dir:
        os.makedirs(frames_dir, exist_ok=True)

    writer = _VideoWriter(audio_path, output_path)
    seq = 0

    def composite(pictures, offset) -> None:
        nonlocal seq
        batch_frames = []
        for k, res_frame in enumerate(pictures):
            i = order[(offset + k) % len(order)]
            # .copy(), not deepcopy: an ndarray copy is all that is needed and
            # the cached source frame must not be drawn on.
            ori = avatar.frames[i].copy()
            x1, y1, x2, y2 = avatar.coords[i]
            if not avatar.loops:  # footage has the margin in its boxes already
                y2 = min(y2 + EXTRA_MARGIN, ori.shape[0])
            try:
                res_frame = cv2.resize(res_frame.astype(np.uint8), (x2 - x1, y2 - y1))
            except Exception:
                continue
            box = [x1, y1, x2, y2]
            if face_seg is None:
                combined = get_image(ori, res_frame, box, mode="jaw", fp=fp)
            else:
                if avatar.masks[i] is None:
                    avatar.masks[i] = _blend_mask(ori, box, fp)
                combined = _blend(ori, res_frame, box, *avatar.masks[i])
            batch_frames.append(_restore(restorer, combined))
        if frames_dir and batch_frames:
            _emit_frames(job.get("id"), frames_dir, seq, batch_frames)
            seq += 1
        for frame in batch_frames:
            writer.write(frame)

    # Each batch is composited as soon as it is generated, not after the
    # whole sentence has been: the frames are the same and in the same order,
    # but the first of them exist after one batch instead of after all of
    # them — which is what lets a caller start showing the sentence early.
    #
    # Compositing is CPU work and runs beside the next batch's GPU work. One
    # thread, and never more than one batch behind, so order is kept and a
    # slow encoder holds the GPU back rather than filling memory.
    generated = 0  # index into the avatar cycle; counts skipped frames too
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pending = None
            for whisper_batch, latent_batch in gen:
                _check_cancelled(job)
                audio_feat = pe(whisper_batch)
                latent_batch = latent_batch.to(dtype=weight_dtype)
                pred = unet.model(latent_batch, timesteps, encoder_hidden_states=audio_feat).sample
                pictures = _decode(vae, pred)
                if pending is not None:
                    pending.result()
                pending = pool.submit(composite, pictures, generated)
                generated += len(pictures)
            if pending is not None:
                pending.result()
        _check_cancelled(job)
        writer.finish()
    finally:
        writer.abandon()


def _emit_frames(job_id, frames_dir: str, seq: int, frames) -> None:
    """
    Hand one batch of finished frames to the parent, ahead of the video file.

    Written under a temporary name and renamed, so the file is whole by the
    time its line is on the protocol channel: the parent reads it the moment
    it sees the line, and a half-written file would be a torn picture.
    """
    h, w = frames[0].shape[:2]
    same_size = [f if f.shape[:2] == (h, w) else cv2.resize(f, (w, h)) for f in frames]
    block = np.ascontiguousarray(np.stack(same_size), dtype=np.uint8)
    path = os.path.join(frames_dir, f"{seq:06d}.bgr")
    with open(path + ".tmp", "wb") as f:
        f.write(block.tobytes())
    os.replace(path + ".tmp", path)
    _reply(
        {
            "id": job_id,
            "status": "frames",
            "seq": seq,
            "count": int(block.shape[0]),
            "height": int(h),
            "width": int(w),
            "path": path,
        }
    )


def main():
    # ── read init config ──────────────────────────────────────────────────────
    init = json.loads(sys.stdin.readline())

    device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")

    use_float16 = init.get("use_float16", False)

    vae, unet, pe = load_all_model(
        unet_model_path=init["unet_model_path"],
        vae_type=init["vae_type"],
        unet_config=init["unet_config"],
        device=device,
    )

    # float16 on GPU = ~2× faster via Tensor Cores (A10G / L4 / V100 all support it)
    if use_float16 and device.type == "cuda":
        pe = pe.half()
        vae.vae = vae.vae.half()
        unet.model = unet.model.half()
        sys.stderr.write("INFO: float16 enabled — ~2× faster on GPU\n")
        sys.stderr.flush()

    pe = pe.to(device)
    vae.vae = vae.vae.to(device)
    unet.model = unet.model.to(device)

    weight_dtype = unet.model.dtype
    audio_processor = AudioProcessor(feature_extractor_path=init["whisper_dir"])
    whisper = WhisperModel.from_pretrained(init["whisper_dir"])
    whisper = whisper.to(device=device, dtype=weight_dtype).eval()
    whisper.requires_grad_(False)

    fp = FaceParsing()
    timesteps = torch.tensor([0], device=device)

    # Loaded once, like every other model here — the worker is persistent
    # precisely so per-turn cost is inference only.
    restorer = _load_face_restorer(
        init.get("face_restore", "off"), init.get("face_restore_model", ""), device
    )

    _PROTO.write("READY\n")
    _PROTO.flush()

    # ── job loop ──────────────────────────────────────────────────────────────
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            job = json.loads(raw)
        except json.JSONDecodeError:
            continue
        # Echo the job id back. The parent may abandon a job it was waiting on
        # (the user interrupted the avatar); the result still arrives here
        # later, and without an id the parent would take it for the answer to
        # its NEXT job and stay one result behind for the life of the process.
        job_id = job.get("id")
        try:
            if job.get("op") == "prepare":
                with torch.no_grad():
                    _prepare_motion(job, vae, fp)
                _reply({"id": job_id, "status": "ok"})
                continue
            _run_job(job, vae, unet, pe, audio_processor, whisper, fp, timesteps, device, restorer)
            _reply({"id": job_id, "status": "ok", "output": job["output"]})
        except JobCancelled:
            _reply({"id": job_id, "status": "cancelled"})
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            _reply({"id": job_id, "status": "error", "msg": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
