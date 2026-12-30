"""Extract private page evidence without treating text extraction as an audit."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from app.services.history_archive import sha256_file
from app.services.history_inventory import private_json

EXTRACTOR_VERSION = 1


def extract_pdf_evidence(original: Path, passwords: list[str], output: Path) -> dict:
    import pikepdf
    import pdfplumber

    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    output.chmod(0o700)
    result = {"version": EXTRACTOR_VERSION, "original_sha256": sha256_file(original),
              "status": "password_unavailable", "pages": [], "audit_status": "not_reviewed"}
    fd, temp_name = tempfile.mkstemp(prefix=".decrypted-", suffix=".pdf", dir=output)
    os.close(fd)
    temp = Path(temp_name)
    try:
        for password in dict.fromkeys(["", *passwords]):
            try:
                with pikepdf.open(original, password=password) as document:
                    document.save(temp)
                break
            except pikepdf.PasswordError:
                continue
        else:
            private_json(output / "extraction.json", result)
            return result
        destination = output / "document.pdf"
        os.replace(temp, destination)
        destination.chmod(0o600)
        result["decrypted_sha256"] = sha256_file(destination)
        with pdfplumber.open(destination) as document:
            for number, page in enumerate(document.pages, 1):
                result["pages"].append({"page": number, "width": page.width, "height": page.height,
                                        "text": page.extract_text() or "",
                                        "words": [{k: word[k] for k in ("text", "x0", "top", "x1", "bottom")}
                                                  for word in page.extract_words()]})
        result["status"] = "text_extracted" if any(p["text"].strip() for p in result["pages"]) else "no_text_needs_ocr"
    except Exception as exc:
        result["status"] = "extraction_failed"
        result["error_type"] = type(exc).__name__
    finally:
        temp.unlink(missing_ok=True)
    private_json(output / "extraction.json", result)
    return result
