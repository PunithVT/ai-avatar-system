"""
Deployment files and scripts: the compose files, nginx.conf, start.sh,
scripts/generate_secrets.sh and scripts/deploy-aws.sh.

The scripts run for real, in a temporary directory, with docker, git, curl and
the rest replaced by stubs — nothing here needs Docker or a network. Whether
Compose accepts the files is checked by CI's "Deployment Config" job.
"""

import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text())


# ── compose files ────────────────────────────────────────────────────────
def _env_files(name: str) -> dict[str, str]:
    return {
        service: spec["env_file"]
        for service, spec in _load(name)["services"].items()
        if "env_file" in spec
    }


def test_each_environment_names_only_its_own_env_file():
    """Compose appends env_file across files and every entry must exist, so
    `.env` in the base file stopped production from starting without one."""
    assert _env_files("docker-compose.yml") == {}
    assert _env_files("docker-compose.override.yml") == {
        "backend": ".env",
        "celery-worker": ".env",
        "flower": ".env",
    }
    assert _env_files("docker-compose.prod.yml") == {
        "backend": ".env.prod",
        "celery-worker": ".env.prod",
    }


def _gpu_services(name: str) -> set[str]:
    return {
        service
        for service, spec in _load(name)["services"].items()
        if spec.get("deploy", {}).get("resources", {}).get("reservations", {}).get("devices")
    }


def test_only_the_gpu_and_production_files_reserve_a_gpu():
    """Docker will not create a container that reserves a GPU the machine does
    not have, so a reservation here breaks the CPU quick start."""
    assert _gpu_services("docker-compose.yml") == set()
    assert _gpu_services("docker-compose.override.yml") == set()
    assert _gpu_services("docker-compose.gpu.yml") == {"backend", "celery-worker"}
    assert _gpu_services("docker-compose.prod.yml") == {"backend", "celery-worker"}


# ── nginx ────────────────────────────────────────────────────────────────
def test_nginx_replaces_the_clients_x_forwarded_for():
    """The app takes the first address in the header. Appending to what the
    client sent let it choose its own rate-limit identity per request."""
    conf = re.sub(r"#.*", "", (ROOT / "nginx/nginx.conf").read_text())
    values = re.findall(r"proxy_set_header\s+X-Forwarded-For\s+(\S+);", conf)
    assert set(values) == {"$remote_addr"}

    # A location with any proxy_set_header of its own inherits none from the
    # server block, so each one that reaches the app has to set this itself.
    for path, body in re.findall(r"location\s+(\S+)\s*\{([^}]*)\}", conf):
        if "proxy_pass http://backend" in body and "proxy_set_header" in body:
            assert "X-Forwarded-For" in body, path


