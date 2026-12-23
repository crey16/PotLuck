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
| 0016 | games-grants | Narrow anon/authenticated grants on the 0010/0011 games tables | written |
| 0017 | — | spare | unclaimed |
| 0018 | — | spare | unclaimed |
| 0019 | — | spare | unclaimed |

To claim a spare number, edit this file in the claiming issue's PR and name
the issue as owner.

## Rules

- **Every reserved migration must be independent of the others and
  applicable in any order.** 0011–0019 may depend on 0001–0008 and 0010
  (not 0009, see below) and nothing later: none may reference a table, column, function, policy or publication
  that another reserved migration creates. The features merge in whatever
  order they finish, and production gets migrations in that order, not in
  number order.
- Each migration runs in its own transaction and must be idempotent where
  practical (`if not exists`, `create or replace`), so re-running one after a
  partial apply is safe.
- **Expand first, constrain after.** A `NOT NULL` or `CHECK` over a column
  the feature's own code populates must not be applied before that code is
  deployed — see 0009 below.

## Not yet applied to production

**`0009_m87c_completion_kind_constraint.sql` is written but NOT applied to
production.** It must run after the M8.7C code is deployed, and it refuses to
run while any completed hand is missing its `completion_kind`. 0001–0008 and
0010–0015 are applied. Do not assume the numbers below 0011 are a contiguous,
fully-applied prefix.
