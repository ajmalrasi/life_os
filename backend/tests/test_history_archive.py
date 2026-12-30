from dataclasses import replace

from app.mail.models import MailAttachment, MailMessage
from app.services.history_archive import EvidenceArchive, sha256_file


class Reader:
    def __init__(self, content=b"%PDF-1.7\noriginal encrypted bytes"):
        self.content = content
        self.message_reads = self.downloads = 0
        self.message = MailMessage("m", "Statement", "bank@example.com", "", "body", "<p>body</p>",
                                   attachments=(MailAttachment("a", "../../statement.pdf", "application/pdf"),))

    def get_message(self, mid):
        self.message_reads += 1
        return self.message

    def download_attachment(self, mid, aid, path):
        from pathlib import Path
        self.downloads += 1
        Path(path).write_bytes(self.content)
        return True


def selection(account="a"):
    return {"sources": [{"account": account, "message_id": "m", "bank": "HDFC", "kind": "card_statement"}]}


def test_archive_preserves_exact_bytes_and_safe_paths_and_resumes(tmp_path):
    reader = Reader()
    archive = EvidenceArchive(tmp_path, {"a": reader}, interval=0)
    result = archive.archive(selection())
    item = result["sources"][0]["attachments"][0]
    path = tmp_path / item["path"]
    assert path.read_bytes() == reader.content
    assert sha256_file(path) == item["sha256"]
    assert path.resolve().is_relative_to(tmp_path)
    assert item["filename"] == "../../statement.pdf"  # Name retained as evidence, never a filesystem path.
    assert path.stat().st_mode & 0o777 == 0o600
    archive.archive(selection())
    assert (reader.message_reads, reader.downloads) == (1, 1)


def test_corrupted_cached_attachment_is_refetched(tmp_path):
    reader = Reader()
    archive = EvidenceArchive(tmp_path, {"a": reader}, interval=0)
    result = archive.archive(selection())
    path = tmp_path / result["sources"][0]["attachments"][0]["path"]
    path.write_bytes(b"corrupt")
    result = archive.archive(selection())
    assert reader.downloads == 2
    assert path.read_bytes() == reader.content
    assert result["sources"][0]["status"] == "archived"


def test_body_only_source_is_not_a_successful_document_download(tmp_path):
    reader = Reader()
    reader.message = replace(reader.message, attachments=())
    result = EvidenceArchive(tmp_path, {"a": reader}, interval=0).archive(selection())
    assert result["sources"][0]["status"] == "no_attachment_body_or_link_only"
    assert reader.downloads == 0
    assert result["accounting_status"] == "not_audited"


def test_empty_download_stays_failed_and_can_be_retried(tmp_path):
    reader = Reader(b"")
    archive = EvidenceArchive(tmp_path, {"a": reader}, interval=0)
    result = archive.archive(selection())
    assert result["sources"][0]["status"] == "download_failed"
    reader.content = b"%PDF-1.7\ncorrect retry"
    result = archive.archive(selection())
    assert result["sources"][0]["status"] == "archived"
    assert reader.downloads == 2


def test_same_message_id_in_different_mailboxes_has_separate_evidence(tmp_path):
    a, b = Reader(), Reader(b"%PDF-1.7\ndifferent evidence")
    result = EvidenceArchive(tmp_path, {"a": a, "b": b}, interval=0).archive(
        {"sources": selection("a")["sources"] + selection("b")["sources"]})
    assert result["sources"][0]["source_key"] != result["sources"][1]["source_key"]
    assert result["sources"][0]["attachments"][0]["sha256"] != result["sources"][1]["attachments"][0]["sha256"]
