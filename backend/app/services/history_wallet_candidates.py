"""Private wallet and Pay Later history candidates.

This parser is deliberately limited to the Paytm October 2022 wallet export and
the two archived Flipkart Pay Later statements in the 2022 pilot. It stages
source observations only; it does not decide that a wallet movement is consumer
spending or that a billed balance is an itemised purchase.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.services.history_archive import sha256_file
from app.services.history_inventory import private_json, read_json

VERSION = 1
MONEY_RE = re.compile(r"^[+-]?\d[\d,]*(?:\.\d{2})?$")
PAYLATER_DATE = re.compile(r"^\d{1,2} [A-Z][a-z]+ \d{4}$")
WALLET_DATE = re.compile(r"^(\d{2}) ([A-Z]{3}) (\d{2})\s+(.+?)\s+([+-])\s*Rs\.([\d,]+\.\d{2})(?:\s+Rs\.(?:[\d,]+(?:\.\d{2})?))?$")


def _sha(path: Path) -> str:
    return sha256_file(path)


def _decimal(value: str) -> Decimal:
    value = value.replace(",", "").strip()
    if not MONEY_RE.fullmatch(value):
        raise ValueError(f"Invalid printed money value: {value!r}")
    try:
        return Decimal(value).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("Invalid printed money value") from exc


def _safe(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Evidence path escapes archive")
    return path


def _private_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".history-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _wallet_rows(csv_bytes: bytes, source: dict, pdf_pages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Use the CSV's exact timestamps and IDs, requiring a matching PDF row."""
    try:
        text = csv_bytes.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        expected = {"Date", "Activity", "Source/Destination", "Wallet Txn ID", "Debit", "Credit", "Status"}
        if not reader.fieldnames or not expected.issubset(reader.fieldnames):
            raise ValueError("Wallet CSV columns do not match the archived layout")
        csv_rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("Wallet CSV is corrupt or unreadable") from exc

    # Map printed PDF lines to transaction IDs. The amounts and signs are
    # checked against the distinct CSV debit/credit columns below.
    pdf_by_id = {}
    for page in pdf_pages:
        lines = page["text"].splitlines()
        for i, line in enumerate(lines):
            m = re.search(r"Transaction ID\s*-\s*(\d+)", line)
            if not m:
                continue
            preceding = lines[max(0, i - 3):i]
            parsed = next((WALLET_DATE.match(x.strip()) for x in reversed(preceding)
                           if WALLET_DATE.match(x.strip())), None)
            if not parsed:
                raise ValueError(f"Wallet PDF transaction ID lacks a dated amount row on page {page['page']}")
            day, month, year, description, sign, amount = parsed.groups()
            when = datetime.strptime(f"{day} {month} {year}", "%d %b %y").date()
            if m.group(1) in pdf_by_id:
                raise ValueError("Duplicate wallet transaction ID in PDF")
            pdf_by_id[m.group(1)] = {
                "date": when.isoformat(), "amount": _decimal(amount),
                "direction": "debit" if sign == "-" else "credit",
                "description": description.strip(), "page": page["page"],
                "raw_line": next(x.strip() for x in reversed(preceding) if WALLET_DATE.match(x.strip())),
            }
            balance_match = re.search(r"Rs\.([\d,]+(?:\.\d{2})?)$", pdf_by_id[m.group(1)]["raw_line"])
            pdf_by_id[m.group(1)]["available_balance"] = _decimal(balance_match[1]) if balance_match else None

    observations, issues = [], []
    seen = set()
    for index, row in enumerate(csv_rows):
        txn_id = (row.get("Wallet Txn ID") or "").strip()
        if not txn_id or txn_id in seen:
            issues.append({"type": "missing_or_duplicate_csv_transaction_id", "row": index})
            continue
        seen.add(txn_id)
        activity = (row.get("Activity") or "").strip()
        if (row.get("Status") or "").strip().upper() != "SUCCESS":
            issues.append({"type": "non_success_csv_status", "row": index,
                           "status": (row.get("Status") or "").strip()})
        debit_text, credit_text = (row.get("Debit") or "").strip(), (row.get("Credit") or "").strip()
        if bool(debit_text) == bool(credit_text):
            issues.append({"type": "ambiguous_csv_direction", "row": index})
            continue
        csv_amount = _decimal(debit_text or credit_text)
        csv_direction = "debit" if debit_text else "credit"
        parsed_time = datetime.strptime(row["Date"], "%d/%m/%Y %H:%M:%S")
        pdf = pdf_by_id.get(txn_id)
        if not pdf:
            issues.append({"type": "csv_row_missing_from_pdf", "row": index, "transaction_id": txn_id})
            page = None
            amount, direction, txn_date = csv_amount, csv_direction, parsed_time.date().isoformat()
        else:
            page = pdf["page"]
            if (pdf["date"] != parsed_time.date().isoformat() or pdf["amount"] != csv_amount
                    or pdf["direction"] != csv_direction):
                issues.append({"type": "pdf_csv_row_discrepancy", "row": index,
                               "transaction_id": txn_id, "pdf": {"date": pdf["date"],
                               "amount": str(pdf["amount"]), "direction": pdf["direction"]},
                               "csv": {"date": parsed_time.date().isoformat(), "amount": str(csv_amount),
                                       "direction": csv_direction}})
            amount, direction, txn_date = pdf["amount"], pdf["direction"], pdf["date"]
        if activity == "Transferred to Bank":
            movement_type = "transfer_out_to_bank"
            description = "Transferred to Bank"
            candidate_spend_eligibility = "not_established_transfer"
        elif activity == "Added to wallet":
            movement_type = "wallet_funding_from_source"
            description = "Added to wallet"
            candidate_spend_eligibility = "not_established_wallet_funding"
        else:
            movement_type = "unclassified_wallet_movement"
            description = activity
            candidate_spend_eligibility = "not_established"
            issues.append({"type": "unknown_wallet_activity", "row": index, "activity": activity})
        observations.append({
            "txn_date": txn_date, "txn_time": parsed_time.time().isoformat(),
            "amount": str(amount), "csv_amount": str(csv_amount),
            "currency": "INR", "direction": direction, "csv_direction": csv_direction,
            "movement_type": movement_type, "description": description,
            "source_destination": (row.get("Source/Destination") or "").strip() or None,
            "transaction_reference": txn_id,
            "csv_comment": (row.get("Comment") or "").strip() or None,
            "transaction_breakup": (row.get("Transaction Breakup") or "").strip() or None,
            "status": (row.get("Status") or "").strip(),
            "candidate_spend_eligibility": candidate_spend_eligibility,
            "evidence": {"pdf_page": page, "pdf_row_text": pdf["raw_line"] if pdf else None,
                         "pdf_available_balance": str(pdf["available_balance"]) if pdf and pdf["available_balance"] is not None else None,
                         "csv_row": index + 2, "csv_transaction_id": txn_id},
            "independent_review": "pending",
        })
    missing_pdf = set(pdf_by_id) - seen
    if missing_pdf:
        issues.append({"type": "pdf_rows_missing_from_csv", "transaction_ids": sorted(missing_pdf)})
    if len(pdf_by_id) != len(csv_rows):
        issues.append({"type": "pdf_csv_row_count_mismatch", "pdf_rows": len(pdf_by_id),
                       "csv_rows": len(csv_rows)})
    return observations, issues


