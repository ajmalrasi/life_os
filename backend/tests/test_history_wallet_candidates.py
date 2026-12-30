import csv
import hashlib
import json
from pathlib import Path

import pytest

from app.services.history_wallet_candidates import _paylater_rows, stage_wallet_paylater


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def word(text, x, y, width=10):
    return {"text": text, "x0": x, "x1": x + width, "top": y, "bottom": y + 8}


def wallet_fixture(root: Path, *, csv_debit="100", pdf_missing_second=False):
    key = "source-wallet"
    pdf_path = root / "sources" / key / "wallet.pdf"
    csv_path = root / "sources" / key / "wallet.csv"
    for path in (pdf_path, csv_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"synthetic original pdf")
    rows = [
        ["05/10/2022 12:00:00", "Transferred to Bank", "Order #P2B", "111", "", csv_debit, "", "", "SUCCESS"],
        ["05/10/2022 12:01:00", "Added to wallet", "Paytm Order #ABC", "222", "", "", "100", "", "SUCCESS"],
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["Date", "Activity", "Source/Destination", "Wallet Txn ID", "Comment", "Debit", "Credit", "Transaction Breakup", "Status"])
        writer.writerows(rows)
    csv_hash, pdf_hash = sha(csv_path), sha(pdf_path)
    evidence_path = root / "evidence" / pdf_hash / "extraction.json"
    image_path = evidence_path.parent / "page-1.png"
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    first = "05 OCT 22 Sent from wallet to STATE BANK OF - Rs.100.00 Rs.0\nTransaction ID - 111\n12:00 PM"
    second = "05 OCT 22 Added to wallet from ICICI Bank + Rs.100.00 Rs.100.00\nTransaction ID - 222\n12:01 PM"
    text = "Wallet statement for 01 October 2022 to 31 October 2022\n" + first + "\n" + ("" if pdf_missing_second else second)
    words = [word("Opening", 49, 215), word("Closing", 523, 214),
             word("Expenses/Transfer", 210, 203, 96), word("Cashback", 363, 202),
             word("Added/Received", 210, 274, 76), word("Refund", 363, 275),
             word("Rs.0", 48, 187), word("Rs.0", 520, 187),
             word("Rs.100.00", 209, 181, 96), word("Rs.0", 362, 181),
             word("Rs.100.00", 210, 254, 96), word("Rs.0", 362, 254)]
    page = {"page": 1, "width": 700, "height": 900, "text": text, "words": words}
    image_path.write_bytes(b"synthetic rendered page")
    evidence_path.write_text(json.dumps({"original_sha256": pdf_hash, "pages": [page]}))
    source = {"kind": "wallet_statement", "subject": "wallet test", "received": "2022-11-09"}
    archive = {"selection": {"transaction_start": "2022-09-01", "transaction_end": "2022-11-30"},
               "sources": [{"source_key": key, "inventory_source": source,
                            "attachments": [{"filename": "wallet.pdf", "sha256": pdf_hash,
                                             "path": str(pdf_path.relative_to(root))},
                                            {"filename": "wallet.csv", "sha256": csv_hash,
                                             "path": str(csv_path.relative_to(root))}]}]}
    extraction = {"documents": [{"source_key": key, "source": source, "status": "text_extracted",
                                  "original_path": str(pdf_path.relative_to(root)),
                                  "original_sha256": pdf_hash, "pages": 1,
                                  "evidence_path": str(evidence_path.relative_to(root))}]}
    (root / "archive_manifest.json").write_text(json.dumps(archive))
    (root / "extraction_manifest.json").write_text(json.dumps(extraction))
    return pdf_path


def paylater_page():
    words = [word("Transactions", 72, 100, 55)]
    def add_row(date, y, description, sign, amount):
        day, month, year = date.split()
        words.extend([word(day, 76, y), word(month, 88, y, 30), word(year, 123, y, 30)])
        words.extend(word(token, 201 + i * 20, y, 20) for i, token in enumerate(description.split()))
        words.extend([word(sign, 454, y), word("Rs.", 465, y), word(amount, 486, y, 40)])
    add_row("03 October 2022", 130, "Store item", "-", "100.00")
    add_row("04 October 2022", 180, "Usage Fee", "-", "15.00")
    add_row("05 October 2022", 230, "Payment Made", "+", "100.00")
    add_row("06 October 2022", 280, "Adjustment", "+", "7.00")
    text = ("Statement Period : 01 October 2022 to 31 October 2022\n"
            "Statement Date 31 October 2022\nDue Date 05 November 2022\nBill Amount 22.00")
    return {"page": 1, "width": 600, "height": 600, "text": text, "words": words}


