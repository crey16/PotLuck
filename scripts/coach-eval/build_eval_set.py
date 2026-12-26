"""Build the coach eval set (#61, Plan D2/D3) from the #44 load-test fixture.

    python scripts/coach-eval/build_eval_set.py            # write eval-set.json
    python scripts/coach-eval/build_eval_set.py --check    # exit 1 if it would change

The output, ``eval-set.json``, is committed and self-contained: each case
carries the full step list up to and through the target decision, so a later
change to the fixture (PR #71) cannot move it. Every case is checked here
against the pack with ``api.play_solver.grade_decision`` and
``next_node_or_end``, and the tests re-check the committed file.

Quotas (D3): 6 preflop cases (BTN raise best, BB call best, a fold graded
correct inside the margin of error, a fold inaccuracy, two fold blunders, one
per seat) and 24 postflop cases (8 per street; verdicts 9 correct with at
least 3 best and 2 non-best, all 3 acceptable options the fixture has, 6
inaccuracy, 6 blunder; at least 8 facing a bet and 8 not, 8 per hero seat,
4 flops and 5 hand classes). ``ungraded``/``reference`` cannot be produced
through the play API, so they are not in the set.

Postflop case path: the fixture's steps up to the target node, the steered
target action, then the most frequent action (lowest index on a tie) at each
later hero node until a terminal. A preflop case is the single preflop
decision; it is seeded into a session whose stopping point is preflop.

Selection is a seeded shuffle plus a greedy fill under the hard quotas; if
the soft quotas (bet/seat/flop/class spread) miss, the next deterministic
attempt is tried. Same seed, same bytes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api import play_solver as ps  # noqa: E402

FIXTURE = ROOT / "loadtest" / "fixtures" / "play-hands.json"
FIXTURE_REL = "loadtest/fixtures/play-hands.json"
OUT = HERE / "eval-set.json"
DEFAULT_SEED = 61
MAX_ATTEMPTS = 500
FORMAT = "coach-eval-set:v1"
FULL_FORMAT = "coach-eval-set:v4"
#: #78's fresh holdout: its seed, and the seed of #61's 200-decision wide
#: sample, whose hands the fresh holdout must also avoid.
FRESH_SEED = 78
SEEN_WIDE_SEED = 200
SEEN_WIDE_N = 200
#: #81's second fresh split: on hands that no earlier case and neither
#: earlier wide sample (seeds 200 and 78) used.
FRESH81_SEED = 81
#: #83's third fresh split: on hands that no earlier case and none of the
#: three earlier wide samples (seeds 200, 78 and 81) used.
FRESH83_SEED = 83
STREETS = ("flop", "turn", "river")


class QuotaError(ValueError):
    """The fixture cannot satisfy the requested quotas."""


@dataclass(frozen=True)
class Quotas:
    per_street: int = 8
    correct: int = 9
    correct_best_min: int = 3
    correct_non_best_min: int = 2
    acceptable: int = 3
    inaccuracy: int = 6
    blunder: int = 6
    facing_min: int = 8
    not_facing_min: int = 8
    per_seat_min: int = 8
    flops_min: int = 4
    hand_classes_min: int = 5
    holdout_preflop: int = 2
    holdout_per_street: int = 3
    holdout_acceptable: int = 1

    def verdicts(self) -> dict[str, int]:
        return {
            "correct": self.correct,
            "acceptable": self.acceptable,
            "inaccuracy": self.inaccuracy,
            "blunder": self.blunder,
        }


DEFAULT_QUOTAS = Quotas()

#: The fresh holdout has no acceptable cases: the fixture's only three
#: acceptable options are all in the #61 set.
FRESH_QUOTAS = Quotas(correct=10, acceptable=0, inaccuracy=7, blunder=7)

#: (name, position, action, verdict, chosen_is_best) for the 6 preflop slots.
PREFLOP_SLOTS = (
    ("btn-raise-best", "BTN", "r", "correct", True),
    ("bb-call-best", "BB", "c", "correct", True),
    ("fold-correct-not-best", None, "f", "correct", False),
    ("fold-inaccuracy", None, "f", "inaccuracy", None),
    ("fold-blunder-btn", "BTN", "f", "blunder", None),
    ("fold-blunder-bb", "BB", "f", "blunder", None),
)


def fixture_sha256(path: Path = FIXTURE) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_fixture(path: Path = FIXTURE) -> dict:
    return json.loads(path.read_text("utf8"))


def dumps(manifest: dict) -> str:
    return json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def _internal(node_path: str) -> str:
    return "" if node_path == "root" else node_path


def _external(path: str) -> str:
    return "root" if path == "" else path


def _child(path: str, index: int) -> str:
    return str(index) if path == "" else f"{path}.{index}"


def _is_best(grade: dict) -> bool:
    losses = [a["ev_loss_bb"] for a in grade["actions"] if a["ev_loss_bb"] is not None]
    chosen = next(a for a in grade["actions"] if a["is_chosen"])
    return bool(losses) and chosen["ev_loss_bb"] == min(losses)


def _chosen_label(grade: dict) -> str:
    return next(a["action_label"] for a in grade["actions"] if a["is_chosen"])


def _facing(grade: dict) -> bool:
    context = grade["action_context"]
    if grade["street"] == "preflop":
        return context["facing_action"] != "unopened"
    return bool(context["facing_bet"])


def _case(hand_id: str, position: str, steps: list[dict], grade: dict) -> dict:
    return {
        "source_hand_id": hand_id,
        "steps": steps,
        "node_path": grade["node_path"],
        "chosen_action_code": grade["chosen_action_code"],
        "chosen_label": _chosen_label(grade),
        "street": grade["street"],
        "board": list(grade["board_cards"]),
        "verdict": grade["verdict"],
        "position": position,
        "facing_bet": _facing(grade),
        "hand_class": grade["hand_class"],
        "chosen_is_best": _is_best(grade),
    }


def _continue(instance: dict, path: str) -> list[dict]:
    """Most frequent action at each later hero node, until a terminal."""
    steps = []
    while path not in instance["ends"]:
        node = instance["nodes"].get(path)
        if node is None:
            raise RuntimeError(f"path {path!r} leaves the solve tree")
        best = max(range(len(node["a"])), key=lambda i: (node["f"][i], -i))
        steps.append({"node_path": _external(path), "action": node["a"][best]})
        path = _child(path, best)
    return steps


def postflop_candidates(fixture: dict) -> list[dict]:
    """Every (fixture hand, postflop node on its path, action) as a case."""
    out = []
    for hand in fixture["hands"]:
        hand_id = hand["source_hand_id"]
        flop, index = ps.parse_source_hand_id(hand_id)
        _, instance = ps.get_hand(flop, index)
        position = "BTN" if instance["hero"] == 1 else "BB"
        steps = hand["steps"]
        for at, step in enumerate(steps):
            if step["node_path"] == "preflop":
                continue
            path = _internal(step["node_path"])
            node = instance["nodes"][path]
            for action_index, action in enumerate(node["a"]):
                grade = ps.grade_decision(flop, index, step["node_path"], action)
                tail = _continue(instance, _child(path, action_index))
                case_steps = [dict(s) for s in steps[:at]]
                case_steps.append({"node_path": step["node_path"], "action": action})
                case_steps.extend(tail)
                out.append(_case(hand_id, position, case_steps, grade))
    return out


def preflop_candidates(fixture: dict) -> list[dict]:
    out = []
    for hand in fixture["hands"]:
        hand_id = hand["source_hand_id"]
        flop, index = ps.parse_source_hand_id(hand_id)
        _, instance = ps.get_hand(flop, index)
        position = "BTN" if instance["hero"] == 1 else "BB"
        for action in ("r", "f") if position == "BTN" else ("c", "f"):
            grade = ps.grade_decision(flop, index, "preflop", action)
            out.append(_case(hand_id, position, [{"node_path": "preflop", "action": action}], grade))
    return out


def _slot_matches(case: dict, slot: tuple) -> bool:
    _, position, action, verdict, best = slot
    return (
        (position is None or case["position"] == position)
        and case["chosen_action_code"] == action
        and case["verdict"] == verdict
        and (best is None or case["chosen_is_best"] == best)
    )


def _flop_of(case: dict) -> str:
    return case["source_hand_id"].split("/")[1].split("#")[0]


def _soft_ok(post: list[dict], q: Quotas) -> bool:
    facing = sum(c["facing_bet"] for c in post)
    btn = sum(c["position"] == "BTN" for c in post)
    return (
        facing >= q.facing_min
        and len(post) - facing >= q.not_facing_min
        and btn >= q.per_seat_min
        and len(post) - btn >= q.per_seat_min
        and len({_flop_of(c) for c in post}) >= q.flops_min
        and len({c["hand_class"] for c in post}) >= q.hand_classes_min
    )


def _precheck(post: list[dict], pre: list[dict], q: Quotas) -> None:
    for verdict, need in q.verdicts().items():
        hands = {c["source_hand_id"] for c in post if c["verdict"] == verdict}
        if len(hands) < need:
            raise QuotaError(
                f"{verdict}: need {need} postflop cases on distinct hands, "
                f"the fixture has {len(hands)}"
            )
    if sum(q.verdicts().values()) != q.per_street * len(STREETS):
        raise QuotaError("verdict quotas must add up to per_street * 3")
    for slot in PREFLOP_SLOTS:
        if not any(_slot_matches(c, slot) for c in pre):
            raise QuotaError(f"preflop slot {slot[0]}: no fixture hand produces it")


def _pick_postflop(post: list[dict], rng: random.Random, q: Quotas, used: set[str]) -> list[dict] | None:
    order = post[:]
    rng.shuffle(order)
    # Scarce verdicts first, so the greedy fill cannot starve them.
    supply = Counter(c["verdict"] for c in post)
    order.sort(key=lambda c: supply[c["verdict"]])
    want = q.verdicts()
    best_cap = q.correct - q.correct_non_best_min
    non_best_cap = q.correct - q.correct_best_min
    picked: list[dict] = []
    street_n: Counter = Counter()
    verdict_n: Counter = Counter()
    best_n = non_best_n = 0
    hands = set(used)
    for c in order:
        v = c["verdict"]
        if c["source_hand_id"] in hands or street_n[c["street"]] >= q.per_street:
            continue
        if verdict_n[v] >= want.get(v, 0):
            continue
        if v == "correct":
            if c["chosen_is_best"] and best_n >= best_cap:
                continue
            if not c["chosen_is_best"] and non_best_n >= non_best_cap:
                continue
        picked.append(c)
        hands.add(c["source_hand_id"])
        street_n[c["street"]] += 1
        verdict_n[v] += 1
        if v == "correct":
            if c["chosen_is_best"]:
                best_n += 1
            else:
                non_best_n += 1
    if len(picked) != q.per_street * len(STREETS) or not _soft_ok(picked, q):
        return None
    return picked


def _pick_preflop(pre: list[dict], rng: random.Random, used: set[str]) -> list[dict] | None:
    picked = []
    hands = set(used)
    for slot in PREFLOP_SLOTS:
        options = [c for c in pre if _slot_matches(c, slot) and c["source_hand_id"] not in hands]
        if not options:
            return None
        choice = rng.choice(options)
        picked.append(dict(choice, preflop_slot=slot[0]))
        hands.add(choice["source_hand_id"])
    return picked


def _split(pre: list[dict], post: list[dict], rng: random.Random, q: Quotas) -> None:
    for c in pre + post:
        c["split"] = "tune"
    for c in rng.sample(pre, q.holdout_preflop):
        c["split"] = "holdout"
    acceptable = [c for c in post if c["verdict"] == "acceptable"]
    chosen_acc = rng.sample(acceptable, q.holdout_acceptable)
    for c in chosen_acc:
        c["split"] = "holdout"
    for street in STREETS:
        pool = [c for c in post if c["street"] == street and c["verdict"] != "acceptable"]
        for c in rng.sample(pool, q.holdout_per_street):
            c["split"] = "holdout"


def build(fixture: dict, *, seed: int = DEFAULT_SEED, quotas: Quotas = DEFAULT_QUOTAS) -> dict:
    """The eval-set manifest for ``seed``. Raises ``QuotaError`` if impossible."""
    post_all = postflop_candidates(fixture)
    pre_all = preflop_candidates(fixture)
    _precheck(post_all, pre_all, quotas)
    for attempt in range(MAX_ATTEMPTS):
        rng = random.Random(f"{seed}:{attempt}")
        post = _pick_postflop(post_all, rng, quotas, set())
        if post is None:
            continue
        pre = _pick_preflop(pre_all, rng, {c["source_hand_id"] for c in post})
        if pre is None:
            continue
        pre = [dict(c) for c in pre]
        post = [dict(c) for c in post]
        _split(pre, post, rng, quotas)
        order = {s: i for i, s in enumerate(("preflop", *STREETS))}
        post.sort(key=lambda c: (order[c["street"]], c["verdict"], c["source_hand_id"], c["node_path"]))
        counters: Counter = Counter()
        for c in pre + post:
            counters[c["street"]] += 1
            c["case_id"] = f"{c['street']}-{counters[c['street']]:02d}"
        cases = pre + post
        return {
            "format": FORMAT,
            "seed": seed,
            "attempt": attempt,
            "source": {
                "fixture": FIXTURE_REL,
                "fixture_sha256": fixture_sha256(),
                "solve_pack_id": ps.SOLVE_PACK_ID,
            },
            "excluded": {
                "ungraded": "only migration 0004's legacy backfill writes ungraded rows, and "
                "the coach answers them with the template without calling the engine",
                "reference": "no current code path writes reference-graded decisions "
                "with a real verdict",
            },
            "cases": cases,
        }
    raise QuotaError(f"no selection met every quota in {MAX_ATTEMPTS} attempts (seed {seed})")


def wide_cases(n: int, *, seed: int = SEEN_WIDE_SEED, exclude: set[str] = frozenset()) -> list[dict]:
    """``n`` random decisions over every pack flop (seeded, no excluded hand)."""
    rng = random.Random(f"wide:{seed}")
    flops = [(e["flop"], e["instances"]) for e in ps.load_manifest()["flops"]]
    out: list[dict] = []
    seen: set[str] = set(exclude)
    while len(out) < n:
        flop, count = rng.choice(flops)
        index = rng.randrange(count)
        hand_id = ps.source_hand_id(flop, index)
        if hand_id in seen:
            continue
        seen.add(hand_id)
        _, instance = ps.get_hand(flop, index)
        position = "BTN" if instance["hero"] == 1 else "BB"
        if rng.random() < 0.2:
            node_path = "preflop"
            action = rng.choice(("r", "f") if position == "BTN" else ("c", "f"))
        else:
            path = rng.choice(sorted(instance["nodes"]))
            node_path = "root" if path == "" else path
            action = rng.choice(instance["nodes"][path]["a"])
        grade = ps.grade_decision(flop, index, node_path, action)
        case = _case(hand_id, position, [], grade)
        case.update(case_id=f"wide-{len(out) + 1:03d}", split="wide")
        out.append(case)
    return out


def _hands(cases) -> set[str]:
    return {c["source_hand_id"] for c in cases}


def seen_wide_samples(cases: list[dict]) -> dict[int, list[dict]]:
    """The wide samples earlier issues read, rebuilt exactly as each was drawn.

    #61's (seed 200) skipped #61's 30 cases; #78's (seed 78, ``diagnose.py
    --wide 200``) skipped those, the 30 ``fresh`` cases and #61's sample;
    #81's (seed 81) skipped all 90 cases up to ``fresh81`` and both earlier
    samples. The #81 sample is only rebuilt when ``cases`` holds the
    ``fresh81`` split it was drawn around. Later splits in ``cases`` do not
    move any of them.
    """
    first = [c for c in cases if c["split"] in ("tune", "holdout")]
    up_to_78 = [c for c in cases if c["split"] in ("tune", "holdout", "fresh")]
    up_to_81 = [c for c in cases if c["split"] in ("tune", "holdout", "fresh", "fresh81")]
    w200 = wide_cases(SEEN_WIDE_N, seed=SEEN_WIDE_SEED, exclude=_hands(first))
    w78 = wide_cases(SEEN_WIDE_N, seed=FRESH_SEED, exclude=_hands(up_to_78) | _hands(w200))
    out = {SEEN_WIDE_SEED: w200, FRESH_SEED: w78}
    if any(c["split"] == "fresh81" for c in cases):
        out[FRESH81_SEED] = wide_cases(
            SEEN_WIDE_N, seed=FRESH81_SEED, exclude=_hands(up_to_81) | _hands(w200) | _hands(w78)
        )
    return out


#: How many unseen pack hands #83's split draws from. By #83 only 26 of the
#: fixture's 120 hands were unseen, too few for 30 cases on distinct hands.
PACK_POOL_N = 120


def pack_hands(n: int, *, seed: int, exclude: set[str]) -> dict:
    """A fixture-shaped pool of ``n`` pack hands no excluded hand is in (seeded).

    Each hand's steps are the line a fixture hand would record: the
    continuing preflop action (BTN raise, BB call), then the most frequent
    action (lowest index on a tie) at each hero node until a terminal.
    ``postflop_candidates`` then offers every action at every node on that
    line, exactly as it does for the fixture.
    """
    rng = random.Random(f"pack:{seed}")
    flops = [(e["flop"], e["instances"]) for e in ps.load_manifest()["flops"]]
    universe = [ps.source_hand_id(flop, index) for flop, count in flops for index in range(count)]
    pool = [hand_id for hand_id in universe if hand_id not in exclude]
    hands = []
    for hand_id in sorted(rng.sample(pool, n)):
        flop, index = ps.parse_source_hand_id(hand_id)
        _, instance = ps.get_hand(flop, index)
        preflop = "r" if instance["hero"] == 1 else "c"
        steps = [{"node_path": "preflop", "action": preflop}, *_continue(instance, "")]
        hands.append({"source_hand_id": hand_id, "steps": steps})
    return {"hands": hands}


def build_fresh(fixture: dict, exclude: set[str], *, seed: int = FRESH_SEED,
                quotas: Quotas = FRESH_QUOTAS, split: str = "fresh") -> tuple[list[dict], int]:
    """A fresh split: the #61 quotas (minus acceptable) on unseen hands.

    ``split`` is also the case-id prefix (``fresh-flop-01``, ``fresh81-flop-01``).
    """
    post_all = [c for c in postflop_candidates(fixture) if c["source_hand_id"] not in exclude]
    pre_all = [c for c in preflop_candidates(fixture) if c["source_hand_id"] not in exclude]
    _precheck(post_all, pre_all, quotas)
    for attempt in range(MAX_ATTEMPTS):
        rng = random.Random(f"fresh:{seed}:{attempt}")
        post = _pick_postflop(post_all, rng, quotas, set())
        if post is None:
            continue
        pre = _pick_preflop(pre_all, rng, {c["source_hand_id"] for c in post})
        if pre is None:
            continue
        order = {s: i for i, s in enumerate(("preflop", *STREETS))}
        post = sorted((dict(c) for c in post),
                      key=lambda c: (order[c["street"]], c["verdict"], c["source_hand_id"], c["node_path"]))
        counters: Counter = Counter()
        cases = [dict(c) for c in pre] + post
        for c in cases:
            counters[c["street"]] += 1
            c["case_id"] = f"{split}-{c['street']}-{counters[c['street']]:02d}"
            c["split"] = split
        return cases, attempt
    raise QuotaError(f"no fresh selection met every quota in {MAX_ATTEMPTS} attempts (seed {seed})")


def build_manifest(fixture: dict) -> dict:
    """The committed eval set: #61's 30, #78's 30 ``fresh``, #81's 30 ``fresh81``, #83's 30 ``fresh83``."""
    manifest = build(fixture, seed=DEFAULT_SEED)
    seen = {c["source_hand_id"] for c in manifest["cases"]}
    seen |= {c["source_hand_id"] for c in wide_cases(SEEN_WIDE_N, seed=SEEN_WIDE_SEED, exclude=seen)}
    fresh, attempt = build_fresh(fixture, seen)
    manifest["format"] = FULL_FORMAT
    manifest["cases"] = manifest["cases"] + fresh
    manifest["fresh"] = {
        "seed": FRESH_SEED,
        "attempt": attempt,
        "excludes": ["the 30 #61 cases", f"the #61 wide sample (seed {SEEN_WIDE_SEED})"],
        "note": "split 'fresh' is #78's holdout; #61's tune and holdout splits have both been seen",
    }
    # #81: every earlier case and both earlier wide samples have been read.
    earlier = manifest["cases"]
    exclude = _hands(earlier)
    seen = seen_wide_samples(earlier)
    for seed in (SEEN_WIDE_SEED, FRESH_SEED):
        exclude |= _hands(seen[seed])
    fresh81, attempt81 = build_fresh(fixture, exclude, seed=FRESH81_SEED, split="fresh81")
    manifest["cases"] = earlier + fresh81
    manifest["fresh81"] = {
        "seed": FRESH81_SEED,
        "attempt": attempt81,
        "excludes": [
            "the 30 #61 cases", "the 30 #78 fresh cases",
            f"the #61 wide sample (seed {SEEN_WIDE_SEED})", f"the #78 wide sample (seed {FRESH_SEED})",
        ],
        "note": "split 'fresh81' is #81's holdout; 'fresh' was read in #78",
    }
    # #83: all 90 cases and the three earlier wide samples have been read.
    earlier = manifest["cases"]
    exclude = _hands(earlier)
    for sample in seen_wide_samples(earlier).values():
        exclude |= _hands(sample)
    pool = pack_hands(PACK_POOL_N, seed=FRESH83_SEED, exclude=exclude)
    fresh83, attempt83 = build_fresh(pool, exclude, seed=FRESH83_SEED, split="fresh83")
    manifest["cases"] = earlier + fresh83
    manifest["fresh83"] = {
        "seed": FRESH83_SEED,
        "attempt": attempt83,
        "excludes": [
            "the 30 #61 cases", "the 30 #78 fresh cases", "the 30 #81 fresh81 cases",
            f"the #61 wide sample (seed {SEEN_WIDE_SEED})", f"the #78 wide sample (seed {FRESH_SEED})",
            f"the #81 wide sample (seed {FRESH81_SEED})",
        ],
        "hand_pool": f"{PACK_POOL_N} unseen pack hands drawn with seed {FRESH83_SEED} "
        "(pack_hands); only 26 fixture hands were left unseen",
        "note": "split 'fresh83' is #83's holdout; 'fresh81' was read in #81",
    }
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--check", action="store_true", help="exit 1 if the output would change")
    args = parser.parse_args(argv)
    text = dumps(build_manifest(load_fixture()))
    if args.check:
        same = args.out.exists() and args.out.read_text("utf8") == text
        print("eval set is up to date" if same else "eval set would change")
        return 0 if same else 1
    args.out.write_text(text, "utf8")
    manifest = json.loads(text)
    print(f"wrote {len(manifest['cases'])} cases to {args.out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
