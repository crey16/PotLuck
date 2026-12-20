"""Result store: atomic, idempotent, content-hashed, and the only completion count."""

from __future__ import annotations

import hashlib
import json

import pytest

from infra.jobqueue.results import InvalidOutput, validate_root_ev_output
from infra.jobqueue.tests.fakes import make_spec, root_ev_bytes


def final_path(store, spec):
    # The layout is a contract: solver/accuracy.ts and solver/preflop/evtable.ts
    # read <root>/<spot>/<flop>.ev.json.
    return store.root / spec.subgame / f"{spec.flop}.ev.json"


def ev_files(store, spec):
    return sorted(p.name for p in (store.root / spec.subgame).glob("*.ev.json"))


# --- validation ---------------------------------------------------------------


def test_validator_accepts_a_well_formed_output():
    spec = make_spec()
    validate_root_ev_output(root_ev_bytes(spec), spec)  # does not raise


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d.update(flop="2c2d2h"), id="wrong-flop"),
        pytest.param(lambda d: d.update(pot=150), id="wrong-pot"),
        pytest.param(lambda d: d.update(stack=925), id="wrong-stack"),
        pytest.param(lambda d: d.update(players=d["players"][:1]), id="one-player"),
        pytest.param(lambda d: d["players"][0]["ev"].pop(), id="ragged-arrays"),
        pytest.param(lambda d: d["players"][1].update(hands=[], ev=[], weight=[]), id="empty-range"),
        pytest.param(lambda d: d["players"][0]["ev"].__setitem__(0, float("nan")), id="nan-ev"),
        pytest.param(lambda d: d.pop("players"), id="missing-players"),
    ],
)
def test_validator_rejects_inconsistent_outputs(mutate):
    spec = make_spec()
    doc = json.loads(root_ev_bytes(spec))
    mutate(doc)
    with pytest.raises(InvalidOutput):
        validate_root_ev_output(json.dumps(doc).encode(), spec)


def test_validator_rejects_truncated_json():
    spec = make_spec()
    data = root_ev_bytes(spec)
    with pytest.raises(InvalidOutput):
        validate_root_ev_output(data[: len(data) // 2], spec)


# --- put ----------------------------------------------------------------------


def test_put_stores_the_exact_bytes_with_their_content_hash(store):
    spec = make_spec()
    data = root_ev_bytes(spec)
    rec = store.put(spec, data)

    assert rec.sha256 == hashlib.sha256(data).hexdigest()
    assert rec.size == len(data)
    assert store.path_for(spec) == final_path(store, spec)
    assert final_path(store, spec).read_bytes() == data
    assert store.get(spec) == rec


def test_duplicate_result_write_leaves_one_output_with_the_same_hash(store):
    spec = make_spec()
    data = root_ev_bytes(spec)
    first = store.put(spec, data)
    second = store.put(spec, data)

    assert second == first
    assert ev_files(store, spec) == ["AcQcTd.ev.json"]
    assert store.count_valid([spec]) == 1


def test_put_rejects_invalid_output_and_writes_nothing(store):
    spec = make_spec()
    data = root_ev_bytes(spec)
    with pytest.raises(InvalidOutput):
        store.put(spec, data[:100])
    assert not final_path(store, spec).exists()
    assert store.count_valid([spec]) == 0


# --- completion is a count of VALID outputs -----------------------------------


def test_file_corrupted_after_put_is_not_counted(store):
    spec = make_spec()
    store.put(spec, root_ev_bytes(spec))
    path = final_path(store, spec)
    path.write_bytes(path.read_bytes()[:-20])  # bit rot / partial copy / bad rsync

    assert store.get(spec) is None
    assert store.has_valid(spec) is False
    assert store.count_valid([spec]) == 0


def test_partial_file_left_by_a_killed_solver_is_not_counted(store):
    # Exactly what today's root-ev leaves behind if killed mid write_all:
    # a truncated .ev.json at the final path, no provenance. run-subgames.sh
    # would skip it as done forever because it only tests -f.
    spec = make_spec()
    path = final_path(store, spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = root_ev_bytes(spec)
    path.write_bytes(data[: len(data) // 3])

    assert store.has_valid(spec) is False
    assert store.count_valid([spec]) == 0


def test_stray_temp_files_are_never_counted(store):
    spec = make_spec()
    d = store.root / spec.subgame
    d.mkdir(parents=True, exist_ok=True)
    (d / "AcQcTd.ev.json.tmp.4242").write_bytes(root_ev_bytes(spec))
    assert store.count_valid([spec]) == 0


def test_count_valid_counts_only_valid_outputs(store):
    ok1, ok2, corrupt, missing = (make_spec(flop=f) for f in ["AcQcTd", "AcQd5h", "Ac9c8d", "Ac7d4h"])
    store.put(ok1, root_ev_bytes(ok1))
    store.put(ok2, root_ev_bytes(ok2))
    store.put(corrupt, root_ev_bytes(corrupt))
    final_path(store, corrupt).write_bytes(b'{"flop":"Ac9c8d","pot":50')

    assert store.count_valid([ok1, ok2, corrupt, missing]) == 2


def test_output_from_another_solver_version_does_not_count(store):
    old = make_spec(solver_version="solver@aaaa")
    new = make_spec(solver_version="solver@bbbb")
    store.put(old, root_ev_bytes(old))

    assert store.has_valid(old) is True
    assert store.has_valid(new) is False
    assert store.count_valid([new]) == 0
