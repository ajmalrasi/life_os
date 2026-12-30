# Audited spending history from September 2022

Created: 2026-10-30. Status: source inventory and pilot evidence archive complete;
card and bank/UPI candidates staged. Bank rows have an agent visual source
comparison. Card row review, economic reconciliation and publication remain pending.

## Current scope

Use only the primary mailbox for new searches, parsing, matching and reporting.
The two-mailbox inventory below records the original pilot. Its counts include
out-of-scope sources. For the current monthly overview, use the email import
workflow in [the monthly import guide](spending-history-month-import.md).
The PDF review stages below describe the original audit plan and are optional
for that overview.

## Pilot progress (2026-10-30)

The 32 selected messages and 30 original attachments are archived. All 26 PDFs
unlocked, with text/coordinates across 81 pages. A private SQLite artifact holds
377 card candidates from 16 statements, including 299 within the pilot date
window. Eleven statements pass automated controls; five require follow-up.
Seven bank PDFs add 121 candidates, including 104 explicitly labelled UPI.
Five pass automated balance controls; two retain source gaps/inconsistencies.
All 121 were compared to nine rendered transaction pages, with a hash-bound
review record. Financial approval remains pending for all candidates; no
transactions were added to production.
See `spending-history-pilot.md` for evidence paths, parser changes, source gaps,
validation and the exact remaining acceptance work.

## Implementation progress (2026-10-30)

- Completed the 200 configured monthly searches across two mailboxes for
  2022-09-01 through 2026-10-30 (fixed source snapshot, with full pagination).
- Inventoried 13,328 distinct candidate emails and inspected metadata for 770
  statement candidates. No search or metadata-inspection failures remain.
- Located 311 card-statement emails from HDFC/ICICI/Axis/SBI and 230 bank-statement
  emails. These are email counts, including possible resends/overlap, not verified
  unique documents or transactions. Other candidates include Pay Later, wallet,
  loan and unclassified statements/notices.
- Identified 32 pilot candidate emails: 16 card, 12 bank, three Pay Later and one
  wallet. Selection includes adjoining December card-cycle declarations for the
  November transaction boundary. Missing periods/identities and link-only sources
  still require document inspection.
- Private reports/checkpoints live on the Jetson under
  `/home/ajmalrasi/lifeos-maintenance/spending-history/2026-10-30-inventory/data`.
  Report copies live outside this repository under
  `/Users/ajmalrasi/lifeos-private/spending-history/2026-10-30-inventory`.
- No production SQL changes, transaction imports, model calls, live API rebuilds
  or savings-parser registry changes were made. Every coverage row remains
  unverified. The pilot archive/card-staging work described above followed this
  inventory; bank/UPI parsing and visual source comparison have now followed.
  Card review, remaining source recovery and economic reconciliation remain open.

See `spending-history-inventory.md` for the command, files, limitations and retry
behavior. The phased implementation below remains the acceptance contract.

## Outcome and scope

Build a traceable spending history for transactions dated on or after
**2022-09-01**, using the primary Gmail account. Each run records an
explicit end date and source-fetch cutoff. Produce credit-card, bank-account UPI,
and combined spending views, with visible coverage gaps and audit results.

Extend the existing FastAPI/PostgreSQL backend with a dedicated history-import
module. Reuse mail access, PDF extraction, parser interfaces and accounting
helpers. Store source evidence and candidate rows separately before publishing
any historical spending. Current Money totals and manual edits remain intact
during the pilot and backfill validation.

This plan covers source inventory, extraction, audit and a later integration.
Charts and spending-pattern interpretations come after the data passes its checks.
Cash purchases without evidence cannot be reconstructed from email.

## Evidence already established

- September 2022 card statements exist for HDFC Millennia, Flipkart Axis,
  ICICI Amazon Pay and ICICI HPCL.
- September HDFC, Axis and ICICI HPCL sample PDFs downloaded and unlocked.
  Existing parsers produced 24 Axis and 26 ICICI HPCL entries. Those counts
  demonstrate extraction, not an independent accuracy certification.
- The September HDFC PDF is readable, but the current parser returns zero
  entries and no statement date. Its older layout needs explicit support.
- A September 2022 ICICI savings statement unlocked and contains UPI entries.
  HDFC and Axis UPI alerts also exist in September 2022.
- Later mail includes additional cards, monthly bank statements, longer-period
  statements, receipts and Paytm wallet records. The full per-period inventory
  is still outstanding; the earlier roughly 300 card-statement emails are a
  discovery count, not a completeness measure.
- An Axis savings statement failed with stored password candidates. Some HDFC
  account emails link to a statement rather than attaching a PDF. Neither case
  should be silently recorded as successfully extracted.

## Reuse and required changes