def test_paylater_signed_rows_are_distinct_from_fees_repayments_and_bill_summary():
    summary, rows, issues = _paylater_rows([paylater_page()])
    assert summary == {"period_start": "2022-10-01", "period_end": "2022-10-31",
                       "bill_amount": "22.00", "due_date": "2022-11-05",
                       "summary_is_transaction": False}
    assert [(r["movement_type"], r["direction"], r["amount"]) for r in rows] == [
        ("posted_charge", "debit", "100.00"), ("fee", "debit", "15.00"),
        ("repayment", "credit", "100.00"), ("unspecified_credit", "credit", "7.00")]
    assert rows[1]["in_printed_statement_period"] is True
    assert not any("Important Information" in r["description"] for r in rows)
    assert [i["type"] for i in issues] == ["unexplained_positive_credit"]


def test_single_edge_row_keeps_description_wrapped_above_date_by_more_than_25_points():
    words = [word("Transactions", 72, 80, 55),
             word("Flipkart", 201, 95, 40), word(":", 243, 95),
             word("Greeniche", 250, 95, 50), word("Ayurvedic", 201, 106, 50),
             word("Josh", 252, 106, 25), word("Plus", 280, 106, 25),
             word("19", 76, 130.2), word("September", 88, 130.2, 42),
             word("2022", 135, 130.2, 26), word("-", 457, 130.5),
             word("Rs.", 465, 130.5), word("269.00", 486, 130.5, 40),
             word("Important", 72, 160, 55)]
    page = {"page": 1, "width": 595, "height": 842, "words": words,
            "text": "Statement Period : 01 September 2022 to 30 September 2022\nDue Date 05 October 2022\nBill Amount 269.00"}
    _, rows, issues = _paylater_rows([page])
    assert rows[0]["description"] == "Flipkart : Greeniche Ayurvedic Josh Plus"
    assert rows[0]["evidence"]["printed_date"] == "19 September 2022"
    assert not issues


def test_pdf_csv_discrepancy_is_flagged_without_sign_or_amount_repair(tmp_path):
    wallet_fixture(tmp_path, csv_debit="101")
    result = stage_wallet_paylater(tmp_path)
    doc = result["documents"][0]
    issue = next(i for i in doc["issues"] if i["type"] == "pdf_csv_row_discrepancy")
    assert issue["pdf"]["amount"] == "100.00"
    assert issue["csv"]["amount"] == "101.00"
    assert doc["observations"][0]["amount"] == "100.00"
    assert doc["observations"][0]["csv_amount"] == "101.00"
    assert doc["observations"][0]["direction"] == "debit"


def test_repeated_equal_wallet_movements_keep_distinct_references_and_rerun_is_stable(tmp_path):
    wallet_fixture(tmp_path)
    first = stage_wallet_paylater(tmp_path)
    second = stage_wallet_paylater(tmp_path)
    rows = first["documents"][0]["observations"]
    assert len(rows) == 2
    assert [row["amount"] for row in rows] == ["100.00", "100.00"]
    assert [row["transaction_reference"] for row in rows] == ["111", "222"]
    assert [row["direction"] for row in rows] == ["debit", "credit"]
    assert first == second
    assert all(not document["verified"] for document in first["documents"])
    assert first["financial_approval"] is False


def test_corrupt_original_pdf_is_rejected(tmp_path):
    pdf_path = wallet_fixture(tmp_path)
    pdf_path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Original evidence checksum mismatch"):
        stage_wallet_paylater(tmp_path)


def test_pdf_missing_row_remains_an_explicit_issue(tmp_path):
    wallet_fixture(tmp_path, pdf_missing_second=True)
    result = stage_wallet_paylater(tmp_path)
    doc = result["documents"][0]
    assert len(doc["observations"]) == 2
    assert any(i["type"] == "csv_row_missing_from_pdf" for i in doc["issues"])
    assert doc["observations"][1]["evidence"]["pdf_page"] is None
