#!/usr/bin/env python3
"""Read-only Gmail inventory. Run with PYTHONPATH=backend; output stays private."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from app.services.history_inventory import Inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", action="append", required=True)
    parser.add_argument("--since", type=date.fromisoformat, default=date(2022, 9, 1))
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--statements-only", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--search-interval", type=float, default=3.0,
                        help="Minimum seconds between search pages per mailbox (default: 3)")
    parser.add_argument("--message-interval", type=float, default=0.2,
                        help="Minimum seconds between message reads per mailbox (default: 0.2)")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    output = args.output_dir.expanduser().resolve()
    if output == root or root in output.parents:
        parser.error("Private mail inventory must be outside the repository")
    inventory = Inventory(output, args.account, args.since, args.through,
                          ("statements",) if args.statements_only else ("statements", "bank_mail"),
                          search_interval_seconds=args.search_interval,
                          message_interval_seconds=args.message_interval)
    if not args.report_only:
        from app.config import get_settings
        from app.mail.factory import provider_for_address
        settings = get_settings()
        providers = {a: provider_for_address(settings, a) for a in args.account}
        inventory.collect(providers, progress=lambda s: print(s, flush=True))
        inventory.inspect(providers, progress=lambda s: print(s, flush=True))
    report = inventory.report()
    print(f"Report: {output / 'report.md'}")
    print(f"Search complete: {report['search_complete']}; "
          f"statement messages inspected: {len(report['sources'])}; "
          f"inspection failures: {len(report['inspection_failures'])}")
    return 0 if report["search_complete"] and report["inspection_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