| Component | Reuse | Required work |
|---|---|---|
| `app/mail/gmail_provider.py`, `app/mail/factory.py` | Existing authorized read-only Gmail access and downloads | Exhaust pagination; include account identity in source keys; support bounded date partitions |
| `app/services/pdf_unlock.py` | Password candidates, decryption and text extraction | Missing password configurations; retain source/page evidence; expose failure reasons |
| `app/services/statement_parsers/` | Four card parsers and shared types | Historical layout versions, header/row checks, balances, transaction versus posting dates and currency evidence |
| `app/services/expense_parsers/` | Known alert parsers and structured model extraction | Historical sender domains/templates, source-backed fields, explicit retry/unresolved outcomes |
| `app/services/raw_email_pipeline.py` | Separate fetch/process stages and resumability concept | Durable jobs, attachment archive, parser versions and independent audit state |
| Inactive `statement_parsers/bank_accounts.py` | Extraction starting points | Audit opening balances/first rows, columns and wrapped descriptions before reuse |
| Account normalization, categorisation, refunds and repayments | Existing identities and accounting rules | Historical identities and evidence links; preserve user decisions |
| Statement/transaction repositories and query services | SQL conventions, decimal amounts, reporting foundations | Separate history tables and a reviewed integration path |

Important existing boundaries:

- Current statement searches use modern sender domains and a 40-email-per-bank
  cap. The Gmail provider does not currently loop through next-page tokens.
- Current raw-email bank domains omit historical `.com`/`.net` senders and
  other bank-account sources. Discovery must cover observed old and new senders.
- Ordinary card-statement detail rows intentionally do not count as Money spend.
  Savings-statement collection is intentionally disabled in normal sync. Keep
  those live paths intact; use a separate explicit history-import path.
- `ExpenseRepository.statement_txn_exists` matches only date and amount. Do not
  use it to reconcile historical observations across accounts.
- Existing savings parsers need independent review: the balance-delta parser can
  consume the first transaction as its starting balance when no opening row was
  recognized. A readable PDF is not enough to approve this parser.

## Stage 1: source inventory and durable evidence

1. Inventory the primary mailbox by bank, instrument, period and source type. Include
   observed historical sender addresses, attachments and statement-link emails.
   Expand discovery for banks/cards found during inventory.
2. Fetch in bounded date partitions with complete pagination. Persist progress
   only after each fetched batch is durable. Errors/auth failures are distinct
   from an empty search. Retries and restarts must not skip a page.
3. Read statement periods and transaction dates separately from email arrival.
   September statements contain August activity; October statements contain
   September activity. Include later-issued sources needed to cover the end
   boundary, and mark an unbilled recent interval provisional.
4. Map cards/accounts to stable instrument IDs with dated label/suffix aliases.
   Do not assume that all eight current cards existed in 2022, or that a short
   suffix proves two instruments are the same. Opening/closure periods require
   evidence; unknown periods remain unknown.
5. Archive original attachments and relevant message bodies privately outside
   Git, with checksums and mailbox/message/attachment identifiers. Store page
   text and row coordinates or an equivalent page/line locator. Keep passwords
   in existing private configuration and out of logs/reports.

**Deliverable:** coverage matrix with found, missing, inaccessible, unknown and
not-applicable intervals. Separate source-period coverage from transaction-row
counts. A missing statement is never evidence of zero spending.

## Stage 2: extraction into staging

Use proposed tables or equivalent models for:

- `history_import_runs`: fixed scope, stage, progress, lease, failures and versions.
- `history_instruments`: account/card identity, aliases and evidenced active dates.
- `history_sources`: archive references, checksums, periods, layout and status.
- `history_observations`: each extracted row with source position, raw wording,
  dates, currency, amount, direction, references and parser version.
- `history_transactions` and observation links: one economic transaction backed
  by one or more observations; no direct insertion into live Money in the pilot.
- `history_audit_checks` and `history_review_decisions`: expectations, actual
  values, differences, evidence, reviewer/method, decisions and superseded runs.

Prefer exact bank/layout parsers for arithmetic fields. Use model assistance for
unfamiliar descriptions or candidate extraction with source quotes/locations;
validate those fields independently. A model outage, malformed response or
unrecognized layout stays retryable/unresolved, never successful non-transaction.

Preserve original and normalized descriptions. Use decimal amounts and explicit
currencies; retain original foreign amount and settled INR separately. Preserve
transaction date and posting date when both exist. Missing time stays unknown;
email arrival may be stored separately as an arrival/proxy time.

Reprocessing creates a versioned candidate result and supersedes approved output
only after validation. Never delete manual refund/repayment/category decisions
or their underlying source rows during a rebuild.

## Stage 3: automated audit and reconciliation

| Audit | Required behavior |
|---|---|
| Extraction | Identify all transaction sections/pages, row counts and unparsed candidate rows; distinguish purchases, payments, credits, fees and headers |
| Bank arithmetic | Validate opening balance + credits - debits = closing balance; check each running balance when available, including the first transaction |
| Card arithmetic | Reconcile the statement's printed previous balance, charges, payments, credits and adjustments to its closing amount using that layout's actual fields |
| Independent totals | Compare parsed debit/credit counts and subtotals against separately extracted printed controls when available |
| Continuity | Check adjacent statement periods and balance continuity; record legitimate gaps/changes explicitly |
| Provenance | Every counted transaction links to source observations, document location and extraction version |
| Matching | References plus instrument, direction, currency and amount provide strong matches; weaker date/merchant matches require uniqueness and recorded reasoning |
| Accounting classification | Separate purchases, repayments, self-transfers, merchant refunds, cash withdrawals, fees/interest, investments and EMI flows |

