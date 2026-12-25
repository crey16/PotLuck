"""Seed the eval set into the LOCAL Supabase stack through the real play API.

    python scripts/coach-eval/seed_db.py [--api http://127.0.0.1:8011]

Runs as local test user **player2** (player1 stays free for manual dev).
Credentials come from ``~/.potluck-localdb/users.env``; the Supabase URL and
anon key from ``.env.localdev``. Every target must be loopback.

Two sessions: ``eval-preflop`` (stopping point preflop, for the 6 preflop
cases) and ``eval-postflop`` (river). Each case is one hand: its steps are
posted in order, the target decision's verdict is compared with the eval
set's, and the hand is completed. A mismatch stops the run before anything
else is sent.

Every client id is ``uuid5(NAMESPACE, ...)``, so a rerun creates nothing new:
the API answers each request with the row it already has. The local decision
UUIDs are written to the git-ignored ``.local/decisions.json`` (mode 600) and
never committed or printed.

To reseed from scratch: ``seed_db.py --reset`` deletes ONLY player2's two
eval sessions (the delete cascades to their hands, decisions, actions and
cached coach texts), then seeds again.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

HERE = Path(__file__).resolve().parent
EVAL_SET = HERE / "eval-set.json"
DECISIONS = HERE / ".local" / "decisions.json"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/crey16/PotLuck/issues/61")
DEFAULT_API = "http://127.0.0.1:8011"


class SeedMismatch(RuntimeError):
    """The API graded a target decision differently from the eval set."""


@dataclass(frozen=True)
class SessionPlan:
    key: str
    client_session_id: str
    config: dict


@dataclass(frozen=True)
class DecisionPlan:
    client_decision_id: str
    node_path: str
    action: str
    is_target: bool


@dataclass(frozen=True)
class CasePlan:
    case_id: str
    session: str
    client_hand_id: str
    source_hand_id: str
    decisions: tuple[DecisionPlan, ...]
    expected_verdict: str
    complete: bool = True


def _id(*parts: str) -> str:
    return str(uuid.uuid5(NAMESPACE, "/".join(parts)))


def plan_sessions() -> dict[str, SessionPlan]:
    return {
        "preflop": SessionPlan("preflop", _id("session", "eval-preflop"), {"stopping_point": "preflop"}),
        "postflop": SessionPlan("postflop", _id("session", "eval-postflop"), {"stopping_point": "river"}),
    }


def plan_case(case: dict) -> CasePlan:
    base = (case["case_id"], case["source_hand_id"])
    decisions = tuple(
        DecisionPlan(
            _id(*base, "step", str(i), step["node_path"], step["action"]),
            step["node_path"],
            step["action"],
            step["node_path"] == case["node_path"],
        )
        for i, step in enumerate(case["steps"])
    )
    return CasePlan(
        case_id=case["case_id"],
        session="preflop" if case["street"] == "preflop" else "postflop",
        client_hand_id=_id(*base, "hand"),
        source_hand_id=case["source_hand_id"],
        decisions=decisions,
        expected_verdict=case["verdict"],
    )


class PlayApi(Protocol):
    def create_session(self, client_session_id: str, config: dict) -> dict: ...
    def create_hand(self, session_id: str, client_hand_id: str, source_hand_id: str) -> dict: ...
    def create_decision(self, hand_id: str, client_decision_id: str, node_path: str, action: str) -> dict: ...
    def complete_hand(self, hand_id: str) -> dict: ...


RESET_SQL = "delete from play_sessions where user_id = %s and client_session_id = any(%s::uuid[])"


def reset(dsn: str, user_id: str, *, connect=None) -> int:
    """Delete the eval user's two eval sessions (cascades). Returns rows deleted."""
    from localonly import require_loopback

    require_loopback("DATABASE_URL", dsn)
    uuid.UUID(user_id)
    ids = sorted(s.client_session_id for s in plan_sessions().values())
    if connect is None:
        import psycopg

        connect = psycopg.connect
    with connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(RESET_SQL, (user_id, ids))
            count = cur.rowcount
        conn.commit()
    return int(count)


def write_private(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def run(cases: list[dict], api: PlayApi, out: Path = DECISIONS, *, log=print) -> dict:
    """Seed ``cases``; return and write ``{cases: {case_id: ids}, warmup_decision_id}``."""
    sessions = plan_sessions()
    session_ids: dict[str, str] = {}
    result: dict[str, Any] = {"cases": {}, "warmup_decision_id": None}
    for case in cases:
        plan = plan_case(case)
        if plan.session not in session_ids:
            s = sessions[plan.session]
            session_ids[plan.session] = str(api.create_session(s.client_session_id, s.config)["id"])
        hand_id = str(api.create_hand(session_ids[plan.session], plan.client_hand_id, plan.source_hand_id)["id"])
        target_id = None
        followups: list[str] = []
        for d in plan.decisions:
            row = api.create_decision(hand_id, d.client_decision_id, d.node_path, d.action)
            if d.is_target:
                actual = row["verdict"]
                log(f"{plan.case_id}: expected {plan.expected_verdict}, got {actual}")
                if actual != plan.expected_verdict:
                    raise SeedMismatch(
                        f"{plan.case_id}: expected {plan.expected_verdict}, API graded {actual}"
                    )
                target_id = str(row["id"])
            elif target_id is not None:
                followups.append(str(row["id"]))
        api.complete_hand(hand_id)
        result["cases"][plan.case_id] = {"decision_id": target_id, "hand_id": hand_id}
        if result["warmup_decision_id"] is None and followups:
            result["warmup_decision_id"] = followups[0]
    write_private(out, result)
    return result


def main(argv: list[str] | None = None) -> int:
    from client import ApiClient
    from localonly import USERS_ENV, app_root, load_localdev, load_player

    parser = argparse.ArgumentParser(description="Seed the coach eval set (local only).")
    parser.add_argument("--api", default=DEFAULT_API)
    parser.add_argument("--users", type=Path, default=USERS_ENV)
    parser.add_argument("--reset", action="store_true",
                        help="first delete the eval user's two eval sessions (cascades), then seed")
    args = parser.parse_args(argv)
    env = load_localdev(app_root())
    api = ApiClient(api_url=args.api, supabase_url=env["SUPABASE_URL"],
                    anon_key=env["NEXT_PUBLIC_SUPABASE_ANON_KEY"])
    api.login(load_player(args.users, 2))
    if args.reset:
        print(f"reset: deleted {reset(env['DATABASE_URL'], api.user_id())} eval sessions")
    cases = json.loads(EVAL_SET.read_text("utf8"))["cases"]
    result = run(cases, api, DECISIONS)
    print(f"seeded {len(result['cases'])} cases; ids in .local/decisions.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