# ── running the scripts ──────────────────────────────────────────────────
class Sandbox:
    """A directory of stub commands put in front of PATH, and a log of calls."""

    def __init__(self, tmp_path: Path):
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.log = tmp_path / "calls.log"
        self.log.touch()
        self.stub("sleep")

    def stub(self, name: str, body: str = "exit 0") -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.log}"\n{body}\n')
        path.chmod(0o755)

    def run(self, *cmd, cwd: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(c) for c in cmd],
            cwd=cwd,
            # A clean environment: a SECRET_KEY exported by the test run must
            # not leak into what is being tested.
            env={"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(cwd)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path)


def _env(path: Path) -> dict[str, str]:
    lines = (line for line in path.read_text().splitlines() if "=" in line and line[0] != "#")
    return dict(line.split("=", 1) for line in lines)


# ── generate_secrets.sh ──────────────────────────────────────────────────
def _generate(sandbox, tmp_path, content: str) -> tuple[Path, subprocess.CompletedProcess]:
    env = tmp_path / ".env"
    env.write_text(content)
    result = sandbox.run("bash", ROOT / "scripts/generate_secrets.sh", env, cwd=tmp_path)
    return env, result


@pytest.mark.parametrize("example", [".env.example", ".env.prod.example"])
def test_generate_secrets_makes_an_example_file_bootable(sandbox, tmp_path, example):
    from app.config import Settings

    before = (ROOT / example).read_text()
    env, result = _generate(sandbox, tmp_path, before)
    assert result.returncode == 0, result.stderr

    keys = _env(env)
    assert re.fullmatch(r"[0-9a-f]{64}", keys["SECRET_KEY"])
    assert re.fullmatch(r"[0-9a-f]{64}", keys["JWT_SECRET_KEY"])
    assert keys["SECRET_KEY"] != keys["JWT_SECRET_KEY"]
    assert keys["SECRET_KEY"] not in result.stdout
    Settings(_env_file=env)

    # Nothing else moved.
    changed = [(a, b) for a, b in zip(before.splitlines(), env.read_text().splitlines()) if a != b]
    assert [b.split("=")[0] for _, b in changed] == ["SECRET_KEY", "JWT_SECRET_KEY"]

    # A second run finds nothing to do.
    after = env.read_text()
    sandbox.run("bash", ROOT / "scripts/generate_secrets.sh", env, cwd=tmp_path)
    assert env.read_text() == after


def test_generate_secrets_never_touches_a_real_key(sandbox, tmp_path):
    """Replacing a live key signs every user out."""
    real = f"SECRET_KEY='{'0123456789abcdef' * 4}'\nJWT_SECRET_KEY=short-but-mine # note\n"
    env, result = _generate(sandbox, tmp_path, real)
    assert result.returncode == 0, result.stderr
    assert env.read_text() == real


def test_generate_secrets_says_when_a_key_it_keeps_is_too_short(sandbox, tmp_path):
    real = 'SECRET_KEY="short but mine" # a comment that makes the line long enough\n'
    env, result = _generate(sandbox, tmp_path, real + f"JWT_SECRET_KEY={'0123456789abcdef' * 4}\n")
    assert result.returncode == 0, result.stderr
    assert env.read_text().startswith(real)
    assert "WARNING: SECRET_KEY " in result.stderr
    assert "JWT_SECRET_KEY" not in result.stderr
    assert "short but mine" not in result.stderr


@pytest.mark.parametrize(
    "line",
    [
        "JWT_SECRET_KEY=",
        'JWT_SECRET_KEY="generate-with-openssl-rand-hex-32" # fill me in',
        "JWT_SECRET_KEY=   # fill me in",
        'JWT_SECRET_KEY="Generate-With-openssl-rand-hex-32"',
        "JWT_SECRET_KEY=your-super-secret-key-change-this\r",
        'JWT_SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")',
        "OTHER=1",  # no such key in the file at all
    ],
)
def test_generate_secrets_replaces_what_the_app_would_refuse(sandbox, tmp_path, line):
    real = "SECRET_KEY=" + "0123456789abcdef" * 4
    env, result = _generate(sandbox, tmp_path, f"{real}\n{line}\nLAST=1")
    assert result.returncode == 0, result.stderr
    lines = env.read_text().splitlines()
    assert real in lines
    assert "LAST=1" in lines
    assert sum(bool(re.fullmatch(r"JWT_SECRET_KEY=[0-9a-f]{64}", x)) for x in lines) == 1
    assert sum("JWT_SECRET_KEY" in x for x in lines) == 1


def test_generate_secrets_keeps_file_permissions(sandbox, tmp_path):
    env = tmp_path / ".env"
    env.write_text("SECRET_KEY=\nJWT_SECRET_KEY=\n")
    env.chmod(0o640)
    sandbox.run("bash", ROOT / "scripts/generate_secrets.sh", env, cwd=tmp_path)
    assert stat.S_IMODE(env.stat().st_mode) == 0o640
    assert not list(tmp_path.glob(".env.*"))


# ── start.sh ─────────────────────────────────────────────────────────────
@pytest.fixture
def project(tmp_path):
    """What start.sh needs of a checkout, freshly cloned (no .env)."""
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "backend").mkdir()
    (root / "frontend").mkdir()
    for name in ("start.sh", ".env.example", "scripts/generate_secrets.sh"):
        shutil.copy(ROOT / name, root / name)
    # start.sh offers to wait for the user when it creates .env, which needs a
    # terminal; these tests start from the step after that.
    shutil.copy(ROOT / ".env.example", root / ".env")
    return root


_DOCKER = """
case "$*" in
  *"alembic current"*) echo "0004 (head)" ;;
  *"logs"*) echo "LOG OF $*" ;;
esac
exit 0
"""


def _no_browser(sandbox):
    sandbox.stub("xdg-open")
    sandbox.stub("open")


def test_start_replaces_the_placeholder_keys_before_starting(sandbox, project):
    _no_browser(sandbox)
    sandbox.stub("curl")
    sandbox.stub("docker", _DOCKER)

    result = sandbox.run("bash", project / "start.sh", cwd=project)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "All services started!" in result.stdout

    keys = _env(project / ".env")
    assert re.fullmatch(r"[0-9a-f]{64}", keys["SECRET_KEY"])
    assert re.fullmatch(r"[0-9a-f]{64}", keys["JWT_SECRET_KEY"])
    ups = [c for c in sandbox.calls() if c.startswith("docker compose up")]
    assert ups == ["docker compose up -d --build backend", "docker compose up -d --build"]