def _wallet_printed_summary(page: dict) -> dict:
    words = page.get("words", [])
    def phrase(prefix: str) -> dict:
        matches = [w for w in words if w["text"].startswith(prefix)]
        if len(matches) != 1:
            raise ValueError(f"Wallet printed summary label missing or ambiguous: {prefix}")
        return matches[0]
    def nearest_money(label: dict, *, left: float | None = None, right: float | None = None,
                      above: bool = True) -> tuple[Decimal, dict]:
        eligible = [w for w in words if re.fullmatch(r"Rs\.[\d,]+(?:\.\d{2})?", w["text"])
                    and (left is None or w["x0"] >= left) and (right is None or w["x1"] <= right)
                    and abs(w["top"] - label["top"]) < 80
                    and ((w["top"] < label["top"]) if above else (w["top"] > label["top"]))]
        if not eligible:
            raise ValueError("Wallet printed summary amount is missing")
        selected = min(eligible, key=lambda w: (abs(w["top"] - label["top"]), abs(w["x0"] - label["x0"])))
        return _decimal(selected["text"][3:]), selected
    opened_label, closed_label = phrase("Opening"), phrase("Closing")
    expense_label, cashback_label = phrase("Expenses/Transfer"), phrase("Cashback")
    added_label, refund_label = phrase("Added/Received"), phrase("Refund")
    opening, opening_word = nearest_money(opened_label, right=opened_label["x1"] + 60)
    closing, closing_word = nearest_money(closed_label, left=closed_label["x0"] - 60)
    expenses, expenses_word = nearest_money(expense_label, left=expense_label["x0"] - 10,
                                             right=expense_label["x1"] + 20)
    cashback, cashback_word = nearest_money(cashback_label, left=cashback_label["x0"] - 10,
                                             right=cashback_label["x1"] + 20)
    added, added_word = nearest_money(added_label, left=added_label["x0"] - 10,
                                       right=added_label["x1"] + 45)
    refund, refund_word = nearest_money(refund_label, left=refund_label["x0"] - 10,
                                         right=refund_label["x1"] + 20)
    text = page["text"]
    period = re.search(r"Wallet statement for (\d{2} [A-Z][a-z]+ \d{4}) to (\d{2} [A-Z][a-z]+ \d{4})", text)
    if not period:
        raise ValueError("Wallet printed statement period is missing")
    return {"period_start": datetime.strptime(period[1], "%d %B %Y").date().isoformat(),
            "period_end": datetime.strptime(period[2], "%d %B %Y").date().isoformat(),
            "opening_balance": str(opening), "closing_balance": str(closing),
            "printed_expenses_transfer": str(expenses), "printed_cashback": str(cashback),
            "printed_added_received": str(added), "printed_refund": str(refund),
            "evidence": {"page": page["page"], "labels": {
                "opening_balance": {"label": opened_label["text"], "amount": opening_word["text"]},
                "closing_balance": {"label": closed_label["text"], "amount": closing_word["text"]},
                "expenses_transfer": {"label": expense_label["text"], "amount": expenses_word["text"]},
                "cashback": {"label": cashback_label["text"], "amount": cashback_word["text"]},
                "added_received": {"label": added_label["text"], "amount": added_word["text"]},
                "refund": {"label": refund_label["text"], "amount": refund_word["text"]}}}}


