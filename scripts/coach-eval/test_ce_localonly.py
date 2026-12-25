import builtins
from pathlib import Path

import pytest

import localonly
from localonly import LocalOnlyError


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:54321",
        "http://localhost:8011/api",
        "http://[::1]:8090",
        "postgresql://postgres:postgres@127.0.0.1:54322/postgres",
        "postgresql://postgres:pw@localhost:54322,127.0.0.1:54323/postgres",
    ],
)
def test_accepts_loopback(url):
    localonly.require_loopback("X", url)
    assert localonly.is_loopback_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://abcdefghijklmnopqrst.supabase.co",
        "postgresql://postgres:pw@db.example.com:5432/postgres",
        "postgresql://postgres:pw@127.0.0.1:54322,evil.example.com:5432/postgres",
        "postgresql://postgres:pw@127.0.0.1:54322/postgres?host=evil.example.com",
        "postgresql://postgres:pw@127.0.0.1:54322/postgres?sslmode=disable&hostaddr=10.0.0.1",
        "http://127.0.0.1\\@evil.example.com/",
        "http://a@b@127.0.0.1/",
        "http://127.0.0.1.evil.example.com/",
        "127.0.0.1:54322",
        "",
        "http://:8011",
    ],
)
def test_refuses_anything_else(url):
    assert not localonly.is_loopback_url(url)
    with pytest.raises(LocalOnlyError) as info:
        localonly.require_loopback("DATABASE_URL", url)
    # The label is shown, the value never is.
    assert "DATABASE_URL" in str(info.value)
    if url:
        assert url not in str(info.value)


def test_host_param_that_is_loopback_is_fine():
    localonly.require_loopback("X", "postgresql://u:p@127.0.0.1:5432/db?host=localhost")


def _booby_trap(monkeypatch):
    real_open = builtins.open

    def guarded(file, *args, **kwargs):
        if Path(str(file)).name == ".env.local":
            raise AssertionError(".env.local must never be opened")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded)


def test_load_localdev_never_opens_env_local(tmp_path, monkeypatch):
    (tmp_path / ".env.local").write_text("DATABASE_URL=postgresql://u:p@db.example.com/x\n")
    (tmp_path / ".env.localdev").write_text(
        "# comment\n"
        "SUPABASE_URL=http://127.0.0.1:54321\n"
        "NEXT_PUBLIC_SUPABASE_ANON_KEY='anon'\n"
        'DATABASE_URL="postgresql://postgres:postgres@127.0.0.1:54322/postgres"\n'
        "export API_PORT=8011\n"
    )
    _booby_trap(monkeypatch)
    env = localonly.load_localdev(tmp_path)
    assert env["DATABASE_URL"] == "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
    assert env["NEXT_PUBLIC_SUPABASE_ANON_KEY"] == "anon"
    assert env["API_PORT"] == "8011"


def test_read_env_file_refuses_env_local(tmp_path):
    target = tmp_path / ".env.local"
    target.write_text("A=1\n")
    with pytest.raises(LocalOnlyError):
        localonly.read_env_file(target)


def test_load_localdev_refuses_a_remote_url(tmp_path):
    (tmp_path / ".env.localdev").write_text(
        "SUPABASE_URL=https://abcdefghijklmnopqrst.supabase.co\n"
        "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres\n"
    )
    with pytest.raises(LocalOnlyError) as info:
        localonly.load_localdev(tmp_path)
    assert "supabase.co" not in str(info.value)


def test_load_localdev_needs_the_file(tmp_path):
    with pytest.raises(LocalOnlyError):
        localonly.load_localdev(tmp_path)


def test_load_users_reads_player2(tmp_path):
    users = tmp_path / "users.env"
    users.write_text(
        "LOCALDB_PLAYER1_EMAIL=a@example.test\nLOCALDB_PLAYER1_PASSWORD=p1\n"
        "LOCALDB_PLAYER2_EMAIL=b@example.test\nLOCALDB_PLAYER2_PASSWORD=p2\n"
    )
    creds = localonly.load_player(users, 2)
    assert creds.email == "b@example.test"
    assert creds.password == "p2"
    assert "p2" not in repr(creds)
    assert "b@example.test" not in repr(creds)
