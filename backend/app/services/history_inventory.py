"""Read-only source discovery. Counts and declared periods are NOT audited spend.

This module deliberately has no database, model, collector or parser imports.
It only lists mail and inspects statement message headers/attachment metadata.
Private checkpoints permit retries without changing the normal Money cursors.
"""
from __future__ import annotations

import calendar
import csv
import hashlib
import html
import json
import os
import re
import tempfile
import time as clock
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from urllib.parse import quote
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo

from app.mail.gmail_provider import MailRateLimitError

IST = ZoneInfo("Asia/Kolkata")
VERSION = 1
DOMAINS = {
    "HDFC": ("hdfcbank.net", "hdfcbank.com", "hdfcbank.bank.in"),
    "ICICI": ("icicibank.com", "icici.bank.in"),
    "Axis": ("axisbank.com", "axis.bank.in"),
    "SBI": ("sbicard.com", "alerts.sbi.co.in", "alerts.sbi.bank.in"),
    "Union": ("unionbankofindia.com", "ubi.bank.in"),
    "Paytm": ("paytm.com", "paytmbank.com"),
}
STATEMENTS = "{subject:statement subject:estatement subject:e-statement}"
ALL_BANKS = "{" + " ".join(f"from:{d}" for ds in DOMAINS.values() for d in ds) + "}"
# Broad discovery by design: these are bank-mail candidates, not confirmed alerts.
SEARCHES = {"statements": STATEMENTS, "bank_mail": ALL_BANKS}
INSPECT_KINDS = {"card_statement", "bank_statement", "wallet_statement",
                 "paylater_statement", "loan_statement", "unclassified_statement"}
MONTHS = {name.lower(): i for i in range(1, 13)
          for name in (calendar.month_name[i], calendar.month_abbr[i])}


def month_starts(start: date, through: date):
    current = start.replace(day=1)
    while current <= through:
        yield current
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)


def next_month(value: date) -> date:
    return (value.replace(day=28) + timedelta(days=4)).replace(day=1)


