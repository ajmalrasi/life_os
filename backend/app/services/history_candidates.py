"""Versioned candidate rows and conservative controls, isolated from live Money."""
from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
from dataclasses import asdict
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from collections import Counter

from app.services.history_archive import sha256_file
from app.services.history_inventory import private_json, read_json
from app.services.statement_parsers import get_statement_parsers

VERSION = 1
MONEY = r"([\d,]+\.\d{2})"


def json_default(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def number(value):
    return Decimal(value.replace(",", ""))


def check(name, expected, actual):
    delta = actual - expected
    return {"name": name, "expected": str(expected), "actual": str(actual),
            "difference": str(delta), "status": "pass" if delta == 0 else "requires_review"}


def card_controls(bank: str, text: str, parsed) -> list[dict]:
    """Compare independent printed controls; never add a balancing adjustment."""
    debits = sum((x.amount for x in parsed.line_items if x.direction == "debit"), Decimal(0))
    credits = sum((x.amount for x in parsed.line_items if x.direction == "credit"), Decimal(0))
    controls = []
    if bank == "axis":
        m = re.search(r"^" + MONEY + r"\s+(Dr|Cr)\s+" + r"\s+".join([MONEY] * 5)
                      + r"\s+" + MONEY + r"\s+(Dr|Cr)\b", text, re.M)
        if m:
            previous, sign, payments, credit, purchases, cash, other, closing, closing_sign = m.groups()
            opening = number(previous) * (-1 if sign == "Cr" else 1)
            expected_debits = sum(map(number, [purchases, cash, other]))
            expected_credits = number(payments) + number(credit)
            ending = number(closing) * (-1 if closing_sign == "Cr" else 1)
            controls += [check("itemised_debits_vs_printed", expected_debits, debits),
                         check("itemised_credits_vs_printed", expected_credits, credits),
                         check("printed_summary_equation", ending, opening + expected_debits - expected_credits),
                         check("itemised_balance_rollforward", ending, opening + debits - credits)]
    elif bank == "icici":
        token = r"`" + MONEY + r"(?:\s+(CR))?"
        m = re.search(r"Previous Balance Purchases[^\n]*\n" + r"\s+".join([token] * 4), text)
        if m and parsed.total_due is not None:
            values = m.groups()
            opening, purchases, cash, payments = [number(values[i]) * (-1 if values[i+1] else 1)
                                                  for i in range(0, 8, 2)]
            controls += [check("itemised_debits_vs_printed", purchases + cash, debits),
                         check("itemised_credits_vs_printed", payments, credits),
                         check("printed_summary_equation", parsed.total_due, opening + purchases + cash - payments),
                         check("itemised_balance_rollforward", parsed.total_due, opening + debits - credits)]
    elif bank == "hdfc" and "Statement Date:" in text:
        header = text.split("Domestic Transactions")[0]
        m = re.search(r"Account Summary[\s\S]*?\n" + r"\s+".join([MONEY] * 5), header)
        if m:
            opening, payments, purchases, finance, closing = map(number, m.groups())
            # Follow the printed + Finance column literally. Conflicting
            # legacy summaries and bill rounding require review, not a formula
            # chosen after seeing which one happens to balance.
            controls += [check("itemised_credits_vs_printed", payments, credits),
                         check("printed_summary_equation", closing, opening - payments + purchases + finance),
                         check("itemised_balance_rollforward", closing, opening + debits - credits)]
    return controls or [{"name": "printed_controls", "status": "unavailable"}]


def locate_rows(pages, items):
    lines = [(p["page"], n, line) for p in pages
             for n, line in enumerate(p["text"].splitlines(), 1)]
    used = set()
    located = []
    for item in items:
        found = None
        for index, (page, number_, raw) in enumerate(lines):
            if index in used:
                continue
            description = " ".join(item.description.split()).casefold()
            line = " ".join(raw.split()).casefold()
            amount = re.search(r"(?<![\d.])" + re.escape(f"{item.amount:.2f}") + r"(?![\d.])", line.replace(",", ""))
            if item.txn_date.strftime("%d/%m/%Y") in line and description in line and amount:
                used.add(index)
                found = {"page": page, "text_line": number_, "raw_line": raw}
                break
        located.append(found)
    unmatched = [{"page": page, "text_line": n, "raw_line": raw}
                 for i, (page, n, raw) in enumerate(lines)
                 if i not in used and (re.match(r"^\d{2}/\d{2}/\d{4}\s+", raw)
                                      or re.search(r"\b\d{2}/\d{2}/\d{4}\s+\d{8,}\s+", raw))
                 and re.search(r"[\d,]+\.\d{2}", raw)]
    return located, unmatched


def stage_cards(root: Path) -> dict:
    manifest = read_json(root / "extraction_manifest.json")
    archive = read_json(root / "archive_manifest.json")
    archive_sha = sha256_file(root / "archive_manifest.json")
    start = date.fromisoformat(archive["selection"]["transaction_start"])
    through = date.fromisoformat(archive["selection"]["transaction_end"])
    if start > through:
        raise ValueError("Invalid pilot transaction scope")
    parsers = {p.bank: p for p in get_statement_parsers()}
    stager_sha = sha256_file(Path(__file__))
    documents = []
    for document in manifest["documents"]:
        source = document["source"]
        if source["kind"] != "card_statement" or document["status"] != "text_extracted":
            continue
        evidence_path = (root / document["evidence_path"]).resolve()
        original = (root / document["original_path"]).resolve()
        if not evidence_path.is_relative_to(root.resolve()) or not original.is_relative_to(root.resolve()):
            raise ValueError("Evidence path escapes archive")
        if sha256_file(original) != document["original_sha256"]:
            raise ValueError("Original evidence checksum mismatch")
        evidence = read_json(evidence_path)
        if evidence["original_sha256"] != document["original_sha256"]:
            raise ValueError("Extraction provenance mismatch")
        text = "\n".join(p["text"] for p in evidence["pages"])
        bank = source["bank"].lower()
        parser = parsers[bank]
        module = __import__(type(parser).__module__, fromlist=["__file__"])
        parser_file_sha = sha256_file(Path(module.__file__))
        from app.services.statement_parsers import base as parser_types
        types_sha = sha256_file(Path(parser_types.__file__))
        parser_sha = hashlib.sha256(f"{parser_file_sha}|{types_sha}".encode()).hexdigest()
        extraction_sha = sha256_file(evidence_path)
        source_document = hashlib.sha256(f"{document['source_key']}|{document['original_sha256']}".encode()).hexdigest()
        doc_key = hashlib.sha256(f"{source_document}|{parser_sha}|{extraction_sha}|{archive_sha}|{stager_sha}|{VERSION}".encode()).hexdigest()
        parsed = parser.parse(text, filename=document["filename"])
        locations, unmatched = locate_rows(evidence["pages"], parsed.line_items)
        currency_header = re.search(r"Amount\s*\((?:in\s*)?(?:Rs\.|`|INR)\)", text, re.I)
        observations = [{**asdict(item), "currency": "INR" if currency_header else None,
                         "currency_evidence": currency_header[0] if currency_header else None,
                         "in_transaction_scope": start <= item.txn_date <= through,
                         "evidence": locator, "independent_review": "pending"}
                        for item, locator in zip(parsed.line_items, locations)]
        controls = card_controls(bank, text, parsed)
        outcome = "automated_checks_passed_review_pending"
        if (not parsed.line_items or unmatched or any(x is None for x in locations)
                or any(c["status"] != "pass" for c in controls) or not currency_header
                or any(row["card_last4"] is None for row in observations)):
            outcome = "requires_review"
        summary = asdict(parsed)
        summary.pop("line_items")
        documents.append({"doc_key": doc_key, "source_document": source_document, "source": source,
                          "original_sha256": document["original_sha256"],
                          "original_path": document["original_path"],
                          "parser_sha256": parser_sha, "extraction_sha256": extraction_sha,
                          "parser_file_sha256": parser_file_sha, "parser_types_sha256": types_sha,
                          "stager_sha256": stager_sha,
                          "summary": summary, "observations": observations,
                          "unmatched_dated_monetary_lines": unmatched, "checks": controls,
                          "explicit_no_transactions_notice": "No Transaction for this period" in text,
                          "status": outcome, "independent_review": "pending", "verified": False})
    encoded = json.loads(json.dumps({"version": VERSION, "documents": documents,
                                    "archive_manifest_sha256": archive_sha,
                                    "transaction_start": start, "transaction_end": through,
                                    "money_import_status": "not_imported"}, default=json_default))
    private_json(root / "card_candidates.json", encoded)
    database = root / "pilot-candidates.sqlite3"
    database.touch(mode=0o600, exist_ok=True)
    database.chmod(0o600)
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("CREATE TABLE IF NOT EXISTS candidate_documents (doc_key TEXT PRIMARY KEY, source_message_id TEXT NOT NULL, parser_sha TEXT NOT NULL, original_sha TEXT NOT NULL, snapshot_json TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0 CHECK(verified=0))")
        connection.execute("CREATE TABLE IF NOT EXISTS candidate_observations (doc_key TEXT NOT NULL REFERENCES candidate_documents(doc_key), sequence INTEGER NOT NULL, txn_date TEXT NOT NULL, amount TEXT NOT NULL, direction TEXT NOT NULL, currency TEXT, description TEXT NOT NULL, evidence_json TEXT, PRIMARY KEY(doc_key,sequence))")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(candidate_observations)")}
        if "card_last4" not in columns:
            # This is the isolated pilot artifact, never the production schema.
            connection.execute("ALTER TABLE candidate_observations ADD COLUMN card_last4 TEXT")
        if "in_transaction_scope" not in columns:
            connection.execute("ALTER TABLE candidate_observations ADD COLUMN in_transaction_scope INTEGER")
        connection.execute("CREATE TABLE IF NOT EXISTS active_candidate_documents (source_document TEXT PRIMARY KEY, doc_key TEXT NOT NULL REFERENCES candidate_documents(doc_key))")
        connection.execute("CREATE VIEW IF NOT EXISTS current_candidate_observations AS SELECT o.* FROM candidate_observations o JOIN active_candidate_documents a ON a.doc_key=o.doc_key")
        connection.execute("CREATE VIEW IF NOT EXISTS current_in_scope_candidate_observations AS SELECT * FROM current_candidate_observations WHERE in_transaction_scope=1")
        connection.execute("DELETE FROM active_candidate_documents")
        for document in encoded["documents"]:
            connection.execute("INSERT OR IGNORE INTO candidate_documents VALUES(?,?,?,?,?,0)",
                               (document["doc_key"], document["source"]["message_id"], document["parser_sha256"],
                                document["original_sha256"], json.dumps(document)))
            for sequence, row in enumerate(document["observations"]):
                connection.execute("INSERT OR IGNORE INTO candidate_observations(doc_key,sequence,txn_date,amount,direction,currency,description,evidence_json,card_last4,in_transaction_scope) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                   (document["doc_key"], sequence, row["txn_date"], row["amount"], row["direction"],
                                    row["currency"], row["description"], json.dumps(row["evidence"]), row["card_last4"],
                                    int(row["in_transaction_scope"])))
            connection.execute("INSERT INTO active_candidate_documents VALUES(?,?) ON CONFLICT(source_document) DO UPDATE SET doc_key=excluded.doc_key",
                               (document["source_document"], document["doc_key"]))
    write_report(root, encoded)
    return encoded


