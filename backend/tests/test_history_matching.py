import json
import hashlib

import pytest

from app.services.history_matching import build_matching, stage_matches


def _doc(kind, rows, *, bank="ICICI", key="doc"):
    return {"doc_key": key, "kind": kind, "bank": bank, "account_last4": "1234",
            "source": {"bank": bank, "label": f"{bank} card", "suffix": "1234"},
            "observations": rows}


def _wallet_row(date="2022-10-05", amount="5000.00", movement="wallet_funding_from_source",
                direction="credit", description="Added to wallet", row_text="Added to wallet from ICICI Bank"):
    return {"txn_date": date, "amount": amount, "currency": "INR", "direction": direction,
            "movement_type": movement, "description": description,
            "evidence": {"pdf_row_text": row_text}}


def _card_row(date="2022-10-05", amount="5217.50", direction="debit", description="PAYTM NOIDA IN", **extra):
    return {"txn_date": date, "amount": amount, "currency": "INR", "direction": direction,
            "description": description, "card_last4": "1234", **extra}


def _data(wallet_rows, card_rows=(), bank_rows=()):
    wallet = {"documents": [_doc("wallet_statement", wallet_rows, key="wallet-doc")]}
    card = {"documents": [_doc("card_statement", card_rows, key="card-doc")]}
    bank = {"documents": [_doc("bank_statement", bank_rows, key="bank-doc")]}
    return build_matching(card, bank, wallet)


def test_repeated_same_amount_competition_is_ambiguous_not_greedy():
    result = _data([_wallet_row(), _wallet_row()], [_card_row()])
    links = result["proposals"]
    assert len(links) == 2
    assert {link["status"] for link in links} == {"ambiguous_competing_candidates"}
    assert all(link["financial_approval"] is False for link in links)


def test_direction_currency_and_type_guards_prevent_false_links():
    result = _data([_wallet_row()], [
        _card_row(direction="credit"),
        _card_row(amount="5000.00", currency="USD"),
        _card_row(amount="5000.00", description="OTHER MERCHANT"),
    ])
    assert result["proposals"] == []


def test_exact_reference_instrument_amount_is_strong_proposal_but_not_approval():
    reference = "123456789012"
    wallet = _wallet_row(amount="5000.00")
    wallet["transaction_reference"] = reference
    wallet["evidence"]["counterparty_card_last4"] = "1234"
    card = _card_row(amount="5000.00", description=f"PAYTM REF {reference}")
    result = _data([wallet], [card])
    edge = result["proposals"][0]
    assert edge["evidence_strength"] == "strong_reference_instrument_amount"
    assert "explicit_instrument_match" in edge["basis"]
    assert edge["status"] == "unique_strong_proposal_review_required"
    assert edge["financial_approval"] is False
    assert result["financial_approval"] is False
    assert result["accepted_spending"] is False


def test_wallet_own_suffix_does_not_stand_in_for_counterparty_suffix():
    wallet = _wallet_row(amount="5000.00")
    wallet["transaction_reference"] = "123456789012"
    result = _data([wallet], [_card_row(amount="5000.00", description="PAYTM REF 123456789012")])
    assert result["proposals"][0]["evidence_strength"] == "weak_suggestion"


def test_wallet_funding_direction_guard():
    result = _data([_wallet_row(direction="debit")], [_card_row()])
    assert result["proposals"] == []


def test_date_boundary_is_bounded_and_reported():
    result = _data([_wallet_row()], [_card_row(date="2022-10-06")])
    assert result["proposals"] == []  # wallet-card matching requires same date
    bank = [{"txn_date": "2022-10-06", "amount": "5000.00", "currency": "INR",
             "direction": "credit", "description": "UPI CREDIT PAYTM", "account_last4": "1234"}]
    result = _data([_wallet_row(movement="transfer_out_to_bank", direction="debit")], bank_rows=bank)
    assert len(result["proposals"]) == 1
    assert result["proposals"][0]["date_delta_days"] == 1
    assert result["proposals"][0]["date_window_days"] == 1


