"""Import the Poker_Tracker Google Sheet into the home-game tracker (M15,
docs/19), report on an export, or add only what is new since the last import.

    # What is wrong with each session block? (no DB, no env, no writes)
    .venv/bin/python scripts/import_poker_tracker.py --report \
        [--input scripts/data/poker_tracker_export_raw.csv] \
        [--roster names.txt] [--prior old_export.csv] [--json out.json|-]

    # First import into a new group
    .venv/bin/python scripts/import_poker_tracker.py \
        --owner-user-id <uuid> [--group-name "Home Game"] [--dry-run]

    # Later: only sessions the group does not already have
    .venv/bin/python scripts/import_poker_tracker.py --incremental \
        --owner-user-id <uuid> [--group-name "Home Game" | --group-id <uuid>] \
        [--dry-run [--baseline last_imported.csv]]

Input (--input, default scripts/data/poker_tracker_session_log.csv —
git-ignored, it is real people's money) is either the normalised file, one
row per player-appearance:

    date,player,paid_in_cents,paid_out_cents
    2026-07-23,ALICE,22000,26200

or the raw Session Log export; the shape is detected from the header.
`--report` defaults to the raw export, because that is the file where a
blank-date block still exists to be seen.

Rules from docs/19, all enforced here:
- Only Session Log facts are imported. Every derived tab (Summary, the
  leaderboards) is recomputed by the app — the sheet's ROI tab has a live
  formula bug, which is exactly why nothing derived crosses over.
- Sheet totals are night TOTALS, not events: each becomes ONE lump entry
  per direction flagged imported=true, so it is never mistaken for
  observed rebuy timing.
- Players become identities with stable ids, title-cased for display, and
  are NEVER merged by name similarity — SAHIL and SAHIR are two people. An
  incremental import reuses an existing roster row only when its display
  name is the same name (the same case-insensitive key the
  group_players_active_name index enforces); anything else is a new player,
  listed in the plan for a human to read before it is written.
- Every session must balance in/out to exactly $0.00 before anything is
  written (the same in-minus-out rule as api.games.ledger_balance), and the
  whole import is one transaction.
- Nothing here touches attempts, skill_stats, XP or any training table.

Idempotence: a fresh import refuses if the owner already owns a group of
this name. An incremental import skips a session whose date the group
already has with identical per-player totals, and REFUSES the whole run if
any such date differs — an edited past night is corrected in the app
(reopen, void, re-enter), never silently overwritten from the sheet.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import pathlib
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
CSV_PATH = SCRIPTS / "data" / "poker_tracker_session_log.csv"
RAW_PATH = SCRIPTS / "data" / "poker_tracker_export_raw.csv"

sys.path.insert(0, str(REPO))
sys.path.insert(0, str(SCRIPTS))

# Pure helpers only: importing api.games needs no env (the pool is lazy).
from api.games import new_invite_code, title_case_name  # noqa: E402
from normalize_poker_tracker_export import (  # noqa: E402
    ERROR,
    INFO,
    WARNING,
    Block,
    Issue,
    check_blocks,
    format_cents,
    has_errors,
    is_empty_template,
    load_blocks,
)

Session = dict[str, tuple[int, int]]  # player key -> (in_cents, out_cents)


# ---------------------------------------------------------------------
# Report (pure apart from reading files)
# ---------------------------------------------------------------------


def load_known_players(
    roster: pathlib.Path | None, prior: pathlib.Path | None
) -> set[str] | None:
    """Sheet-name keys (stripped, upper-case) from a roster file (one name
    per line, or any CSV with a `player` column) and/or a prior export."""
    if roster is None and prior is None:
        return None
    known: set[str] = set()
    if roster is not None:
        text = roster.read_text()
        first = text.splitlines()[0] if text else ""
        if "player" in [c.strip().lower() for c in first.split(",")]:
            with roster.open(newline="") as f:
                known |= {
                    (r.get("player") or "").strip().upper()
                    for r in csv.DictReader(f)
                }
        else:
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    known.add(line.upper())
    if prior is not None:
        known |= {r.name for b in load_blocks(prior) for r in b.rows if r.name}
    known.discard("")
    return known


def build_report(
    blocks: list[Block], known_players: set[str] | None = None
) -> dict[str, Any]:
    results = check_blocks(blocks, known_players)
    out_blocks = []
    counts: dict[str, int] = {}
    for block, issues in results:
        total_in, total_out = block.sums()
        for issue in issues:
            counts[issue.code] = counts.get(issue.code, 0) + 1
        out_blocks.append(
            {
                "index": block.index,
                "line": block.line,
                "date": block.date,
                "date_text": block.date_text,
                "label": block.label,
                "players": len(block.rows),
                "in_cents": total_in,
                "out_cents": total_out,
                "balance_cents": total_in - total_out,
                "issues": [asdict(i) for i in issues],
            }
        )
    blocks_with_errors = sum(
        1 for b in out_blocks if any(i["severity"] == ERROR for i in b["issues"])
    )
    return {
        "blocks": out_blocks,
        "summary": {
            "blocks": len(out_blocks),
            "sessions": sum(
                1 for b, _ in results if not is_empty_template(b) and b.rows
            ),
            "blocks_with_errors": blocks_with_errors,
            "issue_counts": dict(sorted(counts.items())),
            "roster_checked": known_players is not None,
        },
        "ok": not has_errors(results),
    }


def render_report(report: dict[str, Any]) -> str:
    lines = []
    header = (
        f"{'#':>3}  {'line':>5}  {'date':<12}  {'plyr':>4}  "
        f"{'in':>11}  {'out':>11}  {'in-out':>11}  flags"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for b in report["blocks"]:
        flags = sorted(
            {i["code"] for i in b["issues"] if i["severity"] != INFO}
        ) or (["empty template"] if b["issues"] else ["ok"])
        balance = (
            format_cents(b["balance_cents"], signed=True) if b["balance_cents"] else "0"
        )
        lines.append(
            f"{b['index']:>3}  {b['line']:>5}  {b['label']:<12}  {b['players']:>4}  "
            f"{format_cents(b['in_cents']):>11}  {format_cents(b['out_cents']):>11}  "
            f"{balance:>11}  {', '.join(flags)}"
        )
    detail = [
        (b, i)
        for b in report["blocks"]
        for i in b["issues"]
        if i["severity"] != INFO
    ]
    if detail:
        lines.append("")
        lines.append("Details")
        for b, i in detail:
            who = f" {i['player']}:" if i["player"] else ""
            where = f" (line {i['line']})" if i["line"] else ""
            lines.append(
                f"  [{i['severity']:<7}] block {b['index']} {b['label']}:"
                f"{who} {i['message']}{where}"
            )
    s = report["summary"]
    lines.append("")
    counts = ", ".join(f"{k}={v}" for k, v in s["issue_counts"].items()) or "none"
    lines.append(
        f"{s['blocks']} blocks, {s['sessions']} sessions, "
        f"{s['blocks_with_errors']} with errors; issues: {counts}"
    )
    if not s["roster_checked"]:
        lines.append("(no --roster/--prior given: unknown players not checked)")
    lines.append(
        "OK — nothing the importer or API would refuse"
        if report["ok"]
        else "REFUSED — fix the errors above before importing"
    )
    return "\n".join(lines)


def run_report(args: argparse.Namespace) -> int:
    path = args.input or (RAW_PATH if RAW_PATH.exists() else CSV_PATH)
    if not path.exists():
        print(f"missing {path}", file=sys.stderr)
        return 2
    known = load_known_players(args.roster, args.prior)
    report = build_report(load_blocks(path), known)
    report["input"] = str(path)
    if args.json == "-":
        print(json.dumps(report, indent=2))
    else:
        print(render_report(report))
        if args.json:
            pathlib.Path(args.json).write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["ok"] else 1


# ---------------------------------------------------------------------
# Planning (pure): what an import would write
# ---------------------------------------------------------------------


def player_key(display_name: str) -> str:
    """The identity key the DB's group_players_active_name index enforces:
    lower(display_name). Exact equality on it is the same name, not a
    similar one."""
    return display_name.lower()


@dataclass
class ExistingPlayer:
    id: str
    display_name: str
    archived: bool = False


@dataclass
class Existing:
    """What the group already holds. Session values are keyed by
    player_key(display_name) and summed over non-voided entries."""

    players: list[ExistingPlayer] = field(default_factory=list)
    sessions: dict[str, Session] = field(default_factory=dict)


@dataclass
class Conflict:
    date: str
    changes: list[str]


@dataclass
class Plan:
    # sheet NAME -> display name, for roster rows to create
    new_players: dict[str, str] = field(default_factory=dict)
    # sheet NAME -> existing player id
    reuse_players: dict[str, str] = field(default_factory=dict)
    # (date, {sheet NAME: (in, out)}) to create, in date order
    create: list[tuple[str, Session]] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)  # player-identity problems

    @property
    def ok(self) -> bool:
        return not self.conflicts and not self.refusals


def sessions_from_blocks(blocks: list[Block]) -> dict[str, Session]:
    """Only call on blocks that passed check_blocks with no errors."""
    sessions: dict[str, Session] = {}
    for block in blocks:
        if is_empty_template(block) or not block.rows:
            continue
        assert block.date is not None
        sessions[block.date] = {
            r.name: (r.in_cents or 0, r.out_cents or 0) for r in block.rows
        }
    return sessions


def _session_changes(sheet: dict[str, tuple[int, int]], db: Session) -> list[str]:
    changes = []
    for key in sorted(set(sheet) | set(db)):
        old = db.get(key)
        new = sheet.get(key)
        if old == new:
            continue
        if old is None:
            changes.append(f"{key}: not in the group's session, sheet has in/out "
                           f"{format_cents(new[0])}/{format_cents(new[1])}")
        elif new is None:
            changes.append(f"{key}: in the group's session "
                           f"({format_cents(old[0])}/{format_cents(old[1])}), "
                           "not in the sheet")
        else:
            changes.append(f"{key}: group has {format_cents(old[0])}/"
                           f"{format_cents(old[1])}, sheet has "
                           f"{format_cents(new[0])}/{format_cents(new[1])}")
    return changes


def plan_import(sessions: dict[str, Session], existing: Existing | None) -> Plan:
    """Decide, without touching anything, exactly what an import writes.

    existing=None is a fresh import into a new group: every player and every
    session is new. Otherwise a session whose date the group already has is
    skipped when its per-player totals match, and is a conflict when they do
    not."""
    plan = Plan()
    existing = existing or Existing()

    by_key: dict[str, list[ExistingPlayer]] = {}
    for p in existing.players:
        by_key.setdefault(player_key(p.display_name), []).append(p)

    names = sorted({n for s in sessions.values() for n in s})
    display_seen: dict[str, str] = {}
    for name in names:
        display = title_case_name(name)
        key = player_key(display)
        if key in display_seen:
            plan.refusals.append(
                f"sheet names {display_seen[key]!r} and {name!r} would share the "
                f"display name {display!r} — rename one in the sheet"
            )
            continue
        display_seen[key] = name
        matches = by_key.get(key, [])
        active = [p for p in matches if not p.archived]
        if len(active) == 1:
            plan.reuse_players[name] = active[0].id
        elif len(active) > 1:
            plan.refusals.append(f"{display!r} matches {len(active)} roster rows")
        elif matches:
            plan.refusals.append(
                f"{display!r} matches only an ARCHIVED roster row — unarchive it "
                "or rename the sheet name; refusing to guess"
            )
        else:
            plan.new_players[name] = display

    for date in sorted(sessions):
        sheet = sessions[date]
        if date not in existing.sessions:
            plan.create.append((date, sheet))
            continue
        keyed = {player_key(title_case_name(n)): v for n, v in sheet.items()}
        changes = _session_changes(keyed, existing.sessions[date])
        if changes:
            plan.conflicts.append(Conflict(date, changes))
        else:
            plan.unchanged.append(date)

    # A roster row is only worth creating if a session to be written uses it.
    used = {n for _, s in plan.create for n in s}
    plan.new_players = {n: d for n, d in plan.new_players.items() if n in used}
    return plan


def existing_from_sessions(sessions: dict[str, Session]) -> Existing:
    """An offline stand-in for the group's state, from the normalised file
    of the last import (--baseline). A prediction, not the database."""
    names = sorted({n for s in sessions.values() for n in s})
    return Existing(
        players=[
            ExistingPlayer(id=f"baseline:{n}", display_name=title_case_name(n))
            for n in names
        ],
        sessions={
            date: {player_key(title_case_name(n)): v for n, v in s.items()}
            for date, s in sessions.items()
        },
    )


def render_plan(plan: Plan, sessions: dict[str, Session]) -> str:
    lines = []
    appearances = sum(len(s) for _, s in plan.create)
    money = sum(v[0] for _, s in plan.create for v in s.values())
    lines.append(
        f"plan: create {len(plan.create)} session(s) ({appearances} appearances, "
        f"${money / 100:,.2f} through the books), {len(plan.new_players)} new "
        f"player(s), reuse {len(plan.reuse_players)}; skip {len(plan.unchanged)} "
        f"already imported; {len(plan.conflicts)} conflict(s)"
    )
    for date, s in plan.create:
        total = sum(v[0] for v in s.values())
        lines.append(f"  + session {date}: {len(s)} players, {format_cents(total)}")
    for name, display in sorted(plan.new_players.items()):
        lines.append(f"  + roster: {display}")
    for date in plan.unchanged:
        lines.append(f"  = session {date}: already in the group, identical")
    for c in plan.conflicts:
        lines.append(f"  ! session {c.date}: differs from what the group holds")
        lines.extend(f"      {line}" for line in c.changes)
    for r in plan.refusals:
        lines.append(f"  ! {r}")
    if not plan.ok:
        lines.append(
            "REFUSED — a past session differs or a player is ambiguous. Nothing "
            "is overwritten from the sheet: correct it in the app (reopen, void, "
            "re-enter) or fix the export, then run again."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------
# Database (the only impure part)
# ---------------------------------------------------------------------


def _load_env() -> None:
    # .env.local the same way scripts/gate/m85_release_gate.py does.
    env = REPO / ".env.local"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


def _connect():
    _load_env()
    from api.db import get_connection

    return get_connection()


def fetch_existing(cur, group_id: str) -> Existing:
    cur.execute(
        """
        select id::text, display_name, archived_at is not null
        from group_players where group_id = %s
        """,
        (group_id,),
    )
    players = [ExistingPlayer(*row) for row in cur.fetchall()]
    cur.execute(
        """
        select gs.session_date::text, gp.display_name,
               coalesce(sum(e.amount_cents) filter (where e.direction = 'in'), 0),
               coalesce(sum(e.amount_cents) filter (where e.direction = 'out'), 0)
        from game_sessions gs
        join session_players sp on sp.session_id = gs.id
        join group_players gp on gp.id = sp.player_id
        left join session_entries e
               on e.session_id = gs.id
              and e.player_id = sp.player_id
              and e.voided_at is null
        where gs.group_id = %s
        group by gs.session_date, gp.display_name
        """,
        (group_id,),
    )
    sessions: dict[str, Session] = {}
    for date, display, in_cents, out_cents in cur.fetchall():
        s = sessions.setdefault(date, {})
        key = player_key(display)
        prev = s.get(key, (0, 0))
        s[key] = (prev[0] + int(in_cents), prev[1] + int(out_cents))
    return Existing(players=players, sessions=sessions)


def apply_plan(cur, plan: Plan, group_id: str, owner_user_id: str) -> None:
    """Write exactly the plan. The caller owns the transaction."""
    assert plan.ok, "never apply a refused plan"
    player_ids = dict(plan.reuse_players)
    # Roster: one identity per distinct sheet name, unclaimed. (The owner
    # claims theirs in the UI — the claim inherits the whole imported history
    # because it hangs off the id.)
    for name, display in sorted(plan.new_players.items()):
        cur.execute(
            """
            insert into group_players (group_id, display_name)
            values (%s, %s) returning id
            """,
            (group_id, display),
        )
        player_ids[name] = cur.fetchone()[0]

    for date, players in plan.create:
        # Noon ET on the session date: an explicitly artificial timestamp,
        # matching the imported=true lump semantics.
        occurred_at = f"{date}T12:00:00-04:00"
        cur.execute(
            """
            insert into game_sessions
                (group_id, session_date, currency, status,
                 started_at, ended_at, settled_at, created_by)
            values (%s, %s, 'USD', 'settled', %s, %s, %s, %s)
            returning id
            """,
            (group_id, date, occurred_at, occurred_at, occurred_at, owner_user_id),
        )
        session_id = cur.fetchone()[0]
        for name, (in_cents, out_cents) in players.items():
            cur.execute(
                "insert into session_players (session_id, player_id) values (%s, %s)",
                (session_id, player_ids[name]),
            )
            # amount_cents > 0 is a schema check; a zero side (busted, or a
            # freeroll) is simply no entry.
            for direction, kind, amount in (
                ("in", "buyin", in_cents),
                ("out", "cashout", out_cents),
            ):
                if amount > 0:
                    cur.execute(
                        """
                        insert into session_entries
                            (session_id, player_id, direction, kind,
                             amount_cents, occurred_at, imported, created_by)
                        values (%s, %s, %s, %s, %s, %s, true, %s)
                        """,
                        (
                            session_id,
                            player_ids[name],
                            direction,
                            kind,
                            amount,
                            occurred_at,
                            owner_user_id,
                        ),
                    )


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------


def load_valid_sessions(path: pathlib.Path) -> dict[str, Session]:
    """Every check --report runs; any error refuses before planning."""
    if not path.exists():
        sys.exit(f"missing {path} — export the sheet's Session Log first")
    blocks = load_blocks(path)
    report = build_report(blocks)
    if not report["ok"]:
        print(render_report(report), file=sys.stderr)
        sys.exit("fix the export — nothing was written")
    return sessions_from_blocks(blocks)


def run_import(args: argparse.Namespace) -> int:
    sessions = load_valid_sessions(args.input or CSV_PATH)
    all_names = sorted({n for s in sessions.values() for n in s})
    appearances = sum(len(s) for s in sessions.values())
    grand_in = sum(v[0] for s in sessions.values() for v in s.values())
    print(
        f"{len(sessions)} sessions, {len(all_names)} players, "
        f"{appearances} appearances, ${grand_in / 100:,.2f} through the books"
    )

    if not args.incremental:
        plan = plan_import(sessions, None)
        if not plan.ok:
            print(render_plan(plan, sessions), file=sys.stderr)
            return 1
        if args.dry_run:
            for name in all_names:
                print(f"  roster: {title_case_name(name)}")
            print("dry run — nothing written")
            return 0
    elif args.dry_run and args.baseline:
        existing = existing_from_sessions(load_valid_sessions(args.baseline))
        plan = plan_import(sessions, existing)
        print(f"baseline: {args.baseline} (offline prediction — the real run "
              "re-plans against the database)")
        print(render_plan(plan, sessions))
        print("dry run — nothing written, no database contacted")
        return 0 if plan.ok else 1

    with _connect() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("select 1 from profiles where id = %s", (args.owner_user_id,))
                if cur.fetchone() is None:
                    sys.exit("owner user id not found — nothing written")

                if args.incremental:
                    if args.group_id:
                        cur.execute(
                            """
                            select id::text from poker_groups
                            where id = %s and owner_user_id = %s for update
                            """,
                            (args.group_id, args.owner_user_id),
                        )
                    else:
                        cur.execute(
                            """
                            select id::text from poker_groups
                            where owner_user_id = %s and name = %s for update
                            """,
                            (args.owner_user_id, args.group_name),
                        )
                    found = cur.fetchall()
                    if len(found) != 1:
                        sys.exit(
                            f"expected exactly one matching group owned by "
                            f"{args.owner_user_id}, found {len(found)} — nothing written"
                        )
                    group_id = found[0][0]
                    plan = plan_import(sessions, fetch_existing(cur, group_id))
                    print(render_plan(plan, sessions))
                    if not plan.ok:
                        conn.rollback()
                        return 1
                    if args.dry_run:
                        conn.rollback()
                        print("dry run — nothing written")
                        return 0
                else:
                    cur.execute(
                        """
                        select 1 from poker_groups
                        where owner_user_id = %s and name = %s
                        """,
                        (args.owner_user_id, args.group_name),
                    )
                    if cur.fetchone() is not None:
                        sys.exit(
                            f"{args.owner_user_id} already owns a group named "
                            f"{args.group_name!r} — refusing to import twice "
                            "(use --incremental to add only new sessions)"
                        )
                    cur.execute(
                        """
                        insert into poker_groups (name, owner_user_id, invite_code)
                        values (%s, %s, %s) returning id
                        """,
                        (args.group_name, args.owner_user_id, new_invite_code()),
                    )
                    group_id = cur.fetchone()[0]
                    cur.execute(
                        """
                        insert into group_members (group_id, user_id, role)
                        values (%s, %s, 'owner')
                        """,
                        (group_id, args.owner_user_id),
                    )

                apply_plan(cur, plan, group_id, args.owner_user_id)
        except Exception:
            conn.rollback()
            raise
        conn.commit()

    print(f"imported into group {group_id}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Poker_Tracker sheet -> home-game tracker (docs/19)"
    )
    parser.add_argument("--input", type=pathlib.Path)
    parser.add_argument("--report", action="store_true",
                        help="per-block validation report; no DB, no writes")
    parser.add_argument("--roster", type=pathlib.Path,
                        help="report: known names, one per line or a CSV with a player column")
    parser.add_argument("--prior", type=pathlib.Path,
                        help="report: a previous export; its names count as known")
    parser.add_argument("--json", help="report: also write JSON here ('-' = stdout only)")
    parser.add_argument("--owner-user-id")
    parser.add_argument("--group-name", default="Home Game")
    parser.add_argument("--group-id", help="incremental: target group by id")
    parser.add_argument("--incremental", action="store_true",
                        help="add only sessions the existing group does not have")
    parser.add_argument("--baseline", type=pathlib.Path,
                        help="incremental --dry-run: plan offline against this "
                             "normalised file of the last import")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.report:
        return run_report(args)
    if not args.owner_user_id:
        parser.error("--owner-user-id is required unless --report")
    if args.baseline and not (args.incremental and args.dry_run):
        parser.error("--baseline only applies to --incremental --dry-run")
    if args.group_id and not args.incremental:
        parser.error("--group-id only applies to --incremental")
    return run_import(args)


if __name__ == "__main__":
    sys.exit(main())
