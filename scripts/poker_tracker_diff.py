"""Diff two normalised Poker_Tracker session logs: what changed in the sheet
between two exports.

    .venv/bin/python scripts/poker_tracker_diff.py OLD.csv NEW.csv [--json]

Both files are the output of normalize_poker_tracker_export.py
(date,player,paid_in_cents,paid_out_cents). Sessions are keyed by date,
players by their exact sheet name — never by similarity. Reports:

- new sessions      dates only in NEW
- removed sessions  dates only in OLD
- changed sessions  dates in both whose per-player rows differ, with every
                    player's old -> new in/out
- reattributed      within a changed session, an amount that left one
                    player's in (or out) and arrived, to the cent, on
                    another player's same side — the classic "typed it on
                    the wrong row" edit, listed so it is not mistaken for
                    two unrelated changes.

Exit status follows diff(1): 0 identical, 1 different, 2 trouble (a file
that does not parse, or a duplicate player within one session).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from dataclasses import asdict, dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from normalize_poker_tracker_export import format_cents, load_blocks  # noqa: E402

Session = dict[str, tuple[int, int]]  # NAME -> (in_cents, out_cents)


class DiffInputError(ValueError):
    pass


def load_sessions(path: pathlib.Path) -> dict[str, Session]:
    sessions: dict[str, Session] = {}
    for block in load_blocks(path):
        if not block.rows:
            continue
        key = block.date or block.date_text or "(blank)"
        s = sessions.setdefault(key, {})
        for row in block.rows:
            if row.error:
                raise DiffInputError(f"{path}:{row.line}: {row.error}")
            if row.name in s:
                raise DiffInputError(
                    f"{path}:{row.line}: {row.name} appears twice on {key}"
                )
            s[row.name] = (row.in_cents or 0, row.out_cents or 0)
    return sessions


@dataclass
class PlayerChange:
    player: str
    old: tuple[int, int] | None  # None = not in that session
    new: tuple[int, int] | None


@dataclass
class Reattribution:
    side: str  # "in" | "out"
    cents: int
    from_player: str
    to_player: str


@dataclass
class SessionChange:
    date: str
    players: list[PlayerChange] = field(default_factory=list)
    reattributed: list[Reattribution] = field(default_factory=list)


@dataclass
class Diff:
    new: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[SessionChange] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        return not (self.new or self.removed or self.changed)


def find_reattributions(old: Session, new: Session) -> list[Reattribution]:
    """Pair, per side, a player's drop with another player's equal rise.
    Exact cents only; largest amounts first, ties by name, so the result is
    deterministic."""
    out: list[Reattribution] = []
    for side_index, side in enumerate(("in", "out")):
        deltas: dict[str, int] = {}
        for name in set(old) | set(new):
            before = old.get(name, (0, 0))[side_index]
            after = new.get(name, (0, 0))[side_index]
            if after != before:
                deltas[name] = after - before
        losers = sorted(
            ((n, -d) for n, d in deltas.items() if d < 0), key=lambda x: (-x[1], x[0])
        )
        gainers = sorted(
            ((n, d) for n, d in deltas.items() if d > 0), key=lambda x: (-x[1], x[0])
        )
        used: set[str] = set()
        for loser, amount in losers:
            for gainer, gained in gainers:
                if gainer not in used and gained == amount:
                    used.add(gainer)
                    out.append(Reattribution(side, amount, loser, gainer))
                    break
    return out


def diff_sessions(old: dict[str, Session], new: dict[str, Session]) -> Diff:
    d = Diff()
    for date in sorted(set(old) | set(new)):
        if date not in old:
            d.new.append(date)
        elif date not in new:
            d.removed.append(date)
        elif old[date] == new[date]:
            d.unchanged.append(date)
        else:
            change = SessionChange(date)
            for name in sorted(set(old[date]) | set(new[date])):
                before, after = old[date].get(name), new[date].get(name)
                if before != after:
                    change.players.append(PlayerChange(name, before, after))
            change.reattributed = find_reattributions(old[date], new[date])
            d.changed.append(change)
    return d


def _io(v: tuple[int, int] | None) -> str:
    return "absent" if v is None else f"in {format_cents(v[0])} / out {format_cents(v[1])}"


def render(d: Diff, old: dict[str, Session], new: dict[str, Session]) -> str:
    lines = [
        f"{len(d.new)} new, {len(d.removed)} removed, {len(d.changed)} changed, "
        f"{len(d.unchanged)} unchanged session(s)"
    ]
    for date in d.new:
        s = new[date]
        lines.append(f"+ {date}: new session, {len(s)} players, "
                     f"{format_cents(sum(v[0] for v in s.values()))} in")
    for date in d.removed:
        s = old[date]
        lines.append(f"- {date}: removed, had {len(s)} players, "
                     f"{format_cents(sum(v[0] for v in s.values()))} in")
    for c in d.changed:
        lines.append(f"~ {c.date}: changed")
        for p in c.players:
            lines.append(f"    {p.player}: {_io(p.old)} -> {_io(p.new)}")
        for r in c.reattributed:
            lines.append(f"    reattributed: {format_cents(r.cents)} {r.side} "
                         f"moved {r.from_player} -> {r.to_player}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="diff two normalised session logs")
    parser.add_argument("old", type=pathlib.Path)
    parser.add_argument("new", type=pathlib.Path)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    try:
        old = load_sessions(args.old)
        new = load_sessions(args.new)
    except (DiffInputError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    d = diff_sessions(old, new)
    if args.json:
        print(json.dumps(asdict(d), indent=2))
    else:
        print(render(d, old, new))
    return 0 if d.identical else 1


if __name__ == "__main__":
    sys.exit(main())
