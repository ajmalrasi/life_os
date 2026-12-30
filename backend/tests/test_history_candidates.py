from decimal import Decimal
import json
import sqlite3

from app.services.history_archive import sha256_file
from app.services.history_candidates import card_controls, locate_rows, stage_cards
from app.services.statement_parsers.hdfc import HdfcStatementParser
from tests.test_history_card_formats import LEGACY


def make_evidence(root):
    original = root / "original.pdf"
    original.write_bytes(b"synthetic evidence fixture")
    sha = sha256_file(original)
    evidence = root / "evidence.json"
    evidence.write_text(json.dumps({"original_sha256": sha, "pages": [{"page": 1, "text": LEGACY}]}))
    source = {"bank": "HDFC", "kind": "card_statement", "message_id": "m", "account": "a", "label": "Synthetic HDFC"}
    manifest = {"source_gaps": [], "documents": [{"source": source, "status": "text_extracted", "source_key": "a:m", "pages": 1,
                               "original_sha256": sha, "original_path": "original.pdf",
                               "evidence_path": "evidence.json", "filename": "synthetic.pdf"}]}
    (root / "extraction_manifest.json").write_text(json.dumps(manifest))
    (root / "archive_manifest.json").write_text(json.dumps({"sources": [], "selection": {
        "transaction_start": "2022-09-01", "transaction_end": "2022-11-30"}}))


def test_repeated_same_day_purchases_have_distinct_evidence_locations():
    parsed = HdfcStatementParser().parse(LEGACY)
    located, unmatched = locate_rows([{"page": 1, "text": LEGACY}], parsed.line_items)
    assert located[0] != located[1]
    assert all(x is not None for x in located)
    assert len(unmatched) == 2  # Auxiliary tables remain visible; not counted as purchases.


def test_controls_report_differences_without_creating_an_adjustment():
    parsed = HdfcStatementParser().parse(LEGACY)
    checks = card_controls("hdfc", LEGACY, parsed)
    assert all(c["status"] == "pass" for c in checks)
    parsed.line_items.pop()
    checks = card_controls("hdfc", LEGACY, parsed)
    failed = next(c for c in checks if c["name"] == "itemised_balance_rollforward")
    assert failed["status"] == "requires_review"
    assert Decimal(failed["difference"]) == Decimal("-500.00")
    assert len(parsed.line_items) == 3


def test_private_sql_staging_is_idempotent_and_does_not_mark_verified(tmp_path):
    make_evidence(tmp_path)
    first = stage_cards(tmp_path)
    stage_cards(tmp_path)
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM candidate_documents").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM current_candidate_observations").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM current_in_scope_candidate_observations").fetchone()[0] == 1
        assert db.execute("SELECT sum(verified) FROM candidate_documents").fetchone()[0] == 0
    assert all(row["independent_review"] == "pending" for row in first["documents"][0]["observations"])


def test_new_extraction_version_keeps_history_but_current_view_does_not_double_count(tmp_path):
    make_evidence(tmp_path)
    stage_cards(tmp_path)
    evidence = tmp_path / "evidence.json"
    data = json.loads(evidence.read_text())
    data["pages"][0]["text"] += "\nA source extraction correction"
    evidence.write_text(json.dumps(data))
    stage_cards(tmp_path)
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM candidate_documents").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM candidate_observations").fetchone()[0] == 8
        assert db.execute("SELECT count(*) FROM current_candidate_observations").fetchone()[0] == 4


def test_removed_source_leaves_version_history_but_no_current_rows(tmp_path):
    make_evidence(tmp_path)
    stage_cards(tmp_path)
    manifest = tmp_path / "extraction_manifest.json"
    data = json.loads(manifest.read_text())
    data["documents"] = []
    manifest.write_text(json.dumps(data))
    stage_cards(tmp_path)
    with sqlite3.connect(tmp_path / "pilot-candidates.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM candidate_observations").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM current_candidate_observations").fetchone()[0] == 0
