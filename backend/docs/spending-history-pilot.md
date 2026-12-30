# Pilot evidence and candidate extraction

Status on 2026-10-30: source archive, card candidates and bank/UPI pilot extraction
are staged. The bank rows have a separate visual source comparison; card row
review, economic matching/classification and financial approval remain pending.
This continues `spending-history-plan.md`; it does not change live Money.

## Bank/UPI and source review follow-up

- Examined all seven bank PDFs. Staged 121 rows, including 104 explicitly
  labelled UPI, using printed debit/credit column positions. These include
  credits, transfers, reversals and card payments; 104 is not a spending count.
- Five PDFs pass every automated balance check. Axis September is an incomplete
  template with no transaction table or usable period/account header. SBI October
  has a one-paisa inconsistency between its printed opening and first row; the
  original rendering confirms it. Both remain flagged without adjustments.
- Compared all 121 candidates against nine rendered transaction pages for date,
  debit/credit column, amount, balance and printed narration. Fixed opening-label
  contamination in first-row descriptions. `bank-visual-review.json` binds that
  agent review to candidate, source and image hashes. No separate human/external
  auditor has reviewed them; extraction review does not approve spending.
- Three HDFC card itemised closings exactly equal the next month's printed
  openings. This corroborates the rows while leaving literal summary-formula
  differences unresolved; an official rounding policy was not established.
- Archived 13 ICICI supporting alert/payment messages for the September card
  gap. Their observations do not reconcile the statement summary. They remain
  separate corroborating evidence, not additional accepted transactions.
- Bank staging has separate version-history tables and the current view
  `current_bank_candidate_observations`. Card/bank reruns atomically replace
  their active document selections; removed sources cannot linger in current
  views, while prior versions remain available. All financial approval flags
  remain false. No production changes or deployment occurred.

Additional private outputs: `bank_candidates.json`, `bank-report.md`,
`bank-visual-review.json`, `cross-statement-review.json`, and
`recovery/icici-amazon-september/` (full source messages, search and findings).

## Wallet and Pay Later follow-up (2026-10-31)

`history_wallet_candidates.py` adds a separate private JSON staging path for the
observed Paytm wallet and Flipkart Pay Later layouts. Use `--kind wallet-paylater`
to run it alone; `--kind all` includes cards, banks and these sources. It does not
change the live collector registry or production Money.

The wallet CSV is alternate evidence for the PDF movements, not an additional
ledger. Dates, transaction IDs, amounts and signs are compared between sources;
printed totals and balances are checked separately. Pay Later posted charges,
fees, repayments and unexplained credits retain distinct types. Printed bill
totals are summaries, not invented purchases. Wrapped descriptions use page
coordinates. A prior bill used to explain a following bill is explicitly an
opening-balance hypothesis, not a printed opening balance.

Outputs are `wallet-paylater-candidates.json` and `wallet-paylater-report.md` in
the private archive. Candidate fingerprints identify the parser and evidence.
Visual review is recorded separately against the exact candidate snapshot;
staging reruns cannot generate or renew source-comparison approval. All
financial approval flags remain false. These candidates are JSON staged; they
are not yet imported into either pilot SQLite or production SQL.

## Cross-source matching proposals (2026-10-31)

`history_matching.py` reads the exact card, bank and wallet/Pay Later candidate
snapshots. Run `stage_spending_history.py --kind matches --archive-dir /private/pilot`
without rerunning extraction. Outputs `matching-candidates.json` and
`matching-report.md` remain private proposals, not accepted economic transactions.
The matcher retains each observation's document key, row index, canonical row
hash, source locator, currency, instrument and snapshot hashes. Competing links
are evaluated together, rather than greedily consuming repeated equal amounts.

The current scope is wallet funding to Paytm card debits, wallet withdrawals to
bank credits and Pay Later repayment counterparts. Different amounts remain
explicit unexplained differences, not fabricated fee rows. A shared date and
amount gives at most a weak suggestion. Unexplained credits, unmatched purchases
and fees remain individually visible. No spending totals, production writes or
approval changes are made. This does not complete refund, EMI or card-bill
reconciliation across the whole history. A stale prior matching snapshot must be
handled explicitly; do not silently reuse it after candidate changes.

## Actual pilot outcome

- Preserved all 32 selected message bodies/metadata and their attachment lists.
- Archived 30 original attachments: 26 PDFs, one CSV and three non-PDF inline
  images. Original messages and attachments have SHA-256 checksums.
- All 26 PDFs unlocked and produced page text/coordinates, spanning 81 pages.
  Decrypted reading copies are private derivatives; original encrypted files are
  retained unchanged. Page images and a second engine's text are available locally.
- Six selected emails have no PDF: four HDFC bank-statement link emails, one
  later HDFC range-request email with inline images, and a Flipkart reminder.
  These are source-level availability outcomes, not six proven missing periods.
- Staged 16 card statements into a private SQLite artifact: 377 candidate rows,
  with 299 dated 2022-09-01 through 2022-11-30. The other 78 are adjoining-period
  rows needed to reconcile whole statements.
