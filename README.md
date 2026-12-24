# CellPairGuard

CellPairGuard is an offline CLI for small CSV audits where two people must review the **same cells**. Define the scope before either person reviews. The tool checks two separately supplied packets against it, distinguishes a skipped cell from an explicit KEEP, and writes a new CSV only from agreed changes whose original value is still present.

A normal CSV diff tells you what changed. It doesn't tell you whether two people both looked at the cell or whether a missing edit means KEEP. CellPairGuard makes those different states visible. It does not choose a winning edit, validate evidence, authenticate identities, or tell whether reviewers worked independently. Keep the trusted copy of the plan and arrange separate review yourself.

## Try it with invented data

From this directory, in a Python 3.10+ virtual environment, run `python -m pip install .`. There are no runtime dependencies. The output directory needs to support hard links; these examples use the system temporary directory (POSIX shell).

```sh
out=$(mktemp -d)
cellpairguard freeze examples/original.csv examples/scope.json \
    --key site --key asset --output "$out/plan.json"
cellpairguard start "$out/plan.json" --reviewer reviewer-a --output "$out/blank-a.json"
cellpairguard start "$out/plan.json" --reviewer reviewer-b --output "$out/blank-b.json"
```

The fixture includes two filled mixed-review packets for the generated plan. Check them against a current CSV where the note for `north,002` changed outside scope and the quantity for `south,003` changed within scope:

```sh
cellpairguard check examples/current.csv "$out/plan.json" \
    examples/review-a.json examples/review-b.json --output "$out/report.json"
```

The command exits 1 and still writes the report: 6 planned cells, 4 unresolved, 1 eligible update. The unresolved cells are one skipped, one disagreement, one agreed edit with a stale base, and one UNSURE. Two people both voting KEEP for another cell does not turn into an update.

```sh
# Exits 1 and writes no CSV.
cellpairguard apply examples/current.csv "$out/plan.json" \
    examples/review-a.json examples/review-b.json --output "$out/blocked.csv"
# Exits 1 and writes only the eligible edit, preserving the unrelated current note.
cellpairguard apply examples/current.csv "$out/plan.json" \
    examples/review-a.json examples/review-b.json --allow-partial --output "$out/partial.csv"
# Exits 0 and writes a CSV. Every planned cell has agreement and a matching base.
cellpairguard apply examples/original.csv "$out/plan.json" \
    examples/complete-a.json examples/complete-b.json --output "$out/complete.csv"
```

## Review your own table

1. Create a scope JSON array, for example `[{"key":["north","001"],"field":"status"}]`. Each key lists its CSV values in the same order as the repeated `--key` options. Keep the resulting plan unchanged. It contains the exact text originally seen in each planned cell.
2. Run `start` once per reviewer. Give each reviewer the same plan and their own packet. Each adds at most one vote per planned cell to `votes`. Keys and cell values are strings, including `"001"`, `"0"`, or `""`. Use exact case and spacing.
3. Run `check` on the current CSV and reviewed packets. Save the report with `--output` or read it on standard output. Then run `apply` with a new output path. If you pass `--allow-partial`, use `remaining` on the **same current snapshot** for the exact targets that still need review. Do not compute the remaining scope from the partial output: the edits just written there will look stale against the old plan.

Votes for three different cells might look like this:

```json
[
  {"key":["north","001"],"field":"status","verdict":"SET","value":"in service","evidence":"work order 419"},
  {"key":["north","002"],"field":"quantity","verdict":"KEEP"},
  {"key":["west","001"],"field":"status","verdict":"UNSURE","evidence":"record is incomplete"}
]
```

SET needs a nonblank evidence label. Evidence is recorded, not verified. KEEP and UNSURE can include optional evidence. An omitted vote is neither one. Both packets must carry the generated plan ID and have different reviewer labels (case-insensitive). The plan ID detects a mismatch between a plan and packet; it is not a signature. Keep packets and plans private if they contain real data.

| Decision | Meaning |
| --- | --- |
| `NOT_REVIEWED` | At least one packet omits the cell. The report shows each vote separately. |
| `UNSURE` | Both packets have a vote, but at least one is UNSURE. |
| `DISAGREED` | One votes KEEP and the other SET, or proposed SET strings differ. |
| `AGREED_KEEP` | Both explicitly vote KEEP. |
| `AGREED_SET` | Both propose exactly the same new string. |

A separate precondition is `MATCH`, `STALE_VALUE`, or `TARGET_MISSING`. Only `AGREED_SET` plus `MATCH` can change a cell. Two agreeing KEEP votes still need `MATCH` for the report to be complete. Reports omit original and proposed cell values and evidence labels, but contain row keys, column names, and reviewer labels.

## Carry unfinished cells into a new review

Use the same input snapshot, plan and packets you used for `check` or `apply`. This command writes only unresolved row keys and column names to a new file:

```sh
cellpairguard remaining examples/current.csv "$out/plan.json" \
    examples/review-a.json examples/review-b.json --output "$out/remaining.json"
```

It exits 1 and writes the four unresolved targets from the example above. It includes disagreements, omitted or unsure votes, stale values, and targets whose row or column is missing. It never silently drops a missing target. Resolve or restore missing targets before using the scope; otherwise `freeze` refuses it.

Use the saved scope with `freeze` on the next stable snapshot (the partial CSV, if you applied eligible edits) and the same `--key` options. Inspect the new plan and start two blank packets so both reviews use the new snapshot. No votes, evidence, old values, or reviewer labels are copied. If all cells are resolved, `remaining` writes `[]` and exits 0; there is nothing to freeze. Scope files still contain row keys and column names and may be sensitive.

## Exit codes and limits

- **0:** successful `freeze` or `start`; for `check`, `apply`, and `remaining`, all planned cells are resolved against the current CSV.
- **1:** unresolved cells. `check` emits the report, `remaining` writes the unresolved scope, and `apply` writes nothing unless `--allow-partial` was passed.
- **2:** invalid inputs, usage, or an I/O failure; input files and pre-existing outputs are not edited. A failed stream cannot promise a complete report on standard output. Prefer `--output` for a saved report.

Only UTF-8, comma-separated CSV with a header is supported. Header names must be unique and every row must have the same width and a unique nonempty key. You cannot edit key columns. The program loads the CSV and packets into memory. It preserves current column and row order and unscoped cell text, not the original BOM, quoting, line endings or exact bytes. It never executes spreadsheet formulas or changes their text. Don't open untrusted CSV output in a spreadsheet that treats cell content as executable formulas. File output is a new, fully written file on a hard-link-capable filesystem. Existing paths are never replaced. No whole-file or concurrent-writer guarantee is made about the input: use a stable current CSV snapshot, and use the separate output rather than asking reviewers to edit a live file in place.
