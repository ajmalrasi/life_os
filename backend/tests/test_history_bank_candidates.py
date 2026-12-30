import json
import sqlite3

import pytest

from app.services.history_archive import sha256_file
from app.services.history_bank_candidates import parse_bank, stage_banks


def word(text, x, y, width=30):
    return {"text": text, "x0": x, "x1": x + width, "top": y, "bottom": y + 8}


def sbi_page(*, bad_opening=False, remove_credit=False):
    words = [word("Credit", 397, 100), word("Debit", 468, 100), word("Balance", 532, 100)]
    words += [word("01-09-22", 19, 150), word("UPI/DR/222222222222/Shop/UPI", 62, 147, 210),
              word("20.00", 490, 150, 20), word("80.00", 560, 150, 20)]
    words += [word("02-09-22", 19, 170), word("UPI/CR/333333333333/Return/UPI", 62, 170, 210),
              word("50.00", 560, 170, 20)]
    if not remove_credit:
        words.append(word("30.00", 420, 170, 20))
    words.append(word("Your", 12, 190))
    text = ("SAVING ACCOUNT\nXXXXXXX1234\nINR\n"
            f"Yourn Oupllening nBualllance on 01-09-22: {'99.99' if bad_opening else '100.00'} null\n"
            "Your Closing Balance on 30-09-22: 50.00")
    # Change the second transaction into a debit while retaining its narrative:
    # the printed amount column, not the text or balance, determines direction.
    return {"page": 1, "width": 600, "height": 800, "text": text, "words": words}


def valid_page():
    page = sbi_page()
    # A genuine credit raises the balance to 110, regardless of column order.
    page["text"] = page["text"].replace("30-09-22: 50.00", "30-09-22: 110.00")
    next(w for w in page["words"] if w["text"] == "50.00")["text"] = "110.00"
    return page


def test_first_row_and_wrapped_narrative_preserved_without_balance_guess():
    result = parse_bank("sbi", [valid_page()])
    rows = result["observations"]
    assert result["account_last4"] == "1234"
    assert len(rows) == 2
    assert [r["direction"] for r in rows] == ["debit", "credit"]
    assert [r["amount"] for r in rows] == ["20.00", "30.00"]
    assert rows[0]["reference"] == "222222222222"
    assert rows[0]["description"] == "UPI/DR/222222222222/Shop/UPI"
    assert result["status"] == "automated_checks_passed_review_pending"


def test_balance_conflict_does_not_flip_printed_credit_into_debit():
    result = parse_bank("sbi", [sbi_page()])
    assert result["observations"][1]["direction"] == "credit"
    assert result["status"] == "requires_review"
    failures = [c for c in result["checks"] if c["status"] != "pass"]
    assert {c["name"] for c in failures} == {"running_balance", "whole_statement_rollforward"}


def test_missing_column_stays_visible_as_issue():
    result = parse_bank("sbi", [sbi_page(remove_credit=True)])
    assert len(result["observations"]) == 1
    assert any(i["type"] == "ambiguous_amount_columns" for i in result["issues"])
    assert result["status"] == "requires_review"


def test_placeholder_statement_is_missing_data_not_zero_activity():
    result = parse_bank("axis", [{"page": 1, "width": 600, "height": 800,
                                  "text": "NaD to NaD CUST_NAME INR 62.86", "words": []}])
    assert result["status"] == "requires_review"
    assert result["period_start"] is None
    assert any(i["type"] == "missing_transaction_table" for i in result["issues"])


@pytest.mark.parametrize("bank", ["axis", "icici"])
def test_opposite_column_orders_and_cash_first_row(bank):
    if bank == "axis":
        names = ("Withdrawals", "Deposits", "Balance")
        summary = ("Detailed Statement for a/c no. XXXXX1234 between 01-09-2022 to 30-09-2022\n"
                   "INR\nOpening Balance 0.00\nClosing Balance 30.00")
        x = (310, 380, 450)
        money_x = (330, 400, 480)
        amount_column = (1, 0)
        prefix = []
    else:
        names = ("DEPOSITS", "WITHDRAWALS", "BALANCE")
        summary = ("Statement of Transactions in Savings Account XXXXX1234 in INR for the period September 01, 2022 - September 30, 2022\n"
                   "Total: 50.00 20.00 30.00")
        x = (380, 450, 530)
        money_x = (390, 460, 550)
        amount_column = (0, 1)
        prefix = [word("01-09-2022", 20, 125, 45), word("B/F", 145, 125), word("0.00", 550, 125, 20)]
    words = [word(name, xx, 100) for name, xx in zip(names, x)] + prefix
    for i, (amount, balance, desc) in enumerate((("50.00", "50.00", "CASH DEPOSIT"), ("20.00", "30.00", "UPI/444444444444/SHOP"))):
        yy = 150 + i * 25
        words += [word("01-09-2022", 20, yy, 45), word(desc, 145, yy, 120),
                  word(amount, money_x[amount_column[i]], yy, 20), word(balance, money_x[2], yy, 20)]
    words.append(word("Closing" if bank == "axis" else "Total:", 84, 200))
    result = parse_bank(bank, [{"page": 1, "width": 600, "height": 800, "text": summary, "words": words}])
    assert [r["direction"] for r in result["observations"]] == ["credit", "debit"]
    assert result["status"] == "automated_checks_passed_review_pending"