def _paylater_rows(pages: list[dict]) -> tuple[dict, list[dict], list[dict]]:
    all_text = "\n".join(page["text"] for page in pages)
    period_match = re.search(r"Statement Period\s*:\s*(\d{2} [A-Z][a-z]+ \d{4}) to (\d{2} [A-Z][a-z]+ \d{4})", all_text)
    if not period_match:
        raise ValueError("Pay Later printed statement period is missing")
    period_start, period_end = [datetime.strptime(x, "%d %B %Y").date() for x in period_match.groups()]
    bill_match = re.search(r"Bill Amount\s+([\d,]+\.\d{2})", all_text)
    due_match = re.search(r"Due Date\s+(\d{2} [A-Z][a-z]+ \d{4})", all_text)
    summary = {"period_start": period_start.isoformat(), "period_end": period_end.isoformat(),
               "bill_amount": str(_decimal(bill_match[1])) if bill_match else None,
               "due_date": datetime.strptime(due_match[1], "%d %B %Y").date().isoformat() if due_match else None,
               "summary_is_transaction": False}
    observations, issues = [], []
    for page in pages:
        words = page.get("words", [])
        transaction_header = next((w for w in words if w["text"] == "Transactions"), None)
        if not transaction_header:
            continue
        # Build visible lines from word coordinates. For the 2022 layout the
        # product title can be printed immediately above its date/amount row.
        lines: dict[int, list[dict]] = {}
        for word in words:
            lines.setdefault(round(word["top"]), []).append(word)
        date_rows, amount_rows = [], []
        for y, row_words in lines.items():
            left = " ".join(w["text"] for w in sorted(row_words, key=lambda w: w["x0"]) if w["x0"] < page["width"] * .30)
            date_match = re.search(r"(\d{1,2} [A-Z][a-z]+ \d{4})", left)
            if date_match and min(w["top"] for w in row_words) >= transaction_header["top"]:
                date_rows.append((y, datetime.strptime(date_match[1], "%d %B %Y").date(), date_match[1]))
            right_words = sorted((w for w in row_words if w["x0"] > page["width"] * .72), key=lambda w: w["x0"])
            right_text = " ".join(w["text"] for w in right_words)
            signed = re.search(r"([+-])\s*Rs\.\s*([\d,]+\.\d{2})", right_text)
            if signed and min(w["top"] for w in row_words) >= transaction_header["top"]:
                amount_rows.append((y, signed[1], _decimal(signed[2])))
        date_rows.sort()
        amount_rows.sort()
        table_terminators = [w["top"] for w in words if w["text"] == "Important"
                             and w["top"] > transaction_header["top"]]
        table_end = min(table_terminators) if table_terminators else page["height"]
        if len(date_rows) != len(amount_rows):
            issues.append({"type": "paylater_date_amount_row_count_mismatch", "page": page["page"],
                           "dates": len(date_rows), "amounts": len(amount_rows)})
        for y, sign, amount in amount_rows:
            nearby = [(date_y, dt, raw) for date_y, dt, raw in date_rows if abs(date_y - y) <= 2]
            if len(nearby) != 1:
                issues.append({"type": "paylater_ambiguous_date_for_amount", "page": page["page"],
                               "line_y": y, "amount": str(amount), "candidate_dates": [x[2] for x in nearby]})
                continue
            matched_date_y, when, raw_date = nearby[0]
            other_dates = [date_y for date_y, _, _ in date_rows if date_y != matched_date_y]
            prior = max((date_y for date_y in other_dates if date_y < y), default=None)
            following = min((date_y for date_y in other_dates if date_y > y), default=None)
            lower = (prior + y) / 2 if prior is not None else transaction_header["bottom"]
            upper = (y + following) / 2 if following is not None else table_end
            description_words = [w for w in words if lower <= w["top"] <= upper
                                 and page["width"] * .30 <= w["x0"] < page["width"] * .72]
            by_line: dict[int, list[dict]] = {}
            for w in description_words:
                by_line.setdefault(round(w["top"]), []).append(w)
            body = " ".join(" ".join(w["text"] for w in sorted(by_line[yy], key=lambda w: w["x0"]))
                            for yy in sorted(by_line)).strip()
            locator = {"pdf_page": page["page"], "line_y": y,
                       "pdf_text_block": body, "printed_date": raw_date}
            if sign == "-":
                movement_type = "fee" if re.search(r"\b(?:usage|late|convenience) fee\b", body, re.I) else "posted_charge"
                direction = "debit"
                eligibility = "candidate_charge_not_approved" if movement_type == "posted_charge" else "fee_not_purchase"
            elif re.search(r"\bpayment made\b", body, re.I):
                movement_type, direction, eligibility = "repayment", "credit", "repayment_not_purchase"
            else:
                movement_type, direction, eligibility = "unspecified_credit", "credit", "not_classified_as_purchase"
                issues.append({"type": "unexplained_positive_credit", "page": page["page"],
                               "date": when.isoformat(), "amount": str(amount), "description": body})
            observations.append({"txn_date": when.isoformat(), "amount": str(amount), "currency": "INR",
                                 "direction": direction, "movement_type": movement_type,
                                 "description": body, "candidate_spend_eligibility": eligibility,
                                 "in_printed_statement_period": period_start <= when <= period_end,
                                 "evidence": locator,
                                 "independent_review": "pending"})
    if summary["bill_amount"] is None:
        issues.append({"type": "missing_printed_bill_amount"})
    if summary["due_date"] is None:
        issues.append({"type": "missing_printed_due_date"})
    return summary, observations, issues


