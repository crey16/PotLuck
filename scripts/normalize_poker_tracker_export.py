"""Normalise a raw CSV export of Poker_Tracker's Session Log tab into the
flat file scripts/import_poker_tracker.py reads.

    .venv/bin/python scripts/normalize_poker_tracker_export.py \
        scripts/data/poker_tracker_export_raw.csv [--out PATH]

The raw export is the sheet's own shape: repeating date blocks (DATE row,
NAMES header, one row per roster name, TOTAL row). This script:
- keeps only rows where the player actually played (a blank row is a
  night off, not a $0 result);
- converts dollars to integer cents by string manipulation, never floats;
- normalises both date formats the sheet uses (7/23/2026 and 8/2/26);
- re-checks every block's TOTAL row against its own rows, and that each
  session balances — the sheet's deliberate grand-total check, re-run;
- skips trailing empty template blocks (no DATE, no rows, $0 totals).

It REFUSES (writes nothing) on anything the importer or the API would
refuse: a block with real rows but a blank or unparseable DATE, a block
with no TOTAL row, a TOTAL that disagrees with its rows, an unbalanced
block, a duplicate player in one block, a negative or unparseable amount,
or two blocks with the same date. An earlier version silently dropped the
rows of a blank-date block — `import_poker_tracker.py --report` shows every
such problem at once, per block.

The parsing and the per-block checks live here so the normaliser, the
report and the importer can never disagree about what a block contains.

Only Session Log facts cross over; every derived tab is recomputed by the
app (docs/19 — the sheet's ROI tab has a live formula bug).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import pathlib
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

OUT = pathlib.Path(__file__).resolve().parent / "data" / "poker_tracker_session_log.csv"

NORMALIZED_HEADER = ["date", "player", "paid_in_cents", "paid_out_cents"]

ERROR = "error"  # the importer / API would refuse this
WARNING = "warning"  # worth a look, nothing refuses it
INFO = "info"


# ---------------------------------------------------------------------
# Value parsing (pure)
# ---------------------------------------------------------------------


def money_to_cents(text: str) -> int:
    """'$1,226.00' -> 122600, with no float anywhere."""
    cleaned = text.strip().replace("$", "").replace(",", "")
    negative = cleaned.startswith("-")
    if negative:
        cleaned = cleaned[1:]
    match = re.fullmatch(r"(\d+)(?:\.(\d{1,2}))?", cleaned)
    if not match:
        raise ValueError(f"unparseable amount: {text!r}")
    cents = int(match.group(1)) * 100 + int((match.group(2) or "0").ljust(2, "0"))
    return -cents if negative else cents


def normalise_date(text: str) -> str:
    """'7/23/2026' or '8/2/26' -> ISO. Raises ValueError on anything that is
    not a real calendar date in one of those two shapes."""
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", text.strip())
    if not match:
        raise ValueError(f"unparseable date: {text!r}")
    month, day, year = match.groups()
    if len(year) == 2:
        year = f"20{year}"
    return dt.date(int(year), int(month), int(day)).isoformat()


def format_cents(cents: int, signed: bool = False) -> str:
    sign = "-" if cents < 0 else ("+" if signed and cents > 0 else "")
    return f"{sign}${abs(cents) / 100:,.2f}"


# ---------------------------------------------------------------------
# Block model
# ---------------------------------------------------------------------


@dataclass
class Row:
    line: int  # 1-based line in the source file
    name: str  # sheet name, stripped and upper-cased (never fuzzed)
    in_text: str
    out_text: str
    in_cents: int | None = None  # None = unparseable
    out_cents: int | None = None
    error: str | None = None


@dataclass
class Block:
    index: int  # 1-based block number in the file
    line: int  # line of the DATE row (or of the first row, if none)
    source: str  # "raw" | "normalized"
    date_text: str = ""
    date: str | None = None  # ISO, when parseable
    date_error: str | None = None
    has_date_row: bool = True
    rows: list[Row] = field(default_factory=list)
    total_line: int | None = None
    total_in_text: str = ""
    total_out_text: str = ""

    @property
    def label(self) -> str:
        if self.date:
            return self.date
        if self.date_text:
            return f"?{self.date_text}"
        return "(blank)"

    def sums(self) -> tuple[int, int]:
        total_in = sum(r.in_cents or 0 for r in self.rows)
        total_out = sum(r.out_cents or 0 for r in self.rows)
        return total_in, total_out


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    player: str | None = None
    cents: int | None = None
    line: int | None = None


def _parse_date(block: Block, text: str) -> None:
    block.date_text = text.strip()
    if not block.date_text:
        return
    try:
        block.date = normalise_date(block.date_text)
    except ValueError as exc:
        block.date_error = str(exc)


def _parse_amounts(row: Row) -> None:
    problems = []
    for side in ("in", "out"):
        text = getattr(row, f"{side}_text")
        try:
            setattr(row, f"{side}_cents", money_to_cents(text or "$0.00"))
        except ValueError:
            problems.append(f"{side} {text!r}")
    if problems:
        row.error = "unparseable amount: " + ", ".join(problems)


def parse_raw_export(rows: list[list[str]]) -> list[Block]:
    """The sheet's repeating DATE/NAMES/rows/TOTAL blocks, with every row
    kept (blank-date blocks included) so the checks can see them."""
    blocks: list[Block] = []
    current: Block | None = None

    def open_block(line: int, has_date_row: bool) -> Block:
        block = Block(
            index=len(blocks) + 1, line=line, source="raw", has_date_row=has_date_row
        )
        blocks.append(block)
        return block

    for i, raw in enumerate(rows):
        line = i + 1
        cells = [c.strip() for c in raw] + [""] * 4
        label = cells[0].upper()
        if label == "DATE":
            current = open_block(line, has_date_row=True)
            _parse_date(current, cells[1])
            continue
        if label == "NAMES":
            if current is None:
                # A header with no DATE row above it: the block exists, its
                # date does not. Surface it rather than drop its rows.
                current = open_block(line, has_date_row=False)
            continue
        if label == "TOTAL":
            if current is None:
                if not any(cells[1:3]) or all(
                    _is_zero(c) for c in cells[1:3] if c
                ):
                    continue  # stray $0 TOTAL: template residue
                current = open_block(line, has_date_row=False)
            current.total_line = line
            current.total_in_text = cells[1]
            current.total_out_text = cells[2]
            current = None
            continue
        if not cells[1] and not cells[2]:
            continue  # a night off, a spacer, or the sheet's title/notes
        if current is None:
            # Money outside any block: it belongs to no date.
            current = open_block(line, has_date_row=False)
        row = Row(line=line, name=label, in_text=cells[1], out_text=cells[2])
        _parse_amounts(row)
        current.rows.append(row)

    return blocks


def _is_zero(text: str) -> bool:
    try:
        return money_to_cents(text) == 0
    except ValueError:
        return False


def parse_normalized(rows: list[dict[str, str]]) -> list[Block]:
    """The flat date,player,paid_in_cents,paid_out_cents file, grouped into
    one block per distinct date string (in first-seen order)."""
    by_date: dict[str, Block] = {}
    blocks: list[Block] = []
    for i, record in enumerate(rows):
        line = i + 2  # header is line 1
        date_text = (record.get("date") or "").strip()
        block = by_date.get(date_text)
        if block is None:
            block = Block(index=len(blocks) + 1, line=line, source="normalized")
            block.date_text = date_text
            if date_text:
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
                    try:
                        block.date = dt.date.fromisoformat(date_text).isoformat()
                    except ValueError as exc:
                        block.date_error = str(exc)
                else:
                    block.date_error = f"unparseable date: {date_text!r}"
            by_date[date_text] = block
            blocks.append(block)
        row = Row(
            line=line,
            name=(record.get("player") or "").strip().upper(),
            in_text=(record.get("paid_in_cents") or "").strip(),
            out_text=(record.get("paid_out_cents") or "").strip(),
        )
        problems = []
        for side in ("in", "out"):
            text = getattr(row, f"{side}_text")
            if re.fullmatch(r"-?\d+", text):
                setattr(row, f"{side}_cents", int(text))
            else:
                problems.append(f"{side} {text!r}")
        if problems:
            row.error = "unparseable amount: " + ", ".join(problems)
        block.rows.append(row)
    return blocks


def read_csv_rows(path: pathlib.Path) -> list[list[str]]:
    with path.open(newline="") as f:
        return list(csv.reader(f))


def load_blocks(path: pathlib.Path) -> list[Block]:
    """Either file shape, detected by its header row."""
    rows = read_csv_rows(path)
    if rows and [c.strip().lower() for c in rows[0]] == NORMALIZED_HEADER:
        records = [dict(zip(NORMALIZED_HEADER, r)) for r in rows[1:] if any(r)]
        return parse_normalized(records)
    return parse_raw_export(rows)


# ---------------------------------------------------------------------
# Checks (pure)
# ---------------------------------------------------------------------


def is_empty_template(block: Block) -> bool:
    """The sheet keeps blank blocks below the last night, ready to fill in."""
    if block.rows or block.date_text:
        return False
    if block.total_line is None:
        return True
    return all(_is_zero(t) or not t for t in (block.total_in_text, block.total_out_text))


def check_block(block: Block, known_players: set[str] | None = None) -> list[Issue]:
    if is_empty_template(block):
        return [Issue(INFO, "empty_template", "empty template block (skipped)")]

    issues: list[Issue] = []
    n = len(block.rows)

    if not block.has_date_row:
        issues.append(
            Issue(
                ERROR,
                "blank_date",
                f"no DATE row above this block — its {n} row(s) belong to no session",
                line=block.line,
            )
        )
    elif not block.date_text:
        issues.append(
            Issue(
                ERROR,
                "blank_date",
                f"DATE is blank — its {n} row(s) cannot become a session",
                line=block.line,
            )
        )
    elif block.date_error:
        issues.append(Issue(ERROR, "bad_date", block.date_error, line=block.line))

    if not block.rows:
        issues.append(
            Issue(WARNING, "empty_block", "dated block with no players (no session)")
        )

    counts = Counter(r.name for r in block.rows)
    reported_dupes: set[str] = set()
    for row in block.rows:
        if not row.name:
            issues.append(
                Issue(ERROR, "bad_player", "amounts on a row with no name", line=row.line)
            )
        if row.error:
            issues.append(
                Issue(ERROR, "bad_amount", row.error, player=row.name, line=row.line)
            )
            continue
        assert row.in_cents is not None and row.out_cents is not None
        if row.in_cents < 0 or row.out_cents < 0:
            issues.append(
                Issue(
                    ERROR,
                    "negative_amount",
                    f"negative amount (in {format_cents(row.in_cents)}, "
                    f"out {format_cents(row.out_cents)})",
                    player=row.name,
                    cents=min(row.in_cents, row.out_cents),
                    line=row.line,
                )
            )
        elif row.in_cents == 0 and row.out_cents > 0:
            issues.append(
                Issue(
                    WARNING,
                    "out_without_in",
                    f"cashed out {format_cents(row.out_cents)} with no buy-in",
                    player=row.name,
                    line=row.line,
                )
            )
        if row.name and counts[row.name] > 1 and row.name not in reported_dupes:
            reported_dupes.add(row.name)
            same = [r for r in block.rows if r.name == row.name]
            identical = len({(r.in_text, r.out_text) for r in same}) == 1
            what = "identical row repeated" if identical else "player appears"
            issues.append(
                Issue(
                    ERROR,
                    "duplicate",
                    f"{what} {counts[row.name]} times "
                    f"(lines {', '.join(str(r.line) for r in same)})",
                    player=row.name,
                    line=row.line,
                )
            )

    total_in, total_out = block.sums()

    if block.source == "raw":
        if block.total_line is None:
            issues.append(
                Issue(ERROR, "missing_total", "block has no TOTAL row", line=block.line)
            )
        else:
            try:
                sheet_in = money_to_cents(block.total_in_text or "$0.00")
                sheet_out = money_to_cents(block.total_out_text or "$0.00")
            except ValueError:
                issues.append(
                    Issue(
                        ERROR,
                        "bad_amount",
                        "unparseable TOTAL row",
                        line=block.total_line,
                    )
                )
            else:
                if (sheet_in, sheet_out) != (total_in, total_out):
                    issues.append(
                        Issue(
                            ERROR,
                            "total_mismatch",
                            f"rows sum to in {format_cents(total_in)} / out "
                            f"{format_cents(total_out)} but TOTAL says in "
                            f"{format_cents(sheet_in)} / out {format_cents(sheet_out)}",
                            line=block.total_line,
                        )
                    )

    # Same sign as api.games.ledger_balance: total in minus total out.
    balance = total_in - total_out
    if balance != 0:
        side = "more paid in than out" if balance > 0 else "more paid out than in"
        issues.append(
            Issue(
                ERROR,
                "unbalanced",
                f"in {format_cents(total_in)} vs out {format_cents(total_out)}: "
                f"off by {format_cents(balance, signed=True)} ({side})",
                cents=balance,
            )
        )

    if known_players is not None:
        for name in sorted({r.name for r in block.rows if r.name}):
            if name not in known_players:
                issues.append(
                    Issue(WARNING, "unknown_player", "not in the roster", player=name)
                )

    return issues


def check_blocks(
    blocks: list[Block], known_players: set[str] | None = None
) -> list[tuple[Block, list[Issue]]]:
    results = []
    seen_dates: dict[str, int] = {}
    for block in blocks:
        issues = check_block(block, known_players)
        if block.date:
            if block.date in seen_dates:
                issues.append(
                    Issue(
                        ERROR,
                        "duplicate_date",
                        f"same date as block {seen_dates[block.date]} — the importer "
                        "would merge the two nights",
                        line=block.line,
                    )
                )
            else:
                seen_dates[block.date] = block.index
        results.append((block, issues))
    return results


def has_errors(results: Iterable[tuple[Block, list[Issue]]]) -> bool:
    return any(i.severity == ERROR for _, issues in results for i in issues)


def normalise(blocks: list[Block]) -> list[tuple[str, str, int, int]]:
    """Normalized rows for clean blocks. Call only when check_blocks found no
    errors: this does not re-validate."""
    out: list[tuple[str, str, int, int]] = []
    for block in blocks:
        if is_empty_template(block):
            continue
        assert block.date is not None
        for row in block.rows:
            assert row.in_cents is not None and row.out_cents is not None
            out.append((block.date, row.name, row.in_cents, row.out_cents))
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("raw", type=pathlib.Path, help="raw Session Log export csv")
    parser.add_argument("--out", type=pathlib.Path, default=OUT)
    args = parser.parse_args(argv)

    blocks = parse_raw_export(read_csv_rows(args.raw))
    results = check_blocks(blocks)
    if has_errors(results):
        for block, issues in results:
            for issue in issues:
                if issue.severity == ERROR:
                    who = f" {issue.player}:" if issue.player else ""
                    print(
                        f"block {block.index} ({block.label}, line {block.line}):"
                        f"{who} {issue.message}",
                        file=sys.stderr,
                    )
        sys.exit(
            "refusing to normalise — nothing written. "
            "Run `scripts/import_poker_tracker.py --report <export>` for the full picture."
        )

    out_rows = normalise(blocks)
    sessions = sum(1 for b in blocks if not is_empty_template(b) and b.rows)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(NORMALIZED_HEADER)
        writer.writerows(out_rows)

    players = sorted({r[1] for r in out_rows})
    grand = sum(r[2] for r in out_rows)
    print(
        f"{sessions} sessions, {len(players)} players, {len(out_rows)} "
        f"appearances, ${grand / 100:,.2f} through the books -> {args.out}"
    )


if __name__ == "__main__":
    main()