def test_start_fails_with_the_log_when_the_backend_never_answers(sandbox, project):
    _no_browser(sandbox)
    sandbox.stub("curl", "exit 7")
    sandbox.stub("docker", _DOCKER)

    result = sandbox.run("bash", project / "start.sh", cwd=project)
    assert result.returncode == 1
    assert "did not become healthy" in result.stderr
    assert "LOG OF compose logs --tail=40 backend" in result.stdout + result.stderr
    assert "All services started!" not in result.stdout


def test_start_fails_when_compose_cannot_start_the_rest(sandbox, project):
    _no_browser(sandbox)
    sandbox.stub("curl")
    sandbox.stub("docker", '[ "$*" = "compose up -d --build" ] && exit 1\n' + _DOCKER)

    result = sandbox.run("bash", project / "start.sh", cwd=project)
    assert result.returncode == 1
    assert "All services started!" not in result.stdout


def _dev_stubs(sandbox, project, *, migrate: int, curl: int):
    _no_browser(sandbox)
    # A venv whose activate script does nothing, so the stubs stay in front.
    activate = project / "backend/venv/bin/activate"
    activate.parent.mkdir(parents=True)
    activate.write_text("deactivate() { :; }\n")
    (project / "frontend/node_modules").mkdir()
    sandbox.stub("curl", f"exit {curl}")
    sandbox.stub("alembic", f'[ "$1" = upgrade ] && exit {migrate}\nexit 0')
    for name in ("node", "pg_isready", "redis-cli", "pip"):
        sandbox.stub(name)
    # Long-running servers. exec, so that the pid start.sh holds is the one
    # that lives; the real sleep, since ours is stubbed.
    sleep = shutil.which("sleep")
    for name in ("uvicorn", "celery", "npm"):
        sandbox.stub(name, f'echo $$ >> "{sandbox.bin}/pids"\nexec {sleep} 50')


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed process nobody has waited for yet still answers signal 0.
    status = Path(f"/proc/{pid}/stat")
    try:
        return status.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:  # it went away between the two looks
        return False


def test_start_dev_stops_at_a_failed_migration(sandbox, project):
    _dev_stubs(sandbox, project, migrate=1, curl=0)
    result = sandbox.run("bash", project / "start.sh", "--dev", cwd=project)
    assert result.returncode == 1
    assert "migration failed" in result.stderr.lower()
    assert "Dev server running!" not in result.stdout
    assert not any(c.startswith("uvicorn") for c in sandbox.calls())