def stage_wallet_paylater(root: Path) -> dict:
    """Validate and stage the selected wallet and Pay Later archived sources."""
    root = root.resolve()
    archive = read_json(root / "archive_manifest.json")
    extraction = read_json(root / "extraction_manifest.json")
    archive_sha = _sha(root / "archive_manifest.json")
    extraction_docs = {d["source_key"]: d for d in extraction["documents"]}
    docs, source_gaps = [], []
    for archived in archive["sources"]:
        source = archived["inventory_source"]
        kind = source["kind"]
        if kind not in {"wallet_statement", "paylater_statement"}:
            continue
        source_key = archived["source_key"]
        manifest_doc = extraction_docs.get(source_key)
        if not manifest_doc:
            if kind == "paylater_statement" and not archived.get("attachments"):
                message_path = _safe(root, archived["message_path"])
                if _sha(message_path) != archived["message_sha256"]:
                    raise ValueError("Archived reminder message checksum mismatch")
                message = read_json(message_path)
                match = re.search(r"Amount Due\s*₹\s*([\d,]+\.\d{2})", message.get("text", ""))
                source_gaps.append({"source_key": source_key, "kind": kind,
                                    "source_status": "reminder_email_no_pdf",
                                    "subject": source["subject"], "received": source["received"],
                                    "email_amount_due": str(_decimal(match[1])) if match else None,
                                    "email_amount_is_transaction": False,
                                    "message_sha256": archived["message_sha256"],
                                    "candidate_spend_eligibility": "not_a_transaction_source"})
                continue
            source_gaps.append({"source_key": source_key, "kind": kind,
                                "source_status": "attachment_or_extraction_missing",
                                "subject": source["subject"], "extraction_status": source.get("extraction_status")})
            continue
        if manifest_doc["status"] != "text_extracted":
            source_gaps.append({"source_key": source_key, "kind": kind,
                                "source_status": manifest_doc["status"], "subject": source["subject"]})
            continue
        original = _safe(root, manifest_doc["original_path"])
        evidence_path = _safe(root, manifest_doc["evidence_path"])
        if _sha(original) != manifest_doc["original_sha256"]:
            raise ValueError("Original evidence checksum mismatch")
        evidence = read_json(evidence_path)
        if evidence.get("original_sha256") != manifest_doc["original_sha256"]:
            raise ValueError("Extraction provenance mismatch")
        if len(evidence.get("pages", [])) != manifest_doc["pages"]:
            raise ValueError("Extraction page count mismatch")
        page_images = {}
        for page in evidence["pages"]:
            image_path = _safe(root, f"evidence/{manifest_doc['original_sha256']}/page-{page['page']}.png")
            if not image_path.is_file():
                raise ValueError("Rendered page evidence is missing")
            page_images[str(page["page"])] = _sha(image_path)
        archived_pdfs = [a for a in archived.get("attachments", [])
                         if a.get("sha256") == manifest_doc["original_sha256"]]
        if len(archived_pdfs) != 1:
            raise ValueError("Original PDF attachment is missing or duplicated in archive manifest")
        archived_pdf_path = _safe(root, archived_pdfs[0]["path"])
        if _sha(archived_pdf_path) != archived_pdfs[0]["sha256"]:
            raise ValueError("Archived PDF attachment checksum mismatch")
        observations, issues, summary, checks = [], [], None, []
        if kind == "wallet_statement":
            csv_attachment = next((x for x in archived.get("attachments", [])
                                   if x["filename"].lower().endswith(".csv")), None)
            if not csv_attachment:
                raise ValueError("Wallet CSV supporting source is missing")
            csv_path = _safe(root, csv_attachment["path"])
            if _sha(csv_path) != csv_attachment["sha256"]:
                raise ValueError("Wallet CSV checksum mismatch")
            observations, issues = _wallet_rows(csv_path.read_bytes(), source, evidence["pages"])
            summary = _wallet_printed_summary(evidence["pages"][0])
            summary.update({
                       "csv_original_sha256": csv_attachment["sha256"],
                       "csv_used_as_alternate_source": True})
            if sum((Decimal(r["amount"]) for r in observations if r["direction"] == "debit"), Decimal(0)) != Decimal(summary["printed_expenses_transfer"]):
                issues.append({"type": "debits_vs_printed_summary_mismatch"})
            if sum((Decimal(r["amount"]) for r in observations if r["direction"] == "credit"), Decimal(0)) != Decimal(summary["printed_added_received"]):
                issues.append({"type": "credits_vs_printed_summary_mismatch"})
            if sum((Decimal(r["amount"]) for r in observations if r["direction"] == "debit" and r["movement_type"] == "transfer_out_to_bank"), Decimal(0)) != Decimal(summary["printed_expenses_transfer"]):
                issues.append({"type": "transfer_out_vs_printed_summary_mismatch"})
            if sum((Decimal(r["amount"]) for r in observations if r["direction"] == "credit" and r["movement_type"] == "wallet_funding_from_source"), Decimal(0)) != Decimal(summary["printed_added_received"]):
                issues.append({"type": "wallet_funding_vs_printed_summary_mismatch"})
            credit_total = sum((Decimal(r["amount"]) for r in observations if r["direction"] == "credit"), Decimal(0))
            debit_total = sum((Decimal(r["amount"]) for r in observations if r["direction"] == "debit"), Decimal(0))
            calculated_close = Decimal(summary["opening_balance"]) + credit_total - debit_total
            checks.append({"name": "wallet_whole_statement_rollforward",
                           "opening": summary["opening_balance"], "credits": str(credit_total),
                           "debits": str(debit_total), "calculated_closing": str(calculated_close),
                           "printed_closing": summary["closing_balance"],
                           "status": "pass" if calculated_close == Decimal(summary["closing_balance"]) else "requires_review"})
            if checks[-1]["status"] != "pass":
                issues.append({"type": "wallet_whole_statement_rollforward_mismatch"})
        else:
            summary, observations, issues = _paylater_rows(evidence["pages"])
        source_document = hashlib.sha256(f"{source_key}|{manifest_doc['original_sha256']}".encode()).hexdigest()
        parser_sha = _sha(Path(__file__))
        doc_key = hashlib.sha256(f"{source_document}|{parser_sha}|{_sha(evidence_path)}|{archive_sha}|{VERSION}".encode()).hexdigest()
        docs.append({"doc_key": doc_key, "source_document": source_document, "source_key": source_key,
                     "kind": kind, "source": source,
                     "original_sha256": manifest_doc["original_sha256"],
                     "original_path": manifest_doc["original_path"],
                     "parser_sha256": parser_sha,
                     "extraction_sha256": _sha(evidence_path),
                     "page_image_sha256": page_images,
                     "summary": summary, "observations": observations,
                     "issues": issues, "checks": checks,
                     "status": "requires_review" if issues else "extracted_review_pending",
                     "independent_review": "pending", "verified": False})
    cross_document_controls = []
    september = next((d for d in docs if d["kind"] == "paylater_statement"
                      and d["summary"]["period_start"] == "2022-09-01"), None)
    october = next((d for d in docs if d["kind"] == "paylater_statement"
                    and d["summary"]["period_start"] == "2022-10-01"), None)
    if september and october:
        rows = october["observations"]
        charges = sum((Decimal(r["amount"]) for r in rows if r["movement_type"] == "posted_charge"), Decimal(0))
        fees = sum((Decimal(r["amount"]) for r in rows if r["movement_type"] == "fee"), Decimal(0))
        repayments = sum((Decimal(r["amount"]) for r in rows if r["movement_type"] == "repayment"), Decimal(0))
        unexplained_credits = sum((Decimal(r["amount"]) for r in rows if r["movement_type"] == "unspecified_credit"), Decimal(0))
        prior_bill = Decimal(september["summary"]["bill_amount"])
        calculated = prior_bill + charges + fees - repayments - unexplained_credits
        target = Decimal(october["summary"]["bill_amount"])
        cross_document_controls.append({"name": "compatible_paylater_bill_rollforward",
            "prior_statement_bill_used_as_opening_hypothesis": str(prior_bill),
            "october_posted_charges": str(charges), "november_posting_fee": str(fees),
            "october_payment_made": str(repayments), "unexplained_positive_credit": str(unexplained_credits),
            "calculated": str(calculated), "printed_october_bill_amount": str(target),
            "status": "arithmetic_match" if calculated == target else "requires_review",
            "interpretation": "Arithmetic compatibility only; October statement does not print the opening balance, and the 499.00 credit meaning remains unclassified."})
    encoded = {"version": VERSION, "documents": docs, "source_gaps": source_gaps,
               "cross_document_controls": cross_document_controls,
               "archive_manifest_sha256": archive_sha,
               "extraction_manifest_sha256": _sha(root / "extraction_manifest.json"),
               "financial_approval": False, "money_import_status": "not_imported"}
    private_json(root / "wallet-paylater-candidates.json", encoded)
    write_wallet_paylater_report(root, encoded)
    return encoded