def private_json(path: Path, value: dict) -> None:
    """Atomic replace: a crash cannot advance a token without its message rows."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".inventory-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def csv_cell(value):
    # Source strings remain unchanged in JSON. Spreadsheet exports must not
    # execute a subject/sender supplied by an email as a formula.
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def masked_suffix(subject: str, filenames: list[str]) -> str:
    # Underscores delimit the masked account in bank filenames but are word
    # characters to regex \b. Use an explicit separator so XXXX8004_... works.
    matches = re.findall(r"[Xx*]{2,}(\d{2,4})(?=$|[^0-9A-Za-z])",
                         " ".join(filenames) + " " + subject)
    return max(matches, key=len) if matches else ""


def bank_for(sender: str) -> str:
    domain = parseaddr(sender)[1].lower().rsplit("@", 1)[-1]
    return next((bank for bank, domains in DOMAINS.items()
                 if any(domain == d or domain.endswith("." + d) for d in domains)), "")


def source_kind(bank: str, subject: str, sender: str) -> str:
    s, f = subject.lower(), parseaddr(sender)[1].lower()
    if "statement" not in s:
        return "bank_mail_candidate" if bank else "unrelated"
    if any(word in s for word in ("demat", "margin", "holding", "key fact")):
        return "other_statement"
    if "loan" in s:
        return "loan_statement"
    if "paylater" in s or "pay later" in s:
        return "paylater_statement"
    if bank == "Paytm" and "wallet" in s:
        return "wallet_statement"
    if ("credit card" in s or "sbicard.com" in f or "credit_cards@" in f
            or "cc.statements@" in f):
        return "card_statement"
    if bank:
        return "bank_statement"
    return "unclassified_statement"


def declared_period(subject: str, filenames: list[str], kind: str) -> tuple[str, str, str]:
    """Read declarations only. Never infer a statement period from arrival."""
    # Exact date ranges printed in the subject take precedence over month labels.
    date_forms = (
        (r"\d{2}-\d{2}-\d{4}", "%d-%m-%Y"),
        (r"\d{2}-[A-Za-z]{3}-\d{4}", "%d-%b-%Y"),
        (r"[A-Za-z]+ \d{1,2},? \d{4}", None),
    )
    for pattern, fmt in date_forms:
        matches = re.findall(pattern, subject)
        if len(matches) >= 2:
            try:
                ds = [datetime.strptime(x.replace(",", ""), fmt or "%B %d %Y").date()
                      for x in matches[:2]]
                if ds[0] <= ds[1]:
                    return ds[0].isoformat(), ds[1].isoformat(), "subject_range_unverified"
            except ValueError:
                pass
    m = re.search(r"\b([A-Za-z]+)[ -]+(20\d{2})\b", subject)
    if m and m[1].lower() in MONTHS:
        start = date(int(m[2]), MONTHS[m[1].lower()], 1)
        end = next_month(start) - timedelta(days=1)
        return start.isoformat(), end.isoformat(), (
            "cycle_month_only" if kind == "card_statement" else "subject_month_unverified")
    # SBI's YYYYMM statement period is not in its generic email subject; the
    # terminal DDMMYYYY in these filenames identifies the period-ending date.
    if kind == "bank_statement":
        for filename in filenames:
            m = re.search(r"(\d{8})\.pdf$", filename, re.I)
            if m:
                try:
                    end = datetime.strptime(m[1], "%d%m%Y").date()
                    if end.day == calendar.monthrange(end.year, end.month)[1]:
                        return end.replace(day=1).isoformat(), end.isoformat(), "filename_month_unverified"
                except ValueError:
                    pass
    return "", "", "unknown"


@dataclass
class Source:
    account: str
    message_id: str
    bank: str
    kind: str
    subject: str
    sender: str
    received: str
    label: str
    suffix: str
    suffix_length: int
    filenames: list[str]
    attachment_count: int
    declared_start: str
    declared_end: str
    period_basis: str
    access_status: str
    extraction_status: str = "not_attempted"
    accounting_status: str = "not_checked"


def describe_source(account: str, meta: dict, message) -> Source:
    subject, sender = message.subject, message.from_addr
    bank = bank_for(sender)
    kind = source_kind(bank, subject, sender)
    filenames = [a.filename for a in message.attachments]
    label = ""
    if bank == "HDFC" and kind == "card_statement":
        m = re.search(r"Your HDFC Bank\s*-\s*(.+?)\s+Statement", subject, re.I)
        label = m[1] if m else "HDFC card (product unknown)"
    elif bank == "Axis" and kind == "card_statement":
        label = re.sub(r"\s*Statement.*$", "", subject.removeprefix("Your "), flags=re.I)
    elif bank == "ICICI" and kind == "card_statement":
        products = [re.search(r"Retail_([^_.]+)", f, re.I) for f in filenames]
        label = "ICICI " + next((m[1] for m in products if m), "card (product unknown)")
    elif bank == "SBI" and kind == "card_statement":
        m = re.search(r"Your (.+?) Monthly Statement", subject, re.I)
        label = m[1] if m else "SBI card (product unknown)"
    else:
        label = f"{bank or 'Unknown issuer'} {kind.replace('_', ' ')}"
    # Keep partial suffixes explicit. Never turn XX70 into a guessed full last4,
    # and never interpret SBI's all-numeric document identifier as a card number.
    suffix = masked_suffix(subject, filenames)
    start, end, basis = declared_period(subject, filenames, kind)
    return Source(account, meta["id"], bank, kind, subject, sender,
                  meta.get("date", ""), label, suffix, len(suffix), filenames,
                  len(message.attachments), start, end, basis,
                  "attachment_metadata_found" if filenames else "no_attachment_link_or_body_unverified")


class Inventory:
    def __init__(self, output: Path, accounts: list[str], start: date, through: date,
                 kinds: tuple[str, ...] = ("statements", "bank_mail"), *,
                 search_interval_seconds: float = 0, message_interval_seconds: float = 0):
        if start > through or not accounts or any(k not in SEARCHES for k in kinds):
            raise ValueError("Invalid inventory scope")
        self.output = output.expanduser().resolve()
        self.output.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.output, 0o700)
        self.scope = {"version": VERSION, "accounts": sorted(set(accounts)),
                      "start": str(start), "through": str(through), "kinds": list(kinds)}
        scope_file = self.output / "scope.json"
        if scope_file.exists():
            saved = read_json(scope_file)
            if saved["scope"] != self.scope:
                raise ValueError("Output directory belongs to another scope; use a new directory")
            self.snapshot = saved["snapshot_epoch"]
        else:
            self.snapshot = int(datetime.now(timezone.utc).timestamp())
            private_json(scope_file, {"scope": self.scope, "snapshot_epoch": self.snapshot})
        self.start, self.through = start, through
        self.search_interval = max(0, search_interval_seconds)
        self.message_interval = max(0, message_interval_seconds)
        self._read_locks = {a: Lock() for a in self.scope["accounts"]}
        self._next_read = {a: 0.0 for a in self.scope["accounts"]}

    def _read(self, account, function, interval, *args, **kwargs):
        for attempt in range(3):
            # Recheck after every sleep: another reader may have received a
            # quota response and moved the shared account cooldown forward.
            while True:
                with self._read_locks[account]:
                    delay = self._next_read[account] - clock.monotonic()
                    if delay <= 0:
                        self._next_read[account] = clock.monotonic() + interval
                        break
                clock.sleep(min(delay, 30))
            try:
                return function(*args, **kwargs)
            except MailRateLimitError:
                if attempt == 2:
                    raise
                with self._read_locks[account]:
                    self._next_read[account] = max(self._next_read[account], clock.monotonic() + 60)

    def partitions(self):
        for account in self.scope["accounts"]:
            for month in month_starts(self.start, self.through):
                low = max(month, self.start)
                high = min(next_month(month), self.through + timedelta(days=1))
                lower = int(datetime.combine(low, time.min, IST).timestamp()) - 1
                upper = min(int(datetime.combine(high, time.min, IST).timestamp()), self.snapshot)
                for kind in self.scope["kinds"]:
                    query = f"{SEARCHES[kind]} after:{lower} before:{upper}"
                    key = hashlib.sha256(f"{account}|{month}|{kind}".encode()).hexdigest()
                    yield account, str(month)[:7], kind, query, self.output / "pages" / f"{key}.json"

    def collect(self, providers: dict, progress=lambda value: None):
        # Each partition has a separate atomic checkpoint; modest concurrency
        # avoids serializing years of independent read-only Gmail requests.
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda part: self._collect_partition(part, providers[part[0]], progress),
                          self.partitions()))

    def _collect_partition(self, partition, provider, progress):
        account, month, kind, query, path = partition
        state = read_json(path) if path.exists() else {
            "account": account, "month": month, "kind": kind, "query": query,
            "messages": {}, "next_token": None, "visited_tokens": [], "complete": False,
        }
        if state["query"] != query:
            raise ValueError("Saved query differs from this implementation; use a new scope directory")
        while not state["complete"]:
            try:
                token = state["next_token"]
                rows, following = self._read(account, provider.search_page, self.search_interval,
                                             query, page_token=token)
                if following and (following == token or following in state["visited_tokens"]):
                    raise ValueError("Pagination repeated a token; partition is incomplete")
                for row in rows:
                    state["messages"][row["id"]] = row
                state["visited_tokens"].append(token)
                state["next_token"] = following
                state["complete"] = not following
                state.pop("error", None)
                private_json(path, state)
            except Exception as exc:
                # Keep the prior durable page token and mark the scope incomplete.
                state["error"] = type(exc).__name__
                private_json(path, state)
                progress(f"{account} {month} {kind}: incomplete ({type(exc).__name__})")
                break
        progress(f"{account} {month} {kind}: {len(state['messages'])} candidates; "
                 f"{'searched' if state['complete'] else 'incomplete'}")

    def message_index(self):
        messages = {}
        partitions = []
        for account, month, kind, query, path in self.partitions():
            state = read_json(path) if path.exists() else {"complete": False, "messages": {}}
            mismatch = state.get("query", query) != query
            partitions.append({"account": account, "receipt_month": month, "query_kind": kind,
                               "complete": state["complete"] and not mismatch,
                               "count": len(state["messages"]),
                               "error": "query_mismatch" if mismatch else state.get("error", "")})
            for mid, meta in state["messages"].items():
                messages[(account, mid)] = meta
        return messages, partitions

    def inspection_path(self, account, mid):
        key = hashlib.sha256(f"{account}|{mid}".encode()).hexdigest()
        return self.output / "sources" / f"{key}.json"

    def inspect(self, providers: dict, progress=lambda value: None):
        messages, _ = self.message_index()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda entry: self._inspect_message(
                entry[0][0], entry[0][1], entry[1], providers[entry[0][0]], progress),
                messages.items()))

    def _inspect_message(self, account, mid, meta, provider, progress):
        kind = source_kind(bank_for(meta.get("from", "")), meta.get("subject", ""),
                           meta.get("from", ""))
        if kind not in INSPECT_KINDS:
            return
        path = self.inspection_path(account, mid)
        if path.exists() and "source" in read_json(path):
            return
        try:
            message = self._read(account, provider.get_message, self.message_interval, mid)
            if message is None:
                raise ValueError("Missing message")
            source = describe_source(account, meta, message)
            private_json(path, {"source": asdict(source)})
        except Exception as exc:
            private_json(path, {"account": account, "message_id": mid,
                                "error": type(exc).__name__})
        progress(f"statement metadata inspected: {account} {mid}")

    def report(self):
        messages, partitions = self.message_index()
        sources, failures, uninspected = [], [], []
        for (account, mid), meta in messages.items():
            path = self.inspection_path(account, mid)
            if path.exists():
                d = read_json(path)
                if "source" in d:
                    source = d["source"]
                    # Recompute derived identity hints from preserved metadata;
                    # metadata fixes never require another Gmail fetch.
                    source["suffix"] = masked_suffix(source["subject"], source["filenames"])
                    source["suffix_length"] = len(source["suffix"])
                    source["message_url"] = (
                        "https://mail.google.com/mail/u/?authuser=" + quote(account, safe="")
                        + "#all/" + quote(mid, safe=""))
                    sources.append(source)
                else:
                    failures.append(d)
            elif "statement" in meta.get("subject", "").lower():
                uninspected.append({"account": account, "message_id": mid,
                                    "kind": source_kind(bank_for(meta.get("from", "")),
                                                        meta.get("subject", ""), meta.get("from", ""))})
        sources.sort(key=lambda s: (s["bank"], s["label"], s["declared_end"], s["message_id"]))
        report = {"scope": self.scope, "snapshot_epoch": self.snapshot,
                  "search_complete": all(p["complete"] for p in partitions),
                  "unique_candidate_emails": len(messages), "partitions": partitions,
                  "sources": sources, "inspection_failures": failures,
                  "uninspected_statement_candidates": uninspected,
                  "inspection_complete": not failures and not any(
                      s["kind"] in INSPECT_KINDS for s in uninspected),
                  "source_counts": dict(Counter(s["kind"] for s in sources)),
                  "verified_spending": None,
                  "limitations": ["Metadata inventory only; PDF contents not extracted or audited.",
                                  "Source counts include resends and overlapping statements.",
                                  "Periods are declarations, not verified transaction coverage.",
                                  "Bank mail includes marketing, OTP and service notices.",
                                  "Gmail default search excludes Spam and Trash; deleted mail may be unavailable.",
                                  "No-source months do not imply zero spend or an active account."]}
        private_json(self.output / "inventory.json", report)
        if sources:
            with (self.output / "sources.csv").open("w") as out:
                os.chmod(out.name, 0o600)
                writer = csv.DictWriter(out, fieldnames=list(sources[0]))
                writer.writeheader()
                writer.writerows({k: csv_cell(v) for k, v in
                                  {**s, "filenames": " | ".join(s["filenames"])}.items()}
                                 for s in sources)
        lines = ["# Spending history source inventory", "",
                 f"Scope: {self.start} through {self.through} (IST).", "",
                 f"Source-fetch snapshot: {datetime.fromtimestamp(self.snapshot, IST).isoformat()}.", "",
                 f"Search: {'complete for configured queries' if report['search_complete'] else 'INCOMPLETE'}.",
                 f"Unique candidate emails: {len(messages)}.",
                 f"Statement messages inspected: {len(sources)}. Inspection failures: {len(failures)}.",
                 f"Metadata inspection complete for configured candidate types: {report['inspection_complete']}.",
                 "", "This is source discovery, not verified spending or proof of complete coverage.", "",
                 "| Issuer / candidate instrument | Kind | Emails | Earliest declaration | Latest declaration |",
                 "|---|---|---:|---|---|"]
        groups = {}
        for source in sources:
            groups.setdefault((source["account"], source["bank"], source["label"],
                               source["kind"], source["suffix"]), []).append(source)
        coverage = []
        for (account, bank, label, kind, suffix), rows in sorted(groups.items()):
            starts = [r["declared_start"] for r in rows if r["declared_start"]]
            ends = [r["declared_end"] for r in rows if r["declared_end"]]
            safe_label = html.escape(label).replace("|", " ").replace("\n", " ")
            safe_label += f" (suffix {suffix}, {len(suffix)} digits)" if suffix else " (identity unresolved)"
            lines.append(f"| {bank}: {safe_label} | {kind} | {len(rows)} | "
                         f"{min(starts) if starts else 'unknown'} | {max(ends) if ends else 'unknown'} |")
            for month in month_starts(self.start, self.through):
                last = next_month(month) - timedelta(days=1)
                matching = [r for r in rows if r["declared_start"] and
                            r["declared_start"] <= str(last) and r["declared_end"] >= str(month)]
                # No inference about account opening/closing or zero spending.
                status = "activity_unknown"
                if starts and min(starts) <= str(last) and max(ends) >= str(month):
                    status = "no_source_found_in_observed_span"
                if matching:
                    status = "cycle_source_declared" if kind == "card_statement" else "period_source_declared"
                if not report["search_complete"] and not matching:
                    status = "search_incomplete"
                coverage.append({"account": account, "bank": bank, "candidate_instrument": label,
                                 "suffix": suffix, "suffix_length": len(suffix), "kind": kind,
                                 "month": str(month)[:7], "status": status,
                                 "source_emails": len(matching), "verified": False})
        report["coverage"] = coverage
        private_json(self.output / "inventory.json", report)
        if coverage:
            with (self.output / "coverage.csv").open("w") as out:
                os.chmod(out.name, 0o600)
                writer = csv.DictWriter(out, fieldnames=list(coverage[0]))
                writer.writeheader()
                writer.writerows({k: csv_cell(v) for k, v in row.items()} for row in coverage)
        lines += ["", "Month-by-month candidate coverage: coverage.csv.",
                  "Source email links are in the message_url column of sources.csv.",
                  "Card cycle evidence is not full calendar-month coverage; adjacent cycles may be needed.",
                  "Missing declarations need document inspection before coverage can be assessed."]
        lines += ["", "## Limitations", ""] + [f"- {x}" for x in report["limitations"]]
        with (self.output / "report.md").open("w") as out:
            os.chmod(out.name, 0o600)
            out.write("\n".join(lines) + "\n")
        return report