def test_start_dev_fails_and_cleans_up_when_the_backend_never_answers(sandbox, project):
    _dev_stubs(sandbox, project, migrate=0, curl=7)
    # With `sleep` stubbed, the script could give up before the servers have
    # even recorded their pids: hold the first health check until they have.
    pids_file = sandbox.bin / "pids"
    sandbox.stub(
        "curl",
        f"for _ in $(seq 200); do\n"
        f'  [ "$(wc -l < "{pids_file}" 2>/dev/null)" = 3 ] && break\n'
        f"  {shutil.which('sleep')} 0.05\n"
        f"done\n"
        f"exit 7",
    )
    result = sandbox.run("bash", project / "start.sh", "--dev", cwd=project)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "did not become healthy" in result.stderr
    assert "Dev server running!" not in result.stdout
    pids = [int(p) for p in pids_file.read_text().split()]
    assert len(pids) == 3
    # Signals are delivered asynchronously.
    deadline = time.monotonic() + 10
    while any(_alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [p for p in pids if _alive(p)]


# ── deploy-aws.sh ────────────────────────────────────────────────────────
@pytest.fixture
def deploy(sandbox, tmp_path):
    """The real script pointed at a temporary directory and a local git
    repository in place of GitHub. Returns (run, app_dir, origin)."""
    for name in ("docker", "curl"):
        sandbox.stub(name)
    sandbox.stub("dpkg", 'echo "ii  nvidia-docker2"')

    def git(*args, cwd):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    origin = tmp_path / "origin"
    (origin / "scripts").mkdir(parents=True)
    for name in (".env.prod.example", ".gitignore", "scripts/generate_secrets.sh"):
        shutil.copy(ROOT / name, origin / name)
    (origin / "scripts/setup_musetalk.sh").write_text("echo weights\n")
    git("init", "-q", "-b", "main", cwd=origin)
    git("add", "-A", cwd=origin)
    git("commit", "-qm", "one", cwd=origin)

    app_dir = tmp_path / "app"
    text = (ROOT / "scripts/deploy-aws.sh").read_text()
    text, n = re.subn(r'(?m)^REPO_URL=".*"$', f'REPO_URL="{origin}"', text)
    text, m = re.subn(r'(?m)^APP_DIR=".*"$', f'APP_DIR="{app_dir}"', text)
    assert (n, m) == (1, 1), "the script would touch the real locations"
    script = tmp_path / "deploy-aws.sh"
    script.write_text(text)

    def run(*args):
        return sandbox.run("bash", script, *args, cwd=tmp_path)

    def commit(name, content):
        (origin / name).write_text(content)
        git("add", "-A", cwd=origin)
        git("commit", "-qm", "more", cwd=origin)

    run.commit = commit
    return run, app_dir


def test_first_deploy_generates_the_keys_and_stops_for_the_rest(deploy, sandbox):
    run, app_dir = deploy
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ACTION REQUIRED" in result.stdout
    env = app_dir / ".env.prod"
    keys = _env(env)
    assert re.fullmatch(r"[0-9a-f]{64}", keys["SECRET_KEY"])
    assert re.fullmatch(r"[0-9a-f]{64}", keys["JWT_SECRET_KEY"])
    assert keys["SECRET_KEY"] != keys["JWT_SECRET_KEY"]
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert not any("compose" in c for c in sandbox.calls())


@pytest.mark.parametrize("args", [(), ("--update",)])
def test_running_deploy_again_updates_and_deletes_nothing(deploy, sandbox, args):
    """Without --update this used to begin with `rm -rf` of the whole install."""
    run, app_dir = deploy
    run()
    configured = (app_dir / ".env.prod").read_text() + "ANTHROPIC_API_KEY=mine\n"
    (app_dir / ".env.prod").write_text(configured)
    weights = app_dir / "backend/models/MuseTalk/models/musetalkV15/unet.pth"
    photo = app_dir / "backend/uploads/u.png"
    for f in (weights, photo):
        f.parent.mkdir(parents=True)
        f.write_text("precious")
    run.commit("new.txt", "v2")

    result = run(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (app_dir / "new.txt").read_text() == "v2"
    assert (app_dir / ".env.prod").read_text() == configured
    assert photo.read_text() == weights.read_text() == "precious"
    files = "--env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml"
    compose = [c for c in sandbox.calls() if c.startswith("docker compose")]
    assert compose == [
        f"docker compose {files} build --no-cache",
        f"docker compose {files} up -d",
        f"docker compose {files} restart nginx",
    ]


def test_deploy_replaces_a_published_key_on_an_existing_server(deploy):
    """The app now refuses it, so leaving it would take the site down."""
    run, app_dir = deploy
    run()
    env = app_dir / ".env.prod"
    placeholder = "generate-with-openssl-rand-hex-32"
    env.write_text(f"SECRET_KEY={placeholder}\nJWT_SECRET_KEY={placeholder}\nKEEP=1\n")
    assert run().returncode == 0
    assert placeholder not in env.read_text()
    assert _env(env)["KEEP"] == "1"


def test_deploy_stops_when_the_update_would_not_fast_forward(deploy, sandbox):
    run, app_dir = deploy
    run()
    (app_dir / ".gitignore").write_text("edited on the server\n")
    run.commit(".gitignore", "edited upstream\n")
    result = run()
    assert result.returncode == 1
    assert "could not update" in result.stdout
    assert (app_dir / ".gitignore").read_text() == "edited on the server\n"
    assert not any("compose" in c for c in sandbox.calls())
    assert "git stash &&" in result.stdout and "git pull --rebase" in result.stdout


def test_deploy_will_not_touch_a_directory_that_is_not_a_checkout(deploy):
    run, app_dir = deploy
    app_dir.mkdir()
    (app_dir / "notes.txt").write_text("mine")
    result = run()
    assert result.returncode == 1
    assert "not a git checkout" in result.stdout
    assert [p.name for p in app_dir.iterdir()] == ["notes.txt"]


def test_deploy_clones_into_an_empty_directory(deploy):
    run, app_dir = deploy
    app_dir.mkdir()
    assert run().returncode == 0
    assert (app_dir / ".env.prod").exists()
