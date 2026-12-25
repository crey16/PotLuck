"""Idempotency key: hash(canonical subgame config + flop + solver version)."""

from __future__ import annotations

import re
from dataclasses import replace

from infra.jobqueue.spec import JobSpec, idempotency_key
from infra.jobqueue.tests.fakes import make_spec, subgame_config


def test_key_is_a_stable_sha256_hex_digest():
    a = idempotency_key(make_spec())
    b = idempotency_key(make_spec())
    assert a == b
    assert re.fullmatch(r"[0-9a-f]{64}", a)


def test_key_ignores_config_key_order():
    cfg = subgame_config()
    reordered = dict(reversed(list(cfg.items())))
    assert list(cfg) != list(reordered)
    a = JobSpec("l1-sb-bb-p50-s975", cfg, "AcQcTd", "solver@deadbeef")
    b = JobSpec("l1-sb-bb-p50-s975", reordered, "AcQcTd", "solver@deadbeef")
    assert idempotency_key(a) == idempotency_key(b)


def test_key_changes_with_flop():
    assert idempotency_key(make_spec(flop="AcQcTd")) != idempotency_key(make_spec(flop="AcQd5h"))


def test_key_changes_with_solver_version():
    # A rebuilt solver can produce different EVs; its outputs must not be
    # mistaken for the old binary's (and vice versa).
    assert idempotency_key(make_spec(solver_version="solver@aaaa")) != idempotency_key(
        make_spec(solver_version="solver@bbbb")
    )


def test_key_changes_with_any_solve_input():
    base = make_spec()
    narrower = dict(base.config, ip="22+,A2s+")
    assert idempotency_key(base) != idempotency_key(make_spec(pot=150, stack=925))
    assert idempotency_key(base) != idempotency_key(replace(base, config=narrower))