- All 377 candidate rows have a page/text-line locator and printed row-card
  identity. A single ICICI PDF can contain old and current card sections; those
  suffixes are preserved separately rather than inferred to be the same card.
- Eleven card documents pass automated controls, with independent review still
  pending. Five require follow-up: four legacy HDFC summaries with unresolved
  rounding/equation differences and one ICICI Amazon September source with no
  itemised rows despite summary activity. No balancing entries were fabricated.
- Bank-account transactions are now staged separately as described above.
  Wallet and Pay Later PDFs have raw page evidence; their transaction parsing
  remains pending. None is included in the card candidate counts.
- Five representative rendered pages were inspected for layout/control placement.
  This is not a completed independent row-by-row audit. Approved rows: zero.

Local private corpus/report:
`/Users/ajmalrasi/lifeos-private/spending-history/2026-10-30-pilot`.
Jetson private archive:
`/home/ajmalrasi/lifeos-maintenance/spending-history/2026-10-30-inventory/pilot`.
Financial files and reader credentials must stay outside Git.

## Commands

Run archive/extraction in the configured LifeOS runtime with existing read-only
mail access and private PDF password settings. Run staging with the backend's
Python dependencies; it needs no Gmail, model, settings or production database.

```sh
PYTHONPATH=backend python backend/scripts/archive_spending_history.py \
  --selection /private/inventory/pilot_sources.json \
  --output-dir /private/pilot

PYTHONPATH=backend python backend/scripts/extract_spending_history.py \
  --archive-dir /private/pilot

PYTHONPATH=backend python backend/scripts/stage_spending_history.py \
  --archive-dir /private/pilot --kind all
```

Archive is resumable and verifies cached file hashes before reuse. It never uses
an attachment's original filename as a filesystem path. Empty/failed downloads
and link/body-only messages remain distinct. PDF passwords are used in memory,
not persisted in manifests. SBI bank-statement passwords were derived only from
the explicit rule in the email and the user's registered-mobile evidence in the
wallet filename, together with existing private DOB configuration.

## Parser changes and audit controls

- Legacy HDFC: date-only rows, trailing Cr markers, legacy statement/card headers,
  and transaction-section boundaries. Rewards and future loan schedules remain
  outside posted rows. Repeated same-day purchases are retained. Missing billing
  periods/times are not inferred.
- ICICI: old NORM filenames, Amazon's no-reward-points row layout, signed credit
  balances, chart labels interleaved with table rows, and per-row card sections.
- Axis/HDFC/ICICI row types now optionally preserve the printed card suffix.
  This does not add a column to production statement tables or enable live
  savings-statement collection. Live handling of historical multi-card rows must
  be reviewed separately before integration.
- Printed debit/credit controls and balance equations use Decimal arithmetic.
  Differences stay explicit; a matching summary alone is insufficient.
- `history_bank_candidates.py` supports only the observed 2022 Axis/ICICI/SBI
  bank layouts, retains wrapped narratives and first rows, and checks every
  running balance, whole-statement balance and available printed totals. Signs
  come from amount columns, never from choosing the sign that balances.

## Private staging contract

`card_candidates.json` is the current snapshot. `pilot-candidates.sqlite3` stores
immutable candidate versions, keyed by source identity, original/extraction
hashes and parser/interface/stager fingerprints. Exact reruns do not duplicate
versions. New versions preserve previous ones.

Use `current_candidate_observations` for the current whole-statement dataset or
`current_in_scope_candidate_observations` for the pilot date window. Do not sum
the underlying version-history table. The SQLite artifact is not the production
schema; no production SQL migration or Money writes were made. Every candidate
document has `verified=0`, enforced by the staging schema.

Other evidence files:

- `archive_manifest.json`, `sources/`: original messages/attachments and checksums.
- `extraction_manifest.json`, `evidence/`: page text, word coordinates and reading copies.
- `layout_review.json`: the limited visual spot-check scope, without row sign-off.
- `pilot-report.md`: current results, source links and pending review boundaries.

Validation includes corrupt-cache recovery, unsafe filenames, empty downloads,
wrong passwords, blank PDFs, duplicate purchase multiplicity, chart prefixes,
credit signs, old/current card sections, exact source locators, scope boundaries
and versioned staging/reruns. The broader backend suite still has the same five
pre-existing failures recorded with the original Gmail provider (card-cycle,
two Priority and two date-sensitive statement tests).

The 67 history tests pass, including column order, first-row preservation,
wrapped narration, one-paisa discrepancies, missing tables/columns, repeated
purchases, evidence tampering and replacement of active snapshots.
The full backend run is 495 passed and the same five established baseline
failures listed above; no new failure was introduced by this follow-up.

Next: card row review, wallet/Pay Later parsing, further source-gap recovery and
cross-source economic matching. Do not backfill or publish verified spending
until the pilot acceptance criteria in the plan are satisfied.
