import pytest

import cache
from localonly import LocalOnlyError

DSN = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
USER = "11111111-2222-3333-4444-555555555555"
IDS = ["aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002"]


class FakeCursor:
    def __init__(self, log, rowcount):
        self.log = log
        self.rowcount = rowcount

    def execute(self, sql, params=None):
        self.log.append((sql, params))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, log, rowcount=7):
        self.log = log
        self.rowcount = rowcount
        self.committed = False

    def cursor(self):
        return FakeCursor(self.log, self.rowcount)

    def commit(self):
        self.committed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_delete_is_parameterised_and_scoped():
    log, made = [], []

    def connect(dsn, **kwargs):
        made.append(dsn)
        conn = FakeConn(log)
        made.append(conn)
        return conn

    count = cache.delete_eval_rows(DSN, USER, "coach-prompt:v1", IDS, connect=connect)
    assert count == 7
    assert made[0] == DSN and made[1].committed
    (sql, params), = log
    normal = " ".join(sql.split()).lower()
    assert normal == ("delete from coach_explanations where user_id = %s and prompt_version = %s"
                      " and decision_id = any(%s::uuid[])")
    assert params == (USER, "coach-prompt:v1", IDS)
    assert USER not in sql and "coach-prompt" not in sql


def test_non_loopback_dsn_is_refused_before_connecting():
    def connect(*args, **kwargs):
        raise AssertionError("connected")

    with pytest.raises(LocalOnlyError):
        cache.delete_eval_rows("postgresql://u:p@db.example.com/x", USER, "v", IDS, connect=connect)


@pytest.mark.parametrize("user,version,ids", [
    ("", "v1", IDS), (USER, "", IDS), ("not-a-uuid", "v1", IDS), (USER, "v1", []), (USER, "v1", ["x"]),
])
def test_refuses_empty_or_malformed_scope(user, version, ids):
    with pytest.raises(ValueError):
        cache.delete_eval_rows(DSN, user, version, ids, connect=lambda *a, **k: FakeConn([]))
