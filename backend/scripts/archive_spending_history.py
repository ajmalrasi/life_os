#!/usr/bin/env python3
"""Archive selected history evidence privately; never import into live Money."""
from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path

from app.config import get_settings
from app.mail.gmail_provider import GmailProvider
from app.services.history_archive import EvidenceArchive
from app.services.history_inventory import read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    if output == repo or repo in output.parents:
        parser.error("Original financial evidence must stay outside the repository")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    output.chmod(0o700)
    os.umask(0o077)
    with (output / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        selection = read_json(args.selection)
        settings = get_settings()
        providers = {s["account"]: GmailProvider(s["account"], settings.gog_keyring_password,
                                               settings.gog_bin, settings.gog_home or None)
                     for s in selection["sources"]}
        result = EvidenceArchive(output, providers).archive(selection, progress=lambda s: print(s, flush=True))
        failures = sum(s["status"] in {"download_failed", "message_read_failed"} for s in result["sources"])
        print(f"Archived selection: {len(result['sources'])} source messages; read/download failures: {failures}")
        return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