def write_report(root: Path, candidates: dict) -> None:
    archive = read_json(root / "archive_manifest.json")
    extraction = read_json(root / "extraction_manifest.json")
    observations = [o for d in candidates["documents"] for o in d["observations"]]
    in_scope = sum(o["in_transaction_scope"] for o in observations)
    statuses = Counter(d["status"] for d in candidates["documents"])
    located = sum(o["evidence"] is not None for o in observations)
    identified = sum(o["card_last4"] is not None for o in observations)
    image_count = len(list((root / "evidence").glob("*/page-*.png")))
    alternate_text_count = len(list((root / "evidence").glob("*/pdfium-text.txt")))
    review_path = root / "layout_review.json"
    layout_reviews = read_json(review_path).get("pages", []) if review_path.exists() else []
    lines = ["# Pilot archive and extraction report", "",
             f"Transaction scope: {candidates['transaction_start']} through {candidates['transaction_end']}.", "",
             "**Status: candidates staged; independent row audit and Money import are pending.**", "",
             f"- Source emails archived: {len(archive['sources'])}.",
             f"- Original attachments preserved: {sum(len(s['attachments']) for s in archive['sources'])}, with SHA-256 checksums.",
             f"- PDFs unlocked and text-extracted: {sum(d['status']=='text_extracted' for d in extraction['documents'])} of {len(extraction['documents'])}.",
             f"- Source PDF pages: {sum(d.get('pages',0) for d in extraction['documents'])}.",
             f"- Source emails without a PDF attachment: {len(extraction['source_gaps'])}.",
             f"- Card statements staged: {len(candidates['documents'])}.",
             f"- Candidate card rows: {len(observations)}; {in_scope} inside the pilot transaction dates and {len(observations)-in_scope} adjoining-period rows retained for whole-statement checks.",
             f"- Card statements passing automated checks only: {statuses['automated_checks_passed_review_pending']}.",
             f"- Card statements requiring reconciliation/source follow-up: {statuses['requires_review']}.",
             "- Independently approved transactions: 0. Production Money changes: 0.", "",
             "Counts are source observations, not deduplicated economic transactions. These counts cover cards only; see bank-report.md for the separate bank/UPI pilot when present. Wallet and Pay Later transactions remain outside these candidate counts.", "",
             "## Card results", "",
             "| Card source | Statement date | Candidate rows | Automated result | Follow-up |",
             "|---|---|---:|---|---|"]
    for d in candidates["documents"]:
        failures = [c["name"] for c in d["checks"] if c["status"] != "pass"]
        if d["explicit_no_transactions_notice"] and not d["observations"]:
            failures.append("source explicitly has no transaction rows; summary still has activity")
        if d["unmatched_dated_monetary_lines"]:
            failures.append("unmatched dated monetary text needs classification")
        label = html.escape(d["source"]["label"]).replace("|", " ")
        reading_copy = root / "evidence" / d["original_sha256"] / "document.pdf"
        if reading_copy.exists():
            label = f"[{label}](<{reading_copy}>)"
        result = "automated checks passed; review pending" if d["status"].startswith("automated") else "requires review"
        lines.append(f"| {label} | {d['summary']['statement_date']} | {len(d['observations'])} | {result} | {'; '.join(failures) or 'independent row review'} |")
    lines += ["", "## Source availability", "",
              "These are source-level gaps, not a count of missing months. Some messages are reminders or links rather than attached statements.", "",
              "| Source | Declared period | Availability |", "|---|---|---|"]
    for gap in extraction["source_gaps"]:
        s = gap["source"]
        label = html.escape(s["label"]).replace("|", " ")
        if s.get("message_url"):
            label = f"[{label}]({s['message_url']})"
        lines.append(f"| {label} | {s['declared_start']} to {s['declared_end']} | no PDF attachment; body/link evidence retained |")
    lines += ["", "## Review boundaries", "",
              "- Any rounding/summary-equation differences remain explicit; no check is waived or patched with an invented adjustment.",
              "- A zero-row statement with nonzero summary activity remains incomplete; EMI schedules are not converted into posted transactions.",
              f"- Printed row-card identities retained: {identified} of {len(observations)}. Older/current-card sections within one PDF are not silently merged.",
              f"- Source page/text-line locators: {located} of {len(observations)} rows. Coordinate-bearing word evidence is retained alongside the reading copy.",
              f"- Rendered page images: {image_count}. Documents with a second PDF engine's text: {alternate_text_count}.",
              f"- Recorded representative layout spot-checks: {len(layout_reviews)} pages. The full pilot row-by-row visual audit is still pending.",
              "- Passing arithmetic alone does not mark a source or transaction verified.", "",
              "## Private working files", "",
              "- archive_manifest.json: original attachments, message evidence and checksums.",
              "- extraction_manifest.json and evidence/: PDF text, coordinates and reading copies.",
              "- card_candidates.json: current parser snapshots, row evidence and exact differences.",
              "- pilot-candidates.sqlite3: isolated versioned SQL candidates. Query current_candidate_observations or current_in_scope_candidate_observations; base tables retain older versions and must not be summed together.", "",
              "Next: independently audit the rows, resolve flagged card sources, and validate bank-account extraction before publishing any spending history."]
    path = root / "pilot-report.md"
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)
