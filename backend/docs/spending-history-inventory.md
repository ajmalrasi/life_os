# Spending history: source inventory

This is the first implementation step in `spending-history-plan.md`. It lists
candidate emails and inspects statement subjects, senders and attachment
metadata. It does not extract PDF transactions, calculate spending, write to SQL,
change live sync cursors, or re-enable savings statements in normal sync.

## Run

Use the configured LifeOS runtime with existing read-only Gmail credentials.
From the repository root:

```sh
PYTHONPATH=backend python backend/scripts/inventory_spending_history.py \
  --account primary@example.com \
  --since 2022-09-01 --through 2026-10-30 \
  --output-dir /absolute/private/directory/outside-the-repository
```

Replace the example with the primary mailbox only. Use a fresh output directory for a new scope. The command rejects output inside the
repository. Run it against a private output directory: files contain financial
mail subjects, attachment filenames, mailbox addresses and message identifiers.
Output files use mode 0600 and the output directory uses mode 0700.

The command captures a fixed source-fetch snapshot on first run. Monthly searches
use IST boundaries and complete every Gmail page. Re-running the same command
resumes unfinished pages and failed message inspections; completed pages are not
fetched again. Use a new output directory for a different scope or snapshot.
The process uses up to four independent read requests at a time, with a separate
checkpoint per partition/message. Search starts are paced at least three seconds
apart per mailbox: gog also reads message metadata for a search page, so a
100-result page costs more Gmail quota than a single request. Quota responses
apply a shared 60-second mailbox cooldown and up to three attempts at the same
page/read. Persistent failures remain incomplete. `--search-interval` and
`--message-interval` adjust the pacing. Keep one process per output directory. No historical job is attached to normal
Sync everything.

`--statements-only` omits broad bank-mail discovery. `--report-only` regenerates
reports from saved checkpoints without contacting Gmail. Search or inspection
failures produce an incomplete report and a nonzero exit status.

## Outputs and interpretation

| File | Meaning |
|---|---|
| `scope.json` | Frozen date/account/query scope and fetch snapshot |
| `pages/*.json` | Atomically checkpointed search pages, metadata, next token and failures |
| `sources/*.json` | Statement message metadata or an explicit inspection failure |
| `inventory.json` | Combined machine-readable report, limitations and candidate coverage |
| `sources.csv` | Source-level listing with private Gmail links, partial suffixes and unknown periods |
| `coverage.csv` | Month-by-month evidence declarations per candidate instrument/mailbox |
| `report.md` | Readable inventory summary |

`period_source_declared` means an email subject/filename declares an overlapping
period. It does not prove the document contains every transaction in that month.
`cycle_source_declared` is card-cycle evidence, not full calendar-month coverage.
`no_source_found_in_observed_span` means no declaration was located between the
earliest/latest declarations. `activity_unknown` does not establish whether the
account existed in that month. `search_incomplete` identifies unfinished queries.

Every coverage row remains `verified=false`. Attachment metadata is not proof
that an attachment downloads, unlocks or parses. Link-only or body-only statements
remain explicit. Counts include duplicate/resend emails and overlapping annual
statements. Bank-mail candidates include marketing, OTP and service notices;
their counts are not transaction counts. Unknown statement issuers/layouts remain
visible for further discovery.

Queries use Gmail's normal search scope (Spam and Trash excluded). Deleted or
unavailable email is not recoverable through this inventory. Changing a saved
query requires a new scope directory rather than reusing old page tokens.

Original PDF archiving, SQL staging, independent source review and accounting
validation belong to the next implementation steps. Preserve current Money
records and user decisions throughout those steps.
