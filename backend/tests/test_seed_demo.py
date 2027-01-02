"""
scripts/seed_demo.py against the real app: the avatars it creates must be
visible to whoever signs in with the credentials it prints.
"""

import importlib.util
import re
import tempfile
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

import main
from app.config import settings
from app.database import Base, get_db

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts/seed_demo.py"
_API = "http://testserver"


@pytest.fixture
async def seeder(monkeypatch, tmp_path):
    """Returns (seed(*args), browser) — `browser` is a second, separate client."""
    url = f"sqlite+aiosqlite:///{tempfile.mktemp(suffix='.db', dir=tmp_path)}"
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def override():
        async with sm() as session:
            yield session

    monkeypatch.setattr(main, "AsyncSessionLocal", sm)
    monkeypatch.setitem(main.app.dependency_overrides, get_db, override)
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 10_000)

    from app.services.storage import storage_service

    async def fake_upload(data, key, *args, **kwargs):
        return f"http://test/{key}"

    monkeypatch.setattr(storage_service, "upload_file", fake_upload)

    spec = importlib.util.spec_from_file_location("seed_demo", _SCRIPT)
    seed_demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed_demo)

    def no_network():
        raise OSError("no network in tests")

    monkeypatch.setattr(seed_demo, "fetch_face", no_network)
    monkeypatch.setattr(seed_demo.time, "sleep", lambda _: None)
    # Each run is a new process in real life, so it gets a cookie-less client.
    monkeypatch.setattr(seed_demo.requests, "Session", lambda: TestClient(main.app))

    def seed(*args):
        monkeypatch.setattr("sys.argv", ["seed_demo.py", "--api", _API, *args])
        return seed_demo.main()

    return seed, TestClient(main.app)


def _names_seen_by(browser, email, password) -> list[str]:
    r = browser.post(f"{_API}/api/v1/users/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return sorted(a["name"] for a in browser.get(f"{_API}/api/v1/avatars/", headers=headers).json())


async def test_the_printed_credentials_show_the_avatars(seeder, capsys):
    seed, browser = seeder
    assert seed() == 0
    out = capsys.readouterr().out
    email = re.search(r"Email:\s+(\S+)", out).group(1)
    password = re.search(r"Password:\s+(\S+)", out).group(1)
    assert len(_names_seen_by(browser, email, password)) == 3


async def test_every_default_run_makes_up_a_new_password(seeder, capsys):
    """--api can point at a public server, so there is no known default."""
    seed, _ = seeder
    passwords = set()
    for _ in range(2):
        seed()
        passwords.add(re.search(r"Password:\s+(\S+)", capsys.readouterr().out).group(1))
    assert len(passwords) == 2


async def test_running_again_with_the_same_account_adds_nothing(seeder, capsys):
    seed, browser = seeder
    account = ("--email", "Me@Example.com", "--password", "correct-horse")
    seed(*account)
    assert "correct-horse" not in capsys.readouterr().out
    seed(*account)
    assert capsys.readouterr().out.count("already exists") == 3
    assert len(_names_seen_by(browser, "me@example.com", "correct-horse")) == 3


async def test_a_wrong_password_is_reported_and_seeds_nothing(seeder):
    seed, browser = seeder
    seed("--email", "me@example.com", "--password", "correct-horse")
    with pytest.raises(SystemExit, match="not its password"):
        seed("--email", "me@example.com", "--password", "battery-staple")
    assert len(_names_seen_by(browser, "me@example.com", "correct-horse")) == 3


async def test_a_token_seeds_the_account_it_belongs_to(seeder):
    seed, browser = seeder
    r = browser.post(
        f"{_API}/api/v1/users/register",
        json={"email": "t@example.com", "username": "token-owner", "password": "correct-horse"},
    )
    assert r.status_code == 201, r.text
    login = browser.post(
        f"{_API}/api/v1/users/login",
        data={"username": "t@example.com", "password": "correct-horse"},
    )
    seed("--token", login.json()["access_token"])
    assert len(_names_seen_by(browser, "t@example.com", "correct-horse")) == 3


async def test_an_invalid_token_is_reported_and_seeds_nothing(seeder):
    seed, _ = seeder
    with pytest.raises(SystemExit, match=r"Could not authenticate \(401\)"):
        seed("--token", "not-a-valid-token")
