"""Private savings-statement pilot: printed columns first, balances as controls.

Only the observed 2022 Axis/ICICI/SBI layouts are supported. This is deliberately
separate from the live statement registry and does not import into Money.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from app.services.history_archive import sha256_file
from app.services.history_candidates import check
from app.services.history_inventory import private_json, read_json

VERSION = 1
MONEY = re.compile(r"^-?(?:\d[\d,]*)\.\d{2}$")
DATE = re.compile(r"^\d{2}-\d{2}-(?:\d{4}|\d{2})$")


def decimal(value):
    return Decimal(value.replace(",", ""))


def date_value(value):
    return datetime.strptime(value, "%d-%m-%Y" if len(value) == 10 else "%d-%m-%y").date()


def join_words(words):
    return " ".join(w["text"] for w in sorted(words, key=lambda w: (round(w["top"] / 2), w["x0"])))


def bbox(words):
    return [min(w["x0"] for w in words), min(w["top"] for w in words),
            max(w["x1"] for w in words), max(w["bottom"] for w in words)]


def parse_bank(bank: str, pages: list[dict]) -> dict:
    """Extract amounts by column position, never infer their sign from balances."""
    bank = bank.lower()
    if bank not in {"axis", "icici", "sbi"}:
        raise ValueError("Unsupported historical bank layout")
    text = "\n".join(p["text"] for p in pages)
    if bank == "axis":
        account = re.search(r"Detailed Statement for a/c no\. X+(\d{4}) between (\d{2}-\d{2}-\d{4}) to (\d{2}-\d{2}-\d{4})", text)
        period = (date_value(account[2]), date_value(account[3])) if account else None
    elif bank == "icici":
        account = re.search(r"Statement of Transactions in Savings Account X+(\d{4}) in INR for the period (\w+ \d{2}, \d{4}) - (\w+ \d{2}, \d{4})", text)
        period = tuple(datetime.strptime(account[i], "%B %d, %Y").date() for i in (2, 3)) if account else None
    else:
        account = re.search(r"SAVING ACCOUNT\s*\nX+(\d{4})", text)
        opening_date = re.search(r"nBualllance on (\d{2}-\d{2}-\d{2}):", text)
        closing_date = re.search(r"Your Closing Balance on (\d{2}-\d{2}-\d{2}):", text)
        period = (date_value(opening_date[1]), date_value(closing_date[1])) if opening_date and closing_date else None
    result = {"bank": bank, "account_last4": account[1] if account else None,
              "period_start": period[0].isoformat() if period else None,
              "period_end": period[1].isoformat() if period else None,
              "currency": "INR" if re.search(r"\bINR\b", text) else None,
              "observations": [], "issues": [], "checks": [], "independent_review": "pending"}
    rows, checks, issues = result["observations"], result["checks"], result["issues"]
    opening = closing = None
    printed_totals = None
    table_pages = []
    names = {"axis": ("Withdrawals", "Deposits", "Balance"),
             "icici": ("DEPOSITS", "WITHDRAWALS", "BALANCE"),
             "sbi": ("Credit", "Debit", "Balance")}[bank]
    for page in pages:
        words = page.get("words", [])
        header = None
        for w in words:
            if w["text"] != names[0]:
                continue
            line = [x for x in words if abs(x["top"] - w["top"]) < 1.5]
            if all(any(x["text"] == name for x in line) for name in names):
                header = [next(x for x in line if x["text"] == name) for name in names]
                break
        if not header:
            continue
        table_pages.append(page["page"])
        header_y = header[0]["top"]
        centers = [(w["x0"] + w["x1"]) / 2 for w in header]
        divisions = [(centers[0] + centers[1]) / 2, (centers[1] + centers[2]) / 2]
        date_words = [w for w in words if DATE.fullmatch(w["text"]) and w["x0"] < page["width"] * .13
                      and w["top"] > header_y]
        date_words.sort(key=lambda w: w["top"])
        # Explicit table terminators exclude fee schedules and explanatory text.
        end_name = {"axis": "Closing", "icici": "Total:", "sbi": "Your"}[bank]
        ends = [w["top"] for w in words if w["text"] == end_name and w["top"] > header_y
                and w["x0"] < page["width"] * .3]
        end_y = min(ends) if ends else page["height"] - 30
        date_words = [w for w in date_words if w["top"] < end_y]
        if bank == "axis":
            m = re.search(r"Opening Balance ([\d,]+\.\d{2})", page["text"])
            if m:
                opening = decimal(m[1])
            m = re.search(r"Closing Balance ([\d,]+\.\d{2})", page["text"])
            if m:
                closing = decimal(m[1])
        elif bank == "sbi":
            m = re.search(r"nBualllance on \d{2}-\d{2}-\d{2}: ([\d,]+\.\d{2})", page["text"])
            if m:
                opening = decimal(m[1])
            m = re.search(r"Your Closing Balance on \d{2}-\d{2}-\d{2}: ([\d,]+\.\d{2})", page["text"])
            if m:
                closing = decimal(m[1])
        else:
            m = re.search(r"Total: ([\d,]+\.\d{2}) ([\d,]+\.\d{2}) ([\d,]+\.\d{2})", page["text"])
            if m:
                printed_totals = tuple(map(decimal, m.groups()))
                closing = printed_totals[2]
        desc_left = {"axis": page["width"] * .135, "icici": page["width"] * .12,
                     "sbi": page["width"] * .10}[bank]
        desc_right = {"axis": header[0]["x0"] - 6, "icici": header[0]["x0"] - 6,
                      "sbi": page["width"] * .50}[bank]
        opening_lines = [w for w in words if w["text"] in {"Opening", "nBualllance"}
                         and header_y < w["top"] < (date_words[0]["top"] if date_words else end_y)]
        first_row_lower = max([header_y + 10] + [w["bottom"] for w in opening_lines])
        for i, anchor in enumerate(date_words):
            y = anchor["top"]
            lower = (date_words[i-1]["top"] + y) / 2 if i else first_row_lower
            upper = (date_words[i+1]["top"] + y) / 2 if i + 1 < len(date_words) else end_y - 1
            region = [w for w in words if lower < w["top"] < upper]
            amounts = [w for w in region if abs(w["top"] - y) < 1.5
                       and w["x0"] > desc_right and MONEY.fullmatch(w["text"])]
            columns = [[], [], []]
            for w in amounts:
                col = 0 if w["x1"] < divisions[0] else 1 if w["x1"] < divisions[1] else 2
                columns[col].append(w)
            description_words = [w for w in region if w["x0"] >= desc_left and w["x1"] < desc_right]
            description = join_words(description_words)
            if "B/F" in description and bank == "icici":
                if len(columns[2]) == 1 and not columns[0] and not columns[1]:
                    opening = decimal(columns[2][0]["text"])
                else:
                    issues.append({"type": "invalid_opening_row", "page": page["page"]})
                continue
            locator = {"page": page["page"], "bbox": bbox(region), "raw_words": region,
                       "amount_columns": {name: col for name, col in zip(names, columns)}}
            if (len(columns[2]) != 1 or any(len(col) > 1 for col in columns)
                    or len(columns[0]) + len(columns[1]) != 1):
                issues.append({"type": "ambiguous_amount_columns", "evidence": locator})
                continue
            is_first = bool(columns[0])
            direction = ("debit" if is_first else "credit") if bank == "axis" else ("credit" if is_first else "debit")
            amount = decimal((columns[0] or columns[1])[0]["text"])
            when = date_value(anchor["text"])
            reference = re.search(r"\bUPI/(?:DR/|CR/|P2M/|P2A/|RVSL)?(\d{12})", description)
            row = {"txn_date": when.isoformat(), "amount": str(amount), "direction": direction,
                   "balance": str(decimal(columns[2][0]["text"])), "description": description,
                   "channel": "UPI" if re.search(r"\bUPI/", description) else None,
                   "reference": reference[1] if reference else None,
                   "account_last4": result["account_last4"], "currency": result["currency"],
                   "evidence": locator, "independent_review": "pending"}
            if not description or amount <= 0:
                issues.append({"type": "missing_description_or_nonpositive_amount", "row": len(rows)})
            if period and not period[0] <= when <= period[1]:
                issues.append({"type": "row_outside_printed_period", "row": len(rows)})
            rows.append(row)
    result["table_pages"] = table_pages
    result["opening_balance"] = str(opening) if opening is not None else None
    result["closing_balance"] = str(closing) if closing is not None else None
    if not table_pages:
        issues.append({"type": "missing_transaction_table"})
    for label, value in (("account", account), ("period", period), ("opening", opening),
                         ("closing", closing), ("currency", result["currency"])):
        if value is None:
            issues.append({"type": "missing_" + label})
    previous = opening
    for i, row in enumerate(rows):
        actual = decimal(row["balance"])
        if previous is not None:
            delta = decimal(row["amount"]) * (1 if row["direction"] == "credit" else -1)
            control = check("running_balance", actual, previous + delta)
            control["row"] = i
            checks.append(control)
        previous = actual
    credits = sum((decimal(r["amount"]) for r in rows if r["direction"] == "credit"), Decimal(0))
    debits = sum((decimal(r["amount"]) for r in rows if r["direction"] == "debit"), Decimal(0))
    if opening is not None and closing is not None:
        checks.append(check("whole_statement_rollforward", closing, opening + credits - debits))
        if rows:
            checks.append(check("last_row_vs_closing", closing, decimal(rows[-1]["balance"])))
    if printed_totals:
        checks += [check("printed_deposits", printed_totals[0], credits),
                   check("printed_withdrawals", printed_totals[1], debits)]
    result["status"] = ("automated_checks_passed_review_pending" if rows and not issues
                        and checks and all(c["status"] == "pass" for c in checks) else "requires_review")
    return result


def stage_banks(root: Path) -> dict:
    root = root.resolve()
    manifest = read_json(root / "extraction_manifest.json")
    archive = read_json(root / "archive_manifest.json")
    code_sha = sha256_file(Path(__file__))
    control_sha = sha256_file(Path(__file__).with_name("history_candidates.py"))
    archive_sha = sha256_file(root / "archive_manifest.json")
    documents = []
    for document in manifest["documents"]:
        if document["source"]["kind"] != "bank_statement" or document["status"] != "text_extracted":
            continue
        bank = document["source"]["bank"].lower()
        if bank not in {"axis", "icici", "sbi"}:
            continue
        original = (root / document["original_path"]).resolve()
        evidence_path = (root / document["evidence_path"]).resolve()
        if not all(p.is_relative_to(root) for p in (original, evidence_path)):
            raise ValueError("Evidence path escapes archive")
        if sha256_file(original) != document["original_sha256"]:
            raise ValueError("Original evidence checksum mismatch")
        evidence = read_json(evidence_path)
        if evidence["original_sha256"] != document["original_sha256"]:
            raise ValueError("Extraction provenance mismatch")
        result = parse_bank(bank, evidence["pages"])
        result.update({"source": document["source"], "original_sha256": document["original_sha256"],
                       "original_path": document["original_path"], "parser_sha256": code_sha,
                       "control_code_sha256": control_sha, "extraction_sha256": sha256_file(evidence_path),
                       "verified": False})
        result["source_document"] = hashlib.sha256(f"{document['source_key']}|{document['original_sha256']}".encode()).hexdigest()
        result["doc_key"] = hashlib.sha256(f"{result['source_document']}|{code_sha}|{control_sha}|{result['extraction_sha256']}|{archive_sha}|{VERSION}".encode()).hexdigest()
        for row in result["observations"]:
            row["in_transaction_scope"] = archive["selection"]["transaction_start"] <= row["txn_date"] <= archive["selection"]["transaction_end"]
        documents.append(result)
    encoded = {"version": VERSION, "documents": documents, "archive_manifest_sha256": archive_sha,
               "money_import_status": "not_imported"}
    private_json(root / "bank_candidates.json", encoded)
    database = root / "pilot-candidates.sqlite3"
    database.touch(mode=0o600, exist_ok=True)
    database.chmod(0o600)
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("CREATE TABLE IF NOT EXISTS bank_candidate_documents(doc_key TEXT PRIMARY KEY, source_document TEXT NOT NULL, snapshot_json TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0 CHECK(verified=0))")
        connection.execute("CREATE TABLE IF NOT EXISTS bank_candidate_observations(doc_key TEXT NOT NULL REFERENCES bank_candidate_documents(doc_key), sequence INTEGER NOT NULL, txn_date TEXT NOT NULL, amount TEXT NOT NULL, direction TEXT NOT NULL, channel TEXT, in_transaction_scope INTEGER NOT NULL, snapshot_json TEXT NOT NULL, PRIMARY KEY(doc_key,sequence))")
        connection.execute("CREATE TABLE IF NOT EXISTS active_bank_candidate_documents(source_document TEXT PRIMARY KEY, doc_key TEXT NOT NULL REFERENCES bank_candidate_documents(doc_key))")
        connection.execute("CREATE VIEW IF NOT EXISTS current_bank_candidate_observations AS SELECT o.* FROM bank_candidate_observations o JOIN active_bank_candidate_documents a ON a.doc_key=o.doc_key")
        # Replace the active snapshot atomically. Removed/inaccessible sources
        # must not linger as apparently current observations after a rerun.
        connection.execute("DELETE FROM active_bank_candidate_documents")
        for d in documents:
            connection.execute("INSERT OR IGNORE INTO bank_candidate_documents VALUES(?,?,?,0)", (d["doc_key"], d["source_document"], json.dumps(d)))
            for i, row in enumerate(d["observations"]):
                connection.execute("INSERT OR IGNORE INTO bank_candidate_observations VALUES(?,?,?,?,?,?,?,?)", (d["doc_key"], i, row["txn_date"], row["amount"], row["direction"], row["channel"], int(row["in_transaction_scope"]), json.dumps(row)))
            connection.execute("INSERT INTO active_bank_candidate_documents VALUES(?,?) ON CONFLICT(source_document) DO UPDATE SET doc_key=excluded.doc_key", (d["source_document"], d["doc_key"]))
    write_bank_report(root, encoded)
    return encoded


def write_bank_report(root: Path, candidates: dict):
    docs = candidates["documents"]
    rows = [r for d in docs for r in d["observations"]]
    lines = ["# Bank and UPI pilot", "", "Candidates only. Independent row audit and economic classification pending; no Money import.", "",
             f"- PDFs examined: {len(docs)}; candidate bank rows: {len(rows)}.",
             f"- Rows explicitly labelled UPI: {sum(r['channel']=='UPI' for r in rows)} (includes credits, transfers, reversals and card payments).",
             "- UPI is a payment channel, not a spending category. Do not add all bank/card/wallet debits together.", "",
             "| Bank | Period start | Rows | UPI rows | Controls | Issues |", "|---|---|---:|---:|---|---|"]
    for d in docs:
        failures = [f"{c['name']}" + (f" row {c['row']+1}" if 'row' in c else '') + f" ({c['difference']})"
                    for c in d["checks"] if c["status"] != "pass"]
        issues = [i["type"] for i in d["issues"]] + failures
        source_pdf = root / "evidence" / d["original_sha256"] / "document.pdf"
        lines.append(f"| [{d['bank']}](<{source_pdf}>) | {d['period_start'] or 'unknown'} | {len(d['observations'])} | {sum(r['channel']=='UPI' for r in d['observations'])} | {d['status']} | {', '.join(issues) or 'none'} |")
    lines += ["", "Amounts and signs come from the printed columns. Each row retains its source page, bounding box and words; running balances are separate checks. Unknown layouts and missing tables remain gaps.", ""]
    review_path = root / "bank-visual-review.json"
    if review_path.exists():
        review = read_json(review_path)
        if review.get("bank_candidates_sha256") == sha256_file(root / "bank_candidates.json"):
            reviewed = sum(len(d["rows"]) for d in review["documents"])
            lines += [f"A separately recorded agent visual comparison covers {reviewed} candidate rows against rendered source pages (bank-visual-review.json). This is not an external/human audit or approval of spending classification.", ""]
    lines += ["Follow-up: resolve source gaps and accounting conflicts, audit remaining card rows, then match observations across card, bank, wallet and alert sources before computing spending.", ""]
    (root / "bank-report.md").write_text("\n".join(lines))
    (root / "bank-report.md").chmod(0o600)
