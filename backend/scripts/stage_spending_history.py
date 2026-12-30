#!/usr/bin/env python3
"""Stage private source candidates and matching proposals; no production connection."""
import argparse
import os
from pathlib import Path
from app.services.history_candidates import stage_cards


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", required=True, type=Path)
    parser.add_argument("--kind", choices=("cards", "banks", "wallet-paylater", "matches", "all"), default="cards")
    args = parser.parse_args()
    root = args.archive_dir.expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    if root == repo or repo in root.parents:
        parser.error("Private history candidates must stay outside the repository")
    os.umask(0o077)
    if args.kind in ("cards", "all"):
        result = stage_cards(root)
        print(f"Staged {len(result['documents'])} card documents and "
              f"{sum(len(d['observations']) for d in result['documents'])} candidate rows; all remain unverified")
    if args.kind in ("banks", "all"):
        from app.services.history_bank_candidates import stage_banks
        result = stage_banks(root)
        print(f"Staged {len(result['documents'])} bank documents and "
              f"{sum(len(d['observations']) for d in result['documents'])} candidate rows; all remain unverified")

    if args.kind in ("wallet-paylater", "all"):
        from app.services.history_wallet_candidates import stage_wallet_paylater
        result = stage_wallet_paylater(root)
        print(f"Staged {len(result['documents'])} wallet/Pay Later documents and "
              f"{sum(len(d['observations']) for d in result['documents'])} source rows; all remain unverified")

    if args.kind in ("matches", "all"):
        from app.services.history_matching import stage_matches
        stage_matches(root)
        print("Staged cross-source matching proposals; all remain unapproved")


if __name__ == "__main__":
    main()
