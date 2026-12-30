#!/usr/bin/env python3
"""Extract page evidence from archived PDFs; no live ledger writes or model calls."""
from __future__ import annotations

import argparse
import os
import re
from collections import Counter
from pathlib import Path

from app.config import get_settings
from app.services.history_archive import sha256_file
from app.services.history_inventory import private_json, read_json
from app.services.history_pdf import EXTRACTOR_VERSION, extract_pdf_evidence
from app.services.pdf_unlock import parse_overrides, password_candidates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    args = parser.parse_args()
    root = args.archive_dir.expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    if root == repo or repo in root.parents:
        parser.error("Financial evidence must stay outside the repository")
    os.umask(0o077)
    archive = read_json(root / "archive_manifest.json")
    settings = get_settings()
    overrides = parse_overrides(settings.cc_pdf_password_overrides)
    # SBI explicitly documents last five digits of the registered mobile +
    # DDMMYY. The user's wallet filenames provide the mobile without logging it.
    mobile_numbers = {m[1] for source in archive["sources"]
                      if source["inventory_source"]["kind"] == "wallet_statement"
                      for attachment in source["attachments"]
                      for m in re.finditer(r"_(\d{10})(?:\.|_)", attachment["filename"])}
    documents, gaps = [], []
    for archived in archive["sources"]:
        source = archived["inventory_source"]
        bank = source["bank"].lower()
        key = bank + "_acct" if source["kind"] == "bank_statement" else bank
        passwords = password_candidates(settings.cc_owner_name, settings.cc_owner_dob, overrides, key)
        message = read_json(root / archived["message_path"]) if archived.get("message_path") else {}
        if (bank == "sbi" and source["kind"] == "bank_statement"
                and "last five digits" in message.get("text", "").lower()
                and "DDMMYY" in message.get("text", "") and settings.cc_owner_dob):
            passwords += [mobile[-5:] + settings.cc_owner_dob[:4] + settings.cc_owner_dob[-2:]
                          for mobile in mobile_numbers]
        pdf_count = 0
        for attachment in archived["attachments"]:
            if attachment.get("status") != "archived" or attachment.get("detected_type") != "pdf":
                continue
            pdf_count += 1
            original = (root / attachment["path"]).resolve()
            if not original.is_relative_to(root):
                raise ValueError("Evidence path escapes archive directory")
            entry = {"source_key": archived["source_key"], "source": source,
                     "original_path": attachment["path"], "filename": attachment["filename"],
                     "original_sha256": attachment["sha256"]}
            if sha256_file(original) != attachment["sha256"]:
                entry["status"] = "checksum_mismatch"
            else:
                destination = root / "evidence" / attachment["sha256"]
                existing = destination / "extraction.json"
                evidence = read_json(existing) if existing.exists() else {}
                clear = destination / "document.pdf"
                if not (evidence.get("version") == EXTRACTOR_VERSION
                        and evidence.get("original_sha256") == attachment["sha256"]
                        and evidence.get("status") == "text_extracted" and clear.exists()
                        and sha256_file(clear) == evidence.get("decrypted_sha256")):
                    evidence = extract_pdf_evidence(original, passwords, destination)
                entry.update({"status": evidence["status"], "pages": len(evidence["pages"]),
                              "evidence_path": str(existing.relative_to(root))})
            documents.append(entry)
            print(f"{source['bank'] or source['kind']} {source['message_id']}: {entry['status']}", flush=True)
        if not pdf_count:
            gaps.append({"source": source, "status": archived["status"],
                         "reason": "no_pdf_attachment", "message_path": archived.get("message_path")})
    result = {"version": EXTRACTOR_VERSION, "documents": documents, "source_gaps": gaps,
              "status_counts": dict(Counter(d["status"] for d in documents)),
              "audit_status": "not_reviewed", "money_import_status": "not_imported"}
    private_json(root / "extraction_manifest.json", result)
    print(result["status_counts"])
    return 1 if any(d["status"] != "text_extracted" for d in documents) else 0


if __name__ == "__main__":
    raise SystemExit(main())