def test_wallet_bank_name_does_not_justify_different_transfer_amount():
    bank = [{"txn_date": "2022-10-06", "amount": "11000.00", "currency": "INR",
             "direction": "credit", "description": "UPI CREDIT PAYTM", "account_last4": "1234"}]
    result = _data([_wallet_row(date="2022-10-05", amount="5000.00",
                                movement="transfer_out_to_bank", direction="debit")], bank_rows=bank)
    assert result["proposals"] == []


def test_equal_amount_date_does_not_merge_arbitrary_rows_or_card_debits():
    result = _data([_wallet_row()], [
        _card_row(amount="5000.00", description="OTHER MERCHANT"),
        _card_row(amount="5000.00", direction="credit", description="PAYTM CREDIT"),
    ])
    assert result["proposals"] == []


def test_malformed_or_overprecision_amounts_do_not_match():
    result = _data([_wallet_row(amount="NaN")], [_card_row()])
    assert result["proposals"] == []
    result = _data([_wallet_row(amount="5000.001")], [_card_row()])
    assert result["proposals"] == []


def test_paylater_499_credit_is_always_unresolved_without_direct_evidence():
    wallet = {"documents": [_doc("paylater_statement", [{
        "txn_date": "2022-10-03", "amount": "499.00", "currency": "INR", "direction": "credit",
        "movement_type": "unspecified_credit", "description": "Flipkart credit"
    }], key="paylater-doc")]}
    result = build_matching({"documents": []}, {"documents": []}, wallet)
    outcome = result["target_outcomes"][0]
    assert outcome["role"] == "paylater_unresolved_credit"
    assert "meaning" in outcome["reason"]
    assert outcome["financial_approval"] is False
    assert result["accounting_totals"] is None


def test_ids_and_snapshot_are_deterministic_and_input_tampering_is_rejected(tmp_path):
    files = {
        "card_candidates.json": {"documents": [_doc("card_statement", [_card_row()], key="c")]},
        "bank_candidates.json": {"documents": []},
        "wallet-paylater-candidates.json": {"documents": [_doc("wallet_statement", [_wallet_row()], key="w")]},
    }
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data))
    first = stage_matches(tmp_path)
    second = stage_matches(tmp_path)
    assert first["snapshot_sha256"] == second["snapshot_sha256"]
    assert first["observations"] == second["observations"]
    (tmp_path / "card_candidates.json").write_text(json.dumps({"documents": []}))
    with pytest.raises(ValueError, match="stale matching snapshot"):
        stage_matches(tmp_path)


def test_source_and_extraction_hash_mismatch_is_rejected(tmp_path):
    source = tmp_path / "sources" / "document.pdf"
    source.parent.mkdir()
    source.write_bytes(b"original source")
    archive = tmp_path / "archive_manifest.json"
    archive.write_text("{}")
    archive_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
    evidence_dir = tmp_path / "evidence" / hashlib.sha256(source.read_bytes()).hexdigest()
    evidence_dir.mkdir(parents=True)
    extraction = evidence_dir / "extraction.json"
    extraction.write_text("{}")
    document = _doc("card_statement", [_card_row()], key="c")
    document.update({"original_path": "sources/document.pdf",
                     "original_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                     "extraction_sha256": hashlib.sha256(extraction.read_bytes()).hexdigest()})
    files = {
        "card_candidates.json": {"documents": [document], "archive_manifest_sha256": archive_hash},
        "bank_candidates.json": {"documents": [], "archive_manifest_sha256": archive_hash},
        "wallet-paylater-candidates.json": {"documents": [], "archive_manifest_sha256": archive_hash},
    }
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data))
    stage_matches(tmp_path)
    source.write_bytes(b"tampered source")
    with pytest.raises(ValueError, match="original source hash mismatch"):
        stage_matches(tmp_path)
