import asyncio
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import torch

from app.config import settings

TMPDIR = Path(tempfile.gettempdir())

logger = logging.getLogger(__name__)

# Engines that lip-sync through a persistent worker process, with the name
# each goes by in logs. They share one protocol: see musetalk_worker.py.
WORKER_ENGINES = {"musetalk": "MuseTalk", "flashhead": "FlashHead"}


def _kill(proc: asyncio.subprocess.Process) -> None:
    """
    Kill the worker, if there is still one to kill. Process.kill() raises
    ProcessLookupError for a process that has already exited — which is
    exactly the case in the handler for "the worker exited mid-job", where
    that error then replaced the one explaining what had happened.
    """
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def _read_frames_file(announcement: dict):
    """
    One batch of frames the worker announced: (n, H, W, 3) uint8, BGR. The
    file is removed once read — it is a hand-over, not a store.
    """
    import numpy as np

    path = announcement["path"]
    n, h, w = int(announcement["count"]), int(announcement["height"]), int(announcement["width"])
    try:
        block = np.fromfile(path, dtype=np.uint8)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if block.size != n * h * w * 3:
        raise ValueError(f"frames file {path} has {block.size} bytes, expected {n * h * w * 3}")
    return block.reshape(n, h, w, 3)


class AvatarAnimator:
    """
    Avatar Animation Service.
    Supported engines (set AVATAR_ENGINE in .env):
      - musetalk   : MuseTalk V1.5 — persistent worker (models loaded once)
      - flashhead  : SoulX-FlashHead Lite — persistent worker in its own Python
                     environment; animates the whole head, NVIDIA GPU only
      - liveavatar : Alibaba LiveAvatar — higher fidelity, 48 GB+ VRAM, and a
                     full 14B model load per turn (see _animate_liveavatar)
      - simple     : ffmpeg static image + audio, no lip-sync

    Any engine failure falls back to simple rather than failing the turn.
    """

    def __init__(self):
        self.engine = settings.AVATAR_ENGINE
        self.resolution = settings.AVATAR_RESOLUTION
        self.fps = settings.AVATAR_FPS
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.use_float16 = self.device == "cuda"  # float16 on GPU = ~2× faster via Tensor Cores
        self._initialised = False
        self._musetalk_dir: Optional[Path] = None
        self._flashhead_dir: Optional[Path] = None
        self._liveavatar_dir: Optional[Path] = None

        # Persistent worker handles
        self._worker_proc: Optional[asyncio.subprocess.Process] = None
        self._worker_lock = asyncio.Lock()
        self._worker_env: dict = {}
        self._worker_stderr_path: Optional[Path] = None
        # The in-flight worker start, shared by every caller waiting on it.
        self._worker_start: Optional[asyncio.Task] = None
        # Talking clips the worker has ready: path -> pid of that worker.
        self._motion_ready: dict[str, int] = {}
        # Clips that worker could not use: path -> (pid, why).
        self._motion_refused: dict[str, tuple[int, str]] = {}
        # Set when a start fails; suppresses further attempts for a while.
        self._worker_failed_at: Optional[float] = None
        self._worker_failure: Optional[str] = None
        # Frames per second the lip-sync worker has actually been producing,
        # as a moving average over jobs; None until one has been measured.
        self.lipsync_fps: Optional[float] = None

        if self.device == "cuda":
            gpu_name = torch.cuda.get_device_name(0)
            vram_gb = torch.cuda.get_device_properties(0).total_memory / 1024**3
            logger.info(
                f"AvatarAnimator: engine={self.engine}, device=cuda, "
                f"face_restore={settings.FACE_RESTORE}, "
                f"({gpu_name}, {vram_gb:.1f} GB VRAM), float16={self.use_float16}"
            )
        else:
            logger.info(
                f"AvatarAnimator: engine={self.engine}, device=cpu "
                f"(no GPU — consider AWS g5/g6 instance for real-time performance)"
            )

    # ── initialisation ────────────────────────────────────────────────────────

    async def initialize(self):
        if self._initialised:
            return

        if self.engine == "musetalk":
            self._musetalk_dir = self._find_dir(settings.MUSETALK_PATH, "scripts/inference.py")
            if self._musetalk_dir is None:
                logger.warning(
                    "MuseTalk not found at '%s'. "
                    "Run scripts/setup_musetalk.sh to install it. "
                    "Falling back to simple animation.",
                    settings.MUSETALK_PATH,
                )
                self.engine = "simple"
            else:
                logger.info(f"MuseTalk found at: {self._musetalk_dir}")
                # Build env once
                existing = os.environ.get("PYTHONPATH", "")
                self._worker_env = os.environ.copy()
                self._worker_env["PYTHONPATH"] = str(self._musetalk_dir) + (
                    ":" + existing if existing else ""
                )

        elif self.engine == "flashhead":
            self._flashhead_dir = self._find_dir(settings.FLASHHEAD_PATH, "flash_head/inference.py")
            problem = None
            if self._flashhead_dir is None:
                problem = f"FlashHead not found at '{settings.FLASHHEAD_PATH}'"
            elif not self._flashhead_python(self._flashhead_dir).exists():
                problem = (
                    "FlashHead's Python environment is missing "
                    f"({self._flashhead_python(self._flashhead_dir)})"
                )
            if problem:
                logger.warning(
                    f"{problem}. Run scripts/setup_flashhead.sh to install it. "
                    "Falling back to simple animation."
                )
                self.engine = "simple"
            elif self.device != "cuda":
                logger.warning(
                    "FlashHead requires an NVIDIA GPU. Falling back to simple animation."
                )
                self.engine = "simple"
            else:
                logger.info(f"FlashHead found at: {self._flashhead_dir}")
                self._worker_env = os.environ.copy()
                # Only the checkout: anything the backend has on its path was
                # installed for a different torch.
                self._worker_env["PYTHONPATH"] = str(self._flashhead_dir)

        elif self.engine == "liveavatar":
            self._liveavatar_dir = self._find_dir(
                settings.LIVEAVATAR_PATH, "minimal_inference/s2v_streaming_interact.py"
            )
            if self._liveavatar_dir is None:
                logger.warning(
                    "LiveAvatar not found at '%s'. "
                    "Run scripts/setup_liveavatar.sh to install it. "
                    "Falling back to simple animation.",
                    settings.LIVEAVATAR_PATH,
                )
                self.engine = "simple"
            else:
                logger.info(f"LiveAvatar found at: {self._liveavatar_dir}")
                if self.device != "cuda":
                    logger.warning(
                        "LiveAvatar requires CUDA (48 GB+ VRAM with FP8). "
                        "Falling back to simple animation."
                    )
                    self.engine = "simple"

        elif self.engine not in ("simple",):
            logger.warning(f"Unknown engine '{self.engine}', using simple animation.")
            self.engine = "simple"

        self._initialised = True

    def _resolve_worker_script(self, musetalk_dir: Path) -> Path:
        """
        Locate the persistent-worker script.

        `musetalk_worker.py` is OUR custom driver, not part of the upstream
        MuseTalk repo that setup_musetalk.sh clones. The tracked copy at
        backend/musetalk_worker.py is authoritative: it is the one that
        changes with this codebase, and it speaks the protocol this class
        expects (job ids, a private result channel).

        setup_musetalk.sh also copies it into models/MuseTalk/scripts/, and
        that copy used to win. It is a snapshot from whenever setup last ran,
        under a gitignored directory, so it silently went stale — face
        restoration and every later worker fix never reached a checkout that
        had been set up earlier. It is now only the fallback for a deployment
        that ships the clone without the backend tree.

        The process runs with cwd=musetalk_dir and PYTHONPATH set to the
        clone, so `from musetalk.utils …` resolves wherever the file lives.
        """
        # backend/app/services/animator.py → backend/musetalk_worker.py
        tracked = Path(__file__).resolve().parent.parent.parent / "musetalk_worker.py"
        if tracked.exists():
            return tracked
        in_clone = musetalk_dir / "scripts" / "musetalk_worker.py"
        if in_clone.exists():
            logger.warning(f"Tracked MuseTalk worker missing; using the copy at {in_clone}")
            return in_clone
        raise FileNotFoundError(
            f"musetalk_worker.py not found in {tracked} or {in_clone}. "
            "Re-run scripts/setup_musetalk.sh."
        )

    @staticmethod
    def _flashhead_python(flashhead_dir: Path) -> Path:
        """
        The interpreter FlashHead runs under. Not resolved: a virtualenv's
        python is a symlink, and following it leaves the virtualenv.
        """
        if settings.FLASHHEAD_PYTHON:
            return Path(settings.FLASHHEAD_PYTHON)
        return flashhead_dir / "venv" / "bin" / "python"

    def _find_dir(self, config_path: str, marker_file: str) -> Optional[Path]:
        candidates = [
            Path(config_path),
            Path(__file__).resolve().parent.parent.parent / config_path,
        ]
        for p in candidates:
            if (p / marker_file).exists():
                return p.resolve()
        return None

    # ── persistent worker management ─────────────────────────────────────────

    # After a failed start, wait this long before trying again. Loading takes
    # minutes and holds the worker lock; without a cool-off, a worker that
    # cannot start (missing weights, CUDA out of memory) was respawned for
    # every single sentence, each one stalling its turn for a full load before
    # falling back to the static image anyway.
    _WORKER_RETRY_COOLDOWN_SECS = 120

    def worker_state(self) -> str:
        """One-line engine status for /health — is lip-sync actually running?"""
        if self.engine not in WORKER_ENGINES:
            return self.engine
        if self._worker_proc is not None and self._worker_proc.returncode is None:
            return f"{self.engine} (worker ready)"
        if self._worker_start is not None and not self._worker_start.done():
            return f"{self.engine} (worker loading models)"
        if self._worker_failure:
            return f"{self.engine} (worker failed — static-image fallback): {self._worker_failure}"
        return f"{self.engine} (worker not started)"

    @property
    def _worker_name(self) -> str:
        return WORKER_ENGINES.get(self.engine, self.engine)

    async def _ensure_worker(self) -> asyncio.subprocess.Process:
        """
        Return the running worker, starting it if needed.

        The start runs as its own task and callers wait on it through
        `shield`. A caller being cancelled (the user interrupted the avatar,
        or closed the tab, during the minutes-long model load) therefore no
        longer abandons a half-started process: previously that left a worker
        holding several GB of VRAM that nothing referenced, and the next call
        spawned another alongside it.
        """
        if self._worker_proc is not None and self._worker_proc.returncode is None:
            return self._worker_proc

        if self._worker_start is None or self._worker_start.done():
            if (
                self._worker_failed_at is not None
                and time.monotonic() - self._worker_failed_at < self._WORKER_RETRY_COOLDOWN_SECS
            ):
                raise RuntimeError(
                    f"{self._worker_name} worker unavailable (retrying later): {self._worker_failure}"
                )
            self._worker_start = asyncio.create_task(
                self._start_worker(), name=f"{self.engine}-start"
            )
            # Every waiter may have been cancelled by the time this fails;
            # retrieve the exception so asyncio does not log it as unhandled.
            self._worker_start.add_done_callback(lambda t: t.cancelled() or t.exception())

        return await asyncio.shield(self._worker_start)

    async def _start_worker(self) -> asyncio.subprocess.Process:
        try:
            proc = await self._spawn_worker()
        except BaseException as e:
            self._worker_failed_at = time.monotonic()
            self._worker_failure = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
            raise
        self._worker_failed_at = None
        self._worker_failure = None
        self._worker_proc = proc
        return proc

    def _worker_launch(self) -> tuple[list[str], Path, dict, int]:
        """
        How to start this engine's worker: its command line, its working
        directory, the config line it is sent, and how many seconds its
        models may take to load.
        """
        if self.engine == "flashhead":
            flashhead_dir: Path = self._flashhead_dir  # type: ignore[assignment]
            script = Path(__file__).resolve().parent.parent.parent / "flashhead_worker.py"
            init = {
                "ckpt_dir": str(flashhead_dir / "models" / "SoulX-FlashHead-1_3B"),
                "wav2vec_dir": str(flashhead_dir / "models" / "wav2vec2-base-960h"),
                "model_type": "lite",
            }
            # Loading includes torch.compile, which takes minutes by itself.
            argv = [str(self._flashhead_python(flashhead_dir)), str(script)]
            return argv, flashhead_dir, init, 900

        musetalk_dir: Path = self._musetalk_dir  # type: ignore[assignment]
        weights = musetalk_dir / "models"
        restore_model = Path(settings.FACE_RESTORE_MODEL)
        init = {
            "unet_model_path": str(weights / "musetalkV15" / "unet.pth"),
            "unet_config": str(weights / "musetalkV15" / "musetalk.json"),
            "whisper_dir": str(weights / "whisper"),
            "vae_type": str(weights / "sd-vae"),
            # So the worker can optimise for GPU.
            "use_float16": self.use_float16,
            # Optional GFPGAN pass over each composited frame. The worker
            # loads it once and degrades to plain output if the weights or
            # the package are missing, so an unset or half-finished install
            # costs nothing.
            "face_restore": settings.FACE_RESTORE,
            "face_restore_model": str(
                restore_model if restore_model.is_absolute() else musetalk_dir / restore_model
            ),
        }
        # GPU loads much faster (~60s) than CPU (~5-10 min first time). Bumped
        # from 120s: cold-cache disk I/O for ~8.8GB of weights (UNet, VAE,
        # Whisper, BiSeNet) right after a fresh worker spawn was measured
        # timing out at 120s on this machine even on GPU.
        load_timeout = 300 if self.device == "cuda" else 600
        argv = [sys.executable, str(self._resolve_worker_script(musetalk_dir))]
        return argv, musetalk_dir, init, load_timeout

    async def _spawn_worker(self) -> asyncio.subprocess.Process:
        name = self._worker_name
        argv, workdir, init, model_load_timeout = self._worker_launch()

        logger.info(f"Starting persistent {name} worker (loading models once)…")
        # stderr -> a file, NOT a pipe. The worker's model loading (tqdm progress,
        # HF "Loading weights" bars, library warnings) writes a lot of stderr
        # output; with stderr=PIPE and nobody ever draining it, the OS pipe
        # buffer (~64KB on Windows) fills up and the worker process BLOCKS on
        # its next stderr write — indefinitely, since nothing reads it. That
        # looked like "loading is just slow" but was actually a silent deadlock
        # that always ended in a timeout. File writes never block on a reader.
        self._worker_stderr_path = workdir / "worker_stderr.log"
        stderr_file = open(self._worker_stderr_path, "ab")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr_file,
                cwd=str(workdir),
                env=self._worker_env,
            )
        finally:
            stderr_file.close()  # child has its own fd now; safe to close our handle

        try:
            init_msg = json.dumps(init) + "\n"
            proc.stdin.write(init_msg.encode())
            await proc.stdin.drain()

            logger.info(
                f"Waiting for worker to finish loading models (timeout={model_load_timeout}s)…"
            )
            try:
                await asyncio.wait_for(self._await_ready(proc), timeout=model_load_timeout)
            except asyncio.TimeoutError:
                raise RuntimeError(f"{name} worker timed out while loading models") from None
        except BaseException:
            # Includes cancellation at shutdown: never leave the child behind.
            if proc.returncode is None:
                proc.kill()
            raise

        logger.info(f"{name} worker ready — models loaded")
        return proc

    async def _await_ready(self, proc: asyncio.subprocess.Process) -> None:
        """
        Read the worker's output until its READY line.

        Tolerates other lines first. The worker now keeps library output off
        this channel entirely, but an older copy of the script does not, and
        treating the first line as the verdict is what made every start fail.
        """
        while True:
            line = await proc.stdout.readline()
            if not line:
                stderr_out = ""
                if self._worker_stderr_path is not None:
                    try:
                        stderr_out = self._worker_stderr_path.read_text(errors="replace")[-4000:]
                    except OSError:
                        pass
                raise RuntimeError(
                    f"{self._worker_name} worker exited while loading models. stderr (tail):\n{stderr_out}"
                )
            if line.decode(errors="replace").strip() == "READY":
                return

    async def _read_result(
        self,
        proc: asyncio.subprocess.Process,
        job_id: str,
        on_frames: Optional[Callable[[Any], Awaitable[None]]] = None,
        progress: Optional[dict] = None,
    ) -> dict:
        """
        Read lines until the result for `job_id`.

        Anything else is skipped: a result carrying a different id belongs to
        a job whose caller was cancelled while waiting (see _worker_infer),
        and a line that is not JSON is stray output.

        A "frames" line for this job is a batch of finished frames arriving
        ahead of the result (see musetalk_worker.py). With `on_frames` each
        batch is read and handed over, in order; reading then carries on to
        the result. `progress` is filled in with what was delivered.
        """
        deliver = on_frames is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                raise EOFError("worker closed its output")
            try:
                result = json.loads(line.decode(errors="replace").strip())
            except ValueError:
                continue
            if not isinstance(result, dict) or "status" not in result:
                continue
            if result.get("id") != job_id:
                if result.get("status") != "frames":
                    logger.info("Discarding result of an abandoned lip-sync job")
                continue
            if result["status"] != "frames":
                return result
            if progress is not None:
                progress["frames"] = progress.get("frames", 0) + int(result.get("count") or 0)
                progress["last_frames_at"] = time.monotonic()
            if not deliver:
                continue
            try:
                batch = await asyncio.to_thread(_read_frames_file, result)
                await on_frames(batch)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # Whoever is taking the frames cannot take any more (their
                # stream was flushed, or went away). That is their business,
                # not the job's: stop handing frames over, but keep reading —
                # leaving here would abandon the result line in the pipe for
                # the next job to trip over.
                logger.info(f"Frame delivery stopped for a lip-sync job: {e!r}")
                deliver = False
                if progress is not None:
                    progress["delivery_failed"] = e

    async def _worker_infer(
        self,
        image_path: str,
        audio_path: str,
        output_path: str,
        coord_cache: Optional[str],
        on_frames: Optional[Callable[[Any], Awaitable[None]]] = None,
        extra: Optional[dict] = None,
    ) -> str:
        """
        Send one job to the persistent worker and await its result. `extra`
        is merged into the job (see "Moving avatars" in musetalk_worker.py).

        Cancellation-safe. If the caller is cancelled while waiting — the
        user spoke over the avatar — the lock is released but the worker is
        still computing, and its result arrives later. Results are matched to
        jobs by id, so the next job discards that late line instead of taking
        it for its own answer. (Before, one interruption left every later job
        reading the previous job's result: it "succeeded" with no output file,
        for every user, until the server was restarted.) The worker is also
        told to drop the abandoned job, so the next one does not wait for it.
        """
        async with self._worker_lock:
            proc = await self._ensure_worker()

            job_id = uuid.uuid4().hex
            # Creating this file tells the worker to drop the job — see
            # _check_cancelled in musetalk_worker.py.
            cancel_file = Path(f"{Path(output_path).resolve()}.cancel")
            spec = {
                "id": job_id,
                "image": str(Path(image_path).resolve()),
                "audio": str(Path(audio_path).resolve()),
                "output": str(Path(output_path).resolve()),
                "coord_cache": coord_cache,
                "cancel_file": str(cancel_file),
                **(extra or {}),
            }
            # Only when somebody wants the frames as they are made. Without
            # this key the worker writes and says nothing extra.
            frames_dir: Optional[Path] = None
            if on_frames is not None:
                frames_dir = Path(f"{Path(output_path).resolve()}.frames")
                spec["frames_dir"] = str(frames_dir)
            job = json.dumps(spec) + "\n"
            progress: dict = {}
            sent_at = time.monotonic()

            # If the worker died (OOM/segfault) its stdin is closed; writing
            # raises BrokenPipeError. Reset the handle so the NEXT job respawns
            # a fresh worker instead of repeatedly failing against a dead pipe.
            try:
                proc.stdin.write(job.encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as e:
                _kill(proc)
                self._worker_proc = None
                raise RuntimeError(f"{self._worker_name} worker pipe is dead: {e}") from e

            # GPU: expect ~5-15s per sentence; CPU: up to 5 min
            infer_timeout = 60 if self.device == "cuda" else 300
            try:
                result = await asyncio.wait_for(
                    self._read_result(proc, job_id, on_frames, progress), timeout=infer_timeout
                )
            except asyncio.CancelledError:
                # Our caller is gone. Tell the worker to stop, so the next
                # job is not queued behind work nobody will watch. The file
                # is left for the worker to see; it lives in the session's
                # temp directory and goes when that does.
                try:
                    cancel_file.touch()
                except OSError:
                    pass
                raise
            except asyncio.TimeoutError:
                _kill(proc)
                self._worker_proc = None
                raise RuntimeError(
                    f"{self._worker_name} inference timed out after {infer_timeout}s"
                ) from None
            except EOFError:
                # Worker exited mid-job. Reset so the next call respawns
                # instead of erroring on a half-dead process.
                _kill(proc)
                self._worker_proc = None
                raise RuntimeError(
                    f"{self._worker_name} worker exited before returning a result"
                ) from None
            finally:
                if frames_dir is not None:
                    # Whatever the outcome. Batches the worker announced but
                    # nobody read (delivery stopped, cancelled, timed out)
                    # are still in here.
                    await asyncio.shield(asyncio.to_thread(shutil.rmtree, str(frames_dir), True))

            if result["status"] != "ok":
                raise RuntimeError(result.get("msg", "Unknown worker error"))
            if not Path(output_path).is_file():
                raise RuntimeError(
                    f"{self._worker_name} worker reported success but wrote no video"
                )

            await self._note_throughput(audio_path, sent_at, progress)
            return output_path

    # How much one job moves the average. Sentences vary a great deal in
    # length, and a short one is dominated by fixed costs, so no single job
    # is allowed to decide.
    _FPS_EMA_WEIGHT = 0.5

    async def _note_throughput(self, audio_path: str, sent_at: float, progress: dict) -> None:
        """
        Fold one finished job into `lipsync_fps`.

        With frames delivered as they were made, the rate is those frames
        over the time to the last batch — the encode that follows is not part
        of how fast frames appear. Otherwise the worker never says how many
        frames it made, so the count is taken from the audio's length and the
        time runs to the result, encode included: a slight underestimate,
        which is the safe direction for anything deciding whether the engine
        can keep up with playback.
        """
        try:
            frames = progress.get("frames", 0)
            if frames:
                elapsed = progress["last_frames_at"] - sent_at
            else:
                import soundfile as sf

                duration = (await asyncio.to_thread(sf.info, audio_path)).duration
                frames = duration * self.fps
                elapsed = time.monotonic() - sent_at
            if frames <= 0 or elapsed <= 0:
                return
            rate = frames / elapsed
            w = self._FPS_EMA_WEIGHT
            self.lipsync_fps = (
                rate if self.lipsync_fps is None else (1 - w) * self.lipsync_fps + w * rate
            )
        except Exception as e:
            logger.debug(f"Could not measure lip-sync throughput: {e}")

    async def warm(self) -> None:
        """
        Start the worker ahead of the first turn. Never raises.

        Model loading takes a minute or more; without this the first person
        to speak after a deploy waits for it. Only on a GPU — on CPU the
        engine is unusably slow either way and a 10-minute load at startup
        helps nobody.
        """
        try:
            if not self._initialised:
                await self.initialize()
            if self.engine not in WORKER_ENGINES or self.device != "cuda":
                return
            async with self._worker_lock:
                await self._ensure_worker()
        except Exception as e:
            logger.warning(f"{self._worker_name} warm-up failed: {e}")

    async def shutdown(self) -> None:
        """Stop the worker process. Called at application shutdown."""
        start = self._worker_start
        if start is not None and not start.done():
            start.cancel()
            try:
                await start
            except BaseException:
                pass
        proc = self._worker_proc
        self._worker_proc = None
        if proc is not None and proc.returncode is None:
            proc.kill()
            try:
                await proc.wait()
            except Exception:
                pass

    # ── public API ────────────────────────────────────────────────────────────

    async def animate(
        self,
        avatar_image_path: str,
        audio_path: str,
        output_path: str,
        cache_key: Optional[str] = None,
        on_frames: Optional[Callable[[Any], Awaitable[None]]] = None,
        report: Optional[dict] = None,
        motion_path: Optional[str] = None,
        motion_start: int = 0,
    ) -> str:
        """
        Animate avatar with audio. Returns path to the generated video.
        Falls back to simple (static image + audio) on any engine failure —
        `report["engine"]`, if a dict is passed, says which one made the file
        that came back.

        `on_frames`, if given, is awaited with each batch of finished frames
        — an (n, H, W, 3) uint8 BGR array — as the lip-sync engine makes
        them, before the video file exists. It is never called when the
        still image is what gets produced, so a caller counts on the returned
        file and treats the frames as a head start.

        `motion_path` is a moving avatar's talking clip: the sentence is
        rendered over it, from frame `motion_start`, instead of over the
        still. MuseTalk only; the other engines use the image.
        """
        if not self._initialised:
            await self.initialize()

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        logger.info(f"Animating [{self.engine}] image={avatar_image_path} audio={audio_path}")

        if report is not None:
            report["engine"] = self.engine
        try:
            if self.engine == "musetalk":
                return await self._animate_musetalk(
                    avatar_image_path,
                    audio_path,
                    output_path,
                    on_frames,
                    motion_path,
                    motion_start,
                )
            elif self.engine == "flashhead":
                return await self._worker_infer(
                    avatar_image_path, audio_path, output_path, None, on_frames
                )
            elif self.engine == "liveavatar":
                return await self._animate_liveavatar(avatar_image_path, audio_path, output_path)
            else:
                return await self._animate_simple(avatar_image_path, audio_path, output_path)
        except Exception as e:
            logger.error(f"Animation failed ({self.engine}): {e!r}. Falling back to simple.")
            if report is not None:
                report["engine"] = "simple"
            return await self._animate_simple(avatar_image_path, audio_path, output_path)

    async def still_image_only(self) -> bool:
        """
        True when animate() is certain to produce the still image with the
        audio under it — so a caller that can show the still some other way
        (the WebRTC stream's idle picture) may skip the clip altogether.

        Answered from what is already known, without starting a worker or
        asking one: the simple engine (configured, or settled on because the
        lip-sync engine is not installed), or its worker inside the cool-off
        after a failed start, when _ensure_worker refuses without trying.
        False whenever lip-sync might still happen, including a worker that
        has not been started yet or is loading — and a running worker whose
        job then fails still falls back to the still, through animate().
        """
        if not self._initialised:
            await self.initialize()
        if self.engine == "simple":
            return True
        if self.engine not in WORKER_ENGINES:
            return False
        if self._worker_proc is not None and self._worker_proc.returncode is None:
            return False
        if self._worker_start is not None and not self._worker_start.done():
            return False
        return (
            self._worker_failed_at is not None
            and time.monotonic() - self._worker_failed_at < self._WORKER_RETRY_COOLDOWN_SECS
        )

    async def animate_still(self, avatar_image_path: str, audio_path: str, output_path: str) -> str:
        """
        The still-image clip, whatever the configured engine. For audio that
        was already played (or promised) as a still: rendering it later must
        not go and wait for a lip-sync worker.
        """
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        return await self._animate_simple(avatar_image_path, audio_path, output_path)

    # ── MuseTalk ──────────────────────────────────────────────────────────────

    async def _animate_musetalk(
        self,
        avatar_path: str,
        audio_path: str,
        output_path: str,
        on_frames: Optional[Callable[[Any], Awaitable[None]]] = None,
        motion_path: Optional[str] = None,
        motion_start: int = 0,
    ) -> str:
        """Run MuseTalk via persistent worker (models stay loaded between calls)."""
        musetalk_dir: Path = self._musetalk_dir  # type: ignore[assignment]

        # Per-avatar face-coordinate cache (saves face-detection on repeat calls)
        avatar_id = hashlib.md5(str(Path(avatar_path).resolve()).encode()).hexdigest()
        coord_cache = str(musetalk_dir / "results" / "coords" / f"{avatar_id}.pkl")
        os.makedirs(os.path.dirname(coord_cache), exist_ok=True)

        extra = None
        if motion_path:
            # Waited for here, under its own generous limit: if this clip has
            # not been prepared yet the job would spend its whole time
            # allowance on that and be killed.
            # Shielded: interrupting the avatar must not release the worker
            # while it is still busy with this, or the next job — anyone's —
            # times out behind it and takes the worker down.
            await asyncio.shield(self.prepare_motion(motion_path))
            extra = {**self._motion_job(motion_path), "motion_start": motion_start}

        await self._worker_infer(
            avatar_path, audio_path, output_path, coord_cache, on_frames, extra
        )

        logger.info(f"MuseTalk animation done: {output_path}")
        return output_path

    def _motion_job(self, motion_path: str) -> dict:
        path = Path(motion_path).resolve()
        name = hashlib.md5(str(path).encode()).hexdigest()
        cache = self._musetalk_dir / "results" / "motion" / f"{name}.npz"  # type: ignore[operator]
        return {"motion": str(path), "motion_cache": str(cache)}

    # Finding the face in every frame of a clip: seconds on a GPU, but a
    # first run on a busy one can take a minute or more.
    _MOTION_PREPARE_SECS = 300

    async def prepare_motion(self, motion_path: str) -> None:
        """
        Have the worker get a talking clip ready ahead of the first sentence.
        Does nothing when it is ready, or for an engine that does not use it.
        Raises if the clip cannot be used (no face in it, say).
        """
        if not self._initialised:
            await self.initialize()
        if self.engine != "musetalk":
            return
        async with self._worker_lock:
            proc = await self._ensure_worker()
            # Per worker process: a new one has nothing in memory.
            ready = self._motion_ready
            if ready.get(motion_path) == proc.pid:
                return
            pid, why = self._motion_refused.get(motion_path, (None, ""))
            if pid == proc.pid:
                # Searching it again for every sentence would only hold up
                # everybody else's.
                raise RuntimeError(why)
            job_id = uuid.uuid4().hex
            job = {"id": job_id, "op": "prepare", **self._motion_job(motion_path)}
            try:
                proc.stdin.write((json.dumps(job) + "\n").encode())
                await proc.stdin.drain()
                result = await asyncio.wait_for(
                    self._read_result(proc, job_id), timeout=self._MOTION_PREPARE_SECS
                )
            except asyncio.CancelledError:
                raise  # the work carries on; its late result is discarded by id
            except (asyncio.TimeoutError, EOFError, OSError) as e:
                _kill(proc)
                self._worker_proc = None
                raise RuntimeError(f"Preparing the moving avatar failed: {e!r}") from e
            if result["status"] != "ok":
                why = result.get("msg", "Unknown worker error")
                self._motion_refused[motion_path] = (proc.pid, why)
                raise RuntimeError(why)
            ready[motion_path] = proc.pid

    # ── LiveAvatar ────────────────────────────────────────────────────────────

    def _liveavatar_argv(
        self, live_dir: Path, avatar_path: str, audio_path: str, output_path: str
    ) -> list[str]:
        """
        Build the inference command.

        Split out from the runner so the argument contract can be asserted in
        tests without a GPU — this integration cannot be executed on ordinary
        hardware, so the flags being right is the only thing that can be
        checked cheaply.

        Mirrors infinite_inference_single_gpu.sh: torchrun with one process,
        --single_gpu, the DMD LoRA, and 4-step euler sampling with guidance
        off. --save_file is what makes this fit animate()'s contract; without
        it the script invents a timestamped name under ./output/ that the
        caller would then have to go hunting for.
        """
        argv = [
            "torchrun",
            "--nproc_per_node=1",
            "--standalone",
            "minimal_inference/s2v_streaming_interact.py",
            "--task",
            "s2v-14B",
            "--ckpt_dir",
            str(live_dir / settings.LIVEAVATAR_CKPT_DIR),
            "--single_gpu",
            "--image",
            str(Path(avatar_path).resolve()),
            "--audio",
            str(Path(audio_path).resolve()),
            "--save_file",
            str(Path(output_path).resolve()),
            "--size",
            settings.LIVEAVATAR_SIZE,
            "--infer_frames",
            str(settings.LIVEAVATAR_INFER_FRAMES),
            "--sample_steps",
            str(settings.LIVEAVATAR_SAMPLE_STEPS),
            "--sample_solver",
            "euler",
            "--sample_guide_scale",
            "0",
            "--load_lora",
            "--lora_path_dmd",
            settings.LIVEAVATAR_LORA,
            "--offload_model",
            "True",
        ]
        if settings.LIVEAVATAR_FP8:
            # Halves the weights; the difference between fitting on a 48 GB
            # card and needing 80 GB.
            argv.append("--fp8")
        return argv

    async def _animate_liveavatar(
        self,
        avatar_path: str,
        audio_path: str,
        output_path: str,
    ) -> str:
        """
        Run one LiveAvatar generation.

        NOT a persistent worker, unlike MuseTalk, because upstream has no such
        mode: s2v_streaming_interact.py runs once and exits, so every call pays
        a full 14B model load. That is minutes per turn, which is why this
        engine belongs on the offline Celery render path rather than the live
        WebSocket one — and why musetalk remains the default.

        Building a persistent worker for it would mean patching upstream, which
        is the maintenance debt that got SadTalker removed from this project.
        """
        live_dir: Path = self._liveavatar_dir  # type: ignore[assignment]
        argv = self._liveavatar_argv(live_dir, avatar_path, audio_path, output_path)

        logger.info(
            "LiveAvatar: starting generation (expect minutes — the 14B model "
            "loads on every invocation)"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(live_dir) + (
            ":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )

        # stderr to a file, not a pipe: the same deadlock that hit the MuseTalk
        # worker applies here. Model loading writes progress bars continuously,
        # and an undrained pipe buffer blocks the child indefinitely.
        stderr_path = live_dir / "liveavatar_stderr.log"
        with open(stderr_path, "ab") as stderr_file:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=stderr_file,
                cwd=str(live_dir),
                env=env,
            )
            try:
                await asyncio.wait_for(proc.wait(), timeout=settings.LIVEAVATAR_TIMEOUT_SECS)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError(
                    f"LiveAvatar timed out after {settings.LIVEAVATAR_TIMEOUT_SECS}s"
                )

        if proc.returncode != 0:
            tail = stderr_path.read_text(errors="replace")[-4000:]
            raise RuntimeError(f"LiveAvatar exited {proc.returncode}. stderr (tail):\n{tail}")

        # Exit code 0 is not proof of output: the script picks its own filename
        # when --save_file is not honoured as expected, and a missing file here
        # should surface as a clear error rather than a later confusing one.
        if not Path(output_path).is_file():
            raise RuntimeError(f"LiveAvatar reported success but produced no file at {output_path}")

        logger.info(f"LiveAvatar generation done: {output_path}")
        return output_path

    # ── Simple ffmpeg fallback ────────────────────────────────────────────────

    async def _animate_simple(
        self,
        avatar_path: str,
        audio_path: str,
        output_path: str,
    ) -> str:
        """Combine static image + audio with FFmpeg. No lip-sync."""
        logger.info("Using simple animation (static image + audio, no lip-sync)")

        cmd = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            str(avatar_path),
            "-i",
            str(audio_path),
            "-c:v",
            "libx264",
            "-tune",
            "stillimage",
            # Encoding speed is the whole cost of this engine; the picture is
            # one still frame, so the slower presets buy nothing.
            "-preset",
            "veryfast",
            # Index at the front, so the browser can start before the last byte.
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-pix_fmt",
            "yuv420p",
            "-shortest",
            "-vf",
            (
                f"fps={self.fps},"
                f"scale={self.resolution}:{self.resolution}:"
                f"force_original_aspect_ratio=decrease,"
                f"pad={self.resolution}:{self.resolution}:(ow-iw)/2:(oh-ih)/2"
            ),
            output_path,
        ]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()

        if proc.returncode != 0:
            err = stderr.decode(errors="replace")
            logger.error(f"FFmpeg error:\n{err}")
            raise RuntimeError("Simple animation (ffmpeg) failed")

        logger.info(f"Simple animation done: {output_path}")
        return output_path

    # ── helpers ───────────────────────────────────────────────────────────────

    def generate_cache_key(self, text: str, avatar_id: str) -> str:
        return hashlib.md5(f"{avatar_id}:{text}".encode()).hexdigest()


# Global instance
avatar_animator = AvatarAnimator()