def test_same_amount_rows_are_not_deduplicated():
    page = valid_page()
    words = page["words"]
    words[:] = [w for w in words if w["text"] != "Your"]
    words += [word("03-09-22", 19, 190), word("UPI/DR/555555555555/Shop/UPI", 62, 190, 210),
              word("20.00", 490, 190, 20), word("90.00", 560, 190, 20), word("Your", 12, 210)]
    page["text"] = page["text"].replace("30-09-22: 110.00", "30-09-22: 90.00")
    result = parse_bank("sbi", [page])
    assert len(result["observations"]) == 3
    assert result["status"] == "automated_checks_passed_review_pending"


def test_one_paisa_source_difference_is_not_silently_rounded():
    page = valid_page()
    page["text"] = page["text"].replace("100.00", "99.99")
    result = parse_bank("sbi", [page])
    failure = next(c for c in result["checks"] if c["name"] == "running_balance")
    assert failure["difference"] == "-0.01"
    assert result["opening_balance"] == "99.99"


def test_opening_balance_label_is_not_in_first_transaction_description():
    page = valid_page()
    page["words"] += [word("nBualllance", 62, 130), word("100.00", 184, 130)]
    result = parse_bank("sbi", [page])
    assert result["observations"][0]["description"] == "UPI/DR/222222222222/Shop/UPI"


def make_archive(root):
    original = root / "original.pdf"
    original.write_bytes(b"synthetic bank statement")
    sha = sha256_file(original)
    (root / "evidence.json").write_text(json.dumps({"original_sha256": sha, "pages": [valid_page()]}))
    (root / "extraction_manifest.json").write_text(json.dumps({"documents": [{
        "source": {"kind": "bank_statement", "bank": "SBI", "message_id": "synthetic"},
        "source_key": "a:synthetic", "status": "text_extracted", "original_path": "original.pdf",
        "original_sha256": sha, "evidence_path": "evidence.json"}]}))
    (root / "archive_manifest.json").write_text(json.dumps({"selection": {
        "transaction_start": "2022-09-01", "transaction_end": "2022-11-30"}}))


def test_staging_keeps_versions_and_current_view_without_approval(tmp_path):
    make_archive(tmp_path)
    first = stage_banks(tmp_path)
    stage_banks(tmp_path)
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM bank_candidate_documents").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM current_bank_candidate_observations").fetchone()[0] == 2
        assert db.execute("SELECT sum(verified) FROM bank_candidate_documents").fetchone()[0] == 0
    evidence = tmp_path / "evidence.json"
    data = json.loads(evidence.read_text())
    data["pages"][0]["text"] += "\nExtraction revision"
    evidence.write_text(json.dumps(data))
    second = stage_banks(tmp_path)
    assert first["documents"][0]["doc_key"] != second["documents"][0]["doc_key"]
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM bank_candidate_documents").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM current_bank_candidate_observations").fetchone()[0] == 2


def test_staging_rejects_changed_original(tmp_path):
    make_archive(tmp_path)
    (tmp_path / "original.pdf").write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        stage_banks(tmp_path)


def test_removed_sources_do_not_linger_in_current_snapshot(tmp_path):
    make_archive(tmp_path)
    stage_banks(tmp_path)
    (tmp_path / "extraction_manifest.json").write_text(json.dumps({"documents": []}))
    stage_banks(tmp_path)
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM bank_candidate_observations").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM current_bank_candidate_observations").fetchone()[0] == 0


def test_staging_rejects_evidence_path_outside_archive(tmp_path):
    make_archive(tmp_path)
    manifest = tmp_path / "extraction_manifest.json"
    data = json.loads(manifest.read_text())
    data["documents"][0]["evidence_path"] = "../outside.json"
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="escapes"):
        stage_banks(tmp_path)
