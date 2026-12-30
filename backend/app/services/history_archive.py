"""Private, resumable evidence archive. No database or model calls."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from app.mail.gmail_provider import MailRateLimitError
from app.services.history_inventory import private_json, read_json


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_key(account: str, mid: str) -> str:
    return hashlib.sha256(f"{account}|{mid}".encode()).hexdigest()


class EvidenceArchive:
    def __init__(self, root: Path, providers: dict, *, interval: float = 0.3):
        self.root = root.expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        self.providers = providers
        self.interval = interval

    def _read(self, function, *args):
        for attempt in range(3):
            time.sleep(self.interval)
            try:
                return function(*args)
            except MailRateLimitError:
                if attempt == 2:
                    raise
                time.sleep(30)
                time.sleep(30)

    def archive(self, selection: dict, progress=lambda value: None) -> dict:
        sources = []
        for source in selection["sources"]:
            key = source_key(source["account"], source["message_id"])
            directory = self.root / "sources" / key
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            state_file = directory / "archive.json"
            state = read_json(state_file) if state_file.exists() else {
                "source_key": key, "inventory_source": source, "attachments": [],
            }
            provider = self.providers[source["account"]]
            try:
                message_file = directory / "message.json"
                if (message_file.exists() and state.get("message_sha256")
                        and sha256_file(message_file) == state["message_sha256"]):
                    message = read_json(message_file)
                else:
                    fetched = self._read(provider.get_message, source["message_id"])
                    if fetched is None:
                        raise ValueError("Missing message")
                    message = asdict(fetched)
                    private_json(message_file, message)
                    state["message_sha256"] = sha256_file(message_file)
                state["message_path"] = str(message_file.relative_to(self.root))
                previous = {a["attachment_id"]: a for a in state["attachments"]}
                attachments = []
                for attachment in message["attachments"]:
                    aid = attachment["attachment_id"]
                    entry = previous.get(aid, {**attachment, "status": "pending"})
                    if (entry.get("path") and (self.root / entry["path"]).exists()
                            and sha256_file(self.root / entry["path"]) == entry.get("sha256")):
                        attachments.append(entry)
                        continue
                    try:
                        fd, name = tempfile.mkstemp(prefix=".download-", dir=directory)
                        os.close(fd)
                        tmp = Path(name)
                        try:
                            downloaded = self._read(provider.download_attachment,
                                                    source["message_id"], aid, str(tmp))
                            if not downloaded or not tmp.stat().st_size:
                                raise ValueError("Empty attachment download")
                            digest = sha256_file(tmp)
                            with tmp.open("rb") as stream:
                                header = stream.read(1024)
                            is_pdf = b"%PDF-" in header
                            destination = directory / (digest + (".pdf" if is_pdf else ".bin"))
                            os.replace(tmp, destination)
                            destination.chmod(0o600)
                            entry = {**attachment, "sha256": digest,
                                     "path": str(destination.relative_to(self.root)),
                                     "bytes": destination.stat().st_size,
                                     "detected_type": "pdf" if is_pdf else "other",
                                     "status": "archived", "downloaded_at": datetime.now(timezone.utc).isoformat()}
                        finally:
                            tmp.unlink(missing_ok=True)
                    except Exception as exc:
                        entry = {**attachment, "status": "download_failed", "error_type": type(exc).__name__}
                    attachments.append(entry)
                    state["attachments"] = attachments + [a for a in state["attachments"]
                                                          if a["attachment_id"] not in {x["attachment_id"] for x in attachments}]
                    private_json(state_file, state)
                state["attachments"] = attachments
                state["status"] = ("no_attachment_body_or_link_only" if not attachments
                                   else "download_failed" if any(a["status"] != "archived" for a in attachments)
                                   else "archived")
                state.pop("error_type", None)
            except Exception as exc:
                state["status"] = "message_read_failed"
                state["error_type"] = type(exc).__name__
            private_json(state_file, state)
            sources.append(state)
            progress(f"{source['bank'] or source['kind']} {source['message_id']}: {state['status']}")
        result = {"version": 1, "selection": {k: v for k, v in selection.items() if k != "sources"},
                  "sources": sources, "accounting_status": "not_audited"}
        private_json(self.root / "archive_manifest.json", result)
        return result
