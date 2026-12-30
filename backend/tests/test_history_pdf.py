from pathlib import Path

import pikepdf

from app.services.history_pdf import extract_pdf_evidence


def encrypted_pdf(path: Path):
    with pikepdf.new() as document:
        document.add_blank_page()
        document.save(path, encryption=pikepdf.Encryption(owner="owner", user="synthetic-secret", R=6))


def test_wrong_password_is_explicit_and_no_password_is_persisted(tmp_path):
    original = tmp_path / "original.pdf"
    encrypted_pdf(original)
    result = extract_pdf_evidence(original, ["wrong-password"], tmp_path / "evidence")
    assert result["status"] == "password_unavailable"
    assert not (tmp_path / "evidence/document.pdf").exists()
    assert "wrong-password" not in (tmp_path / "evidence/extraction.json").read_text()


def test_readable_blank_pdf_is_not_successful_transaction_extraction(tmp_path):
    original = tmp_path / "original.pdf"
    encrypted_pdf(original)
    before = original.read_bytes()
    result = extract_pdf_evidence(original, ["synthetic-secret"], tmp_path / "evidence")
    assert result["status"] == "no_text_needs_ocr"
    assert result["audit_status"] == "not_reviewed"
    assert len(result["pages"]) == 1
    assert original.read_bytes() == before
    assert "synthetic-secret" not in (tmp_path / "evidence/extraction.json").read_text()
    assert (tmp_path / "evidence/document.pdf").stat().st_mode & 0o777 == 0o600