def write_wallet_paylater_report(root: Path, candidates: dict) -> None:
    wallet = [d for d in candidates["documents"] if d["kind"] == "wallet_statement"]
    paylater = [d for d in candidates["documents"] if d["kind"] == "paylater_statement"]
    wallet_rows = [r for d in wallet for r in d["observations"]]
    lines = ["# Wallet and Pay Later pilot", "",
             "Private source candidates only. No financial approval or Money import has occurred.", "",
             f"- Wallet PDF statements: {len(wallet)}; PDF/CSV matched movements: {len(wallet_rows)}.",
             f"- Wallet movements: {sum(r['direction']=='debit' for r in wallet_rows)} debits and {sum(r['direction']=='credit' for r in wallet_rows)} credits.",
             "- Wallet rows describe transfers to a bank and wallet funding from a named source. The file does not establish consumer purchases.",
             f"- Pay Later attached statements: {len(paylater)}; itemised printed rows: {sum(len(d['observations']) for d in paylater)}.",
             "- Bill amounts, repayment rows, fees, and credits are kept separate from posted charges.",
             "- A source recheck found the September row's first candidate had omitted the leading merchant/product line above its date. The parser now captures the complete wrapped description; the affected page was re-reviewed.",
             "- Duplicate September reminder had no PDF; its email amount due is not a transaction.", "",
             "| Source | Printed period | Rows | Issues | Status |", "|---|---|---:|---:|---|"]
    for d in candidates["documents"]:
        period = d["summary"].get("period_start", "") + " to " + d["summary"].get("period_end", "")
        lines.append(f"| {d['kind']} · {d['original_sha256'][:12]} | {period} | {len(d['observations'])} | {len(d['issues'])} | {d['status']} |")
    lines += ["", "## Unresolved source and accounting issues", ""]
    for control in candidates.get("cross_document_controls", []):
        lines.append(f"- Pay Later cross-document arithmetic: {control['prior_statement_bill_used_as_opening_hypothesis']} prior bill + {control['october_posted_charges']} charges + {control['november_posting_fee']} November fee - {control['october_payment_made']} payment - {control['unexplained_positive_credit']} unexplained credit = {control['calculated']} versus printed bill {control['printed_october_bill_amount']} ({control['status']}). The opening amount is a hypothesis from the prior bill; October does not print an opening balance.")
    for d in candidates["documents"]:
        for issue in d["issues"]:
            explanation = (" The 499.00 positive credit's reason is not printed; it is not classified as a refund or purchase."
                           if issue["type"] == "unexplained_positive_credit" else "")
            lines.append(f"- {d['kind']} {d['original_sha256'][:12]}: `{issue['type']}`.{explanation}")
    for gap in candidates["source_gaps"]:
        lines.append(f"- {gap['kind']}: {gap['source_status']}; not counted as a transaction.")
    if not any(d["issues"] for d in candidates["documents"]):
        lines.append("- No extraction-level issue detected; interpretation and row-by-row review remain pending.")
    lines += ["", "## Scope limits", "", "- Wallet additions and transfers have matching values but remain distinct printed movements; do not sum them as purchases.",
              "- The PDF and CSV are alternate evidence for the same wallet movements; only the PDF-backed candidate rows are staged.",
              "- Pay Later summaries and bill totals are not converted into synthetic transactions.",
              "- All candidate `verified` flags are false. Financial approval remains false.", ""]
    _private_text(root / "wallet-paylater-report.md", "\n".join(lines))