Do not manufacture an adjustment to make a balance reconcile. The current
statement display's residual bucket is not evidence of extraction completeness.
Default arithmetic difference must be zero at the source currency's precision;
any printed rounding exception needs documented evidence and its own check.
When control totals are absent, report that the arithmetic check is unavailable.

Reconcile observations one-to-one. Two identical purchases on the same day can
both be real; date/amount/merchant equality alone must not collapse them. Overlap
between annual and monthly bank statements must also preserve transaction
multiplicity. Ambiguous matches remain unresolved and outside verified totals.

Store funding instrument and payment rail independently. RuPay-card UPI appears
in card and UPI breakdowns, but once in combined spending. Card-bill payments and
self-transfers are cash movements, not additional purchases. Purchase-basis and
EMI/cash-flow reporting must be separate so principal is not counted twice.
Merchant receipts enrich matched payments rather than automatically adding spend.

## Stage 4: independent source review and pilot acceptance

Pilot transaction window: **2022-09-01 through 2022-11-30**. Fetch adjoining
statements where needed. Also sample all newer card products and distinct
historical layout versions discovered in Stage 1.

Independently inspect every transaction row in the pilot source documents,
against rendered original pages. Record expected dates, amounts, directions,
descriptions, row counts and printed controls independently of the parser output.
Preserve a private corpus and use sanitized fixtures in repository tests. A
second model can flag issues but cannot be the sole independent auditor.

Pilot exit criteria:

- Every source has an explicit outcome; no silently skipped pages or rows.
- Every pilot row agrees with the independent source review on amount, currency,
  direction and date. Description fidelity and instrument identity are checked.
- All available arithmetic controls reconcile; unavailable controls are labeled.
- Missing/inaccessible sources and uncertain matches remain visible. A scope
  with material gaps is not described as complete or included in a verified total.
- Duplicate-source, repeated-purchase, refund, transfer, card repayment, EMI and
  FX examples produce the expected economic transactions and totals.
- Retry, restart and parser-version reruns create no extra economic transactions.
- Normal Money records, manual decisions and incremental-sync cursors are intact.

**Deliverable:** reviewable pilot report showing original source locations,
extracted rows, expected/actual totals, differences and unresolved issues. Record
how each issue was corrected; rerun affected checks before accepting the pilot.

## Stage 5: full backfill and publication

After pilot acceptance, process the inventory in small restartable batches using
the same versioned checks. Respect existing mail-job coordination and shared
model admission control; persist busy/outage retries and yield to interactive
work. A process restart must resume from SQL, not in-memory task state.

Run automated checks on every source. Review every exception and every new
layout, plus at least one source per evidenced active instrument/year and a
reproducible random sample of remaining sources. Record sample selection and
review results. Any discovered extraction error triggers a parser fix and
re-audit of the affected layout/version, not just a patch to that one row.

Report extraction status, arithmetic status, independent-review status and
coverage separately. A balanced source is not automatically independently
reviewed. Show verified and provisional totals separately, source-backed
coverage intervals, and the value/count of known unresolved rows. Unknown
missing spend cannot be assigned an estimated amount or a misleading coverage
percentage. Sampling supports measured assurance, not a claim of 100% accuracy.

Compare accepted historical output with current Money over overlapping periods.
Produce an explainable difference report before implementing integration. Preserve
the current live accounting boundary until the canonical publication path is
tested, including manual edits, refunds, repayments, currency and EMI behavior.
Publish through a versioned, reversible selection of accepted runs; retain the
prior accepted version and source evidence for correction and rollback.

## Implementation order and validation

1. Inventory command/report, historical sender catalog and pagination support.
2. Evidence archive, staging schema, durable run/lease and failure handling.
3. Old HDFC parser plus other layout changes revealed by the corpus.
4. Per-document accounting checks and source-review report.
5. Observation matching, accounting classification and audited pilot report.
6. Full backfill, coverage reporting and overlap comparison.
7. Historical reporting/integration after the preceding checks pass.

Add meaningful tests for real layout failures, Sep 1 IST/date boundaries,
pagination/restart behavior, missing passwords, zero-row false success, missing
opening balances, repeated identical purchases and overlapping sources. Test
reparse preservation of user decisions and live-sync cursors. Run focused tests
then the applicable backend suite; verify new SQL migrations on isolated
PostgreSQL because SQLite does not exercise production migration behavior.

Use numbered idempotent migrations under `backend/migrations/` for changes to
existing tables. Never overwrite `backend/.env`. No production import, schema
change, live-registry change or publication is part of writing this plan.

First implementation milestone: **the September-November 2022 inventory and
audited pilot report**, before the full historical import or pattern analysis.
