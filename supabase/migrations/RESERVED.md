# Reserved migration numbers

Migration numbers are claimed here before the SQL exists, so issues that are
built in parallel never pick the same number. Reserved by the foundation
issue (#2). When an issue lands its migration, it adds the `.sql` file under
the reserved number and marks the row below as written.

| Number | Owner | Purpose | Status |
|---|---|---|---|
| 0011 | #11 | Home game payment links | applied 2026-12-23 |
| 0012 | #12 | Home game ledger disputes | applied 2026-12-23 |
| 0013 | #13 | Home game tournaments | applied 2026-12-23 |
| 0014 | #14 | Home game player self-entry | applied 2026-12-23 |
| 0015 | #15 | Live-session realtime publication | applied 2026-12-23 |
| 0016 | games-grants | Narrow anon/authenticated grants on the 0010/0011 games tables | applied by 2026-12-23 |
| 0017 | #57 | Coach explanation cache (coach_explanations) | written; local only; NOT applied to production |
| 0018 | — | spare | unclaimed |
| 0019 | — | spare | unclaimed |

To claim a spare number, edit this file in the claiming issue's PR and name
the issue as owner.

## Rules

- **Every reserved migration must be independent of the others and
  applicable in any order.** 0011–0019 may depend on 0001–0010 and
  nothing later: none may reference a table, column, function, policy or publication
  that another reserved migration creates. The features merge in whatever
  order they finish, and production gets migrations in that order, not in
  number order.
- Each migration runs in its own transaction and must be idempotent where
  practical (`if not exists`, `create or replace`), so re-running one after a
  partial apply is safe.
- **Expand first, constrain after.** A `NOT NULL` or `CHECK` over a column
  the feature's own code populates must not be applied before that code is
  deployed — see the 0009 history below.

## Production state

**0001–0016 are all applied to production**, so the numbers below 0017 are
now a contiguous, fully-applied prefix.

The last gap was `0009_m87c_completion_kind_constraint.sql`, applied on
2026-12-23. It adds "a completed hand must carry a `completion_kind`" and
refuses to run while any completed hand is missing one, so the 9 legacy
hands that predated M8.7C were backfilled as `'terminal'` first, then the
constraint went on.

The lesson it carries is the expand-first/constrain-after rule above: 0009
was written alongside the M8.7C code that populates the column but could
not run until that code was deployed, or every hand finished in the gap
would have been rejected. The hazard is invisible in testing, because the
tests run the new code. Any future migration that adds a `NOT NULL` or
`CHECK` over a column its own code fills must ship in two steps the same
way, and should refuse to run (as 0009 does) while old rows still violate
it.
