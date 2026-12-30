from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from app.mail.gmail_provider import GmailProvider, MailProviderError, MailRateLimitError
from app.mail.gog import GogCommandError
from app.mail.models import MailAttachment, MailMessage
from app.services.history_inventory import (
    IST, Inventory, bank_for, csv_cell, declared_period, describe_source, masked_suffix,
    read_json, source_kind,
)


def test_explicit_pagination_and_empty_mailbox_are_distinct_from_failures(monkeypatch):
    calls = []
    responses = [json.dumps({"messages": [{"id": "one"}], "nextPageToken": "p2"}),
                 json.dumps({"messages": [], "nextPageToken": None})]
    p = GmailProvider("owner@example.com")
    def run(args):
        calls.append(args)
        return responses.pop(0)
    monkeypatch.setattr(p, "_run", run)
    assert p.search_page("query") == ([{"id": "one"}], "p2")
    assert p.search_page("query", page_token="p2") == ([], None)
    assert calls[1][-2:] == ["--page", "p2"]
    assert "Asia/Kolkata" in calls[0]


@pytest.mark.parametrize("payload", ["", "{}", '{"messages":null}',
    '{"messages":[{}]}', '{"messages":[{"id":123}]}',
    '{"messages":[],"nextPageToken":8}', '[]', 'broken'])
def test_malformed_search_never_means_no_records(monkeypatch, payload):
    p = GmailProvider("owner@example.com")
    monkeypatch.setattr(p, "_run", lambda _: payload)
    with pytest.raises(MailProviderError):
        p.search_page("query")


def test_gmail_quota_error_is_retryable_and_not_empty_results(monkeypatch):
    p = GmailProvider("owner@example.com")
    def fail(*args, **kwargs):
        raise GogCommandError("rejected", stderr="403 rateLimitExceeded: Quota exceeded")
    monkeypatch.setattr(p.runner, "run", fail)
    with pytest.raises(MailRateLimitError):
        p.search_page("query")


def test_quota_retry_waits_and_keeps_the_same_page(tmp_path, monkeypatch):
    import app.services.history_inventory as module
    now = [1.0]
    waits = []
    monkeypatch.setattr(module.clock, "monotonic", lambda: now[0])
    def sleep(delay):
        waits.append(delay)
        now[0] += delay
    monkeypatch.setattr(module.clock, "sleep", sleep)
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    calls = []
    def read(*, page_token):
        calls.append(page_token)
        if len(calls) == 1:
            raise MailRateLimitError("quota")
        return ([{"id": "one"}], None)
    assert run._read("a", read, 3, page_token="saved-token") == ([{"id": "one"}], None)
    assert calls == ["saved-token", "saved-token"]
    assert sum(waits) == 60


class FakeProvider:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def search_page(self, query, *, page_token=None):
        self.calls.append((query, page_token))
        value = self.pages[page_token]
        if isinstance(value, Exception):
            raise value
        return value


def test_resume_continues_failed_page_without_losing_prior_rows(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    p = FakeProvider({None: ([{"id": "one"}], "p2"), "p2": MailProviderError("outage")})
    run.collect({"a": p})
    report = run.report()
    assert not report["search_complete"]
    assert report["unique_candidate_emails"] == 1
    p.pages["p2"] = ([{"id": "one"}, {"id": "two"}], None)
    restored = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    restored.collect({"a": p})
    report = restored.report()
    assert report["search_complete"]
    assert report["unique_candidate_emails"] == 2
    assert [token for _, token in p.calls] == [None, "p2", "p2"]
    restored.collect({"a": p})
    assert len(p.calls) == 3  # A completed inventory is idempotent.


def test_repeated_token_cannot_report_complete(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    p = FakeProvider({None: ([{"id": "one"}], "p2"), "p2": ([{"id": "two"}], "p2")})
    run.collect({"a": p})
    assert not run.report()["search_complete"]
    assert len(p.calls) == 2


def test_changed_query_cannot_reuse_old_pagination_or_claim_completion(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    p = FakeProvider({None: ([], None)})
    run.collect({"a": p})
    path = next((tmp_path / "pages").glob("*.json"))
    state = read_json(path)
    state["query"] = "different historical search"
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="Saved query differs"):
        run.collect({"a": p})
    assert not run.report()["search_complete"]


def test_independent_months_finish_when_one_page_fails_then_resume(tmp_path):
    import hashlib
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 10, 31), ("statements",))
    september_query = next(run.partitions())[3]
    class MultiMonth:
        failing = True
        def __init__(self):
            self.calls = []
        def search_page(self, query, *, page_token=None):
            self.calls.append((query, page_token))
            key = hashlib.sha256(query.encode()).hexdigest()[:10]
            if page_token is None:
                return [{"id": key + "-first"}], "second"
            if query == september_query and self.failing:
                raise MailProviderError("temporary failure")
            return [{"id": key + "-second"}], None
    p = MultiMonth()
    run.collect({"a": p})
    assert not run.report()["search_complete"]
    assert run.report()["unique_candidate_emails"] == 3
    assert sum(q != september_query for q, _ in p.calls) == 2
    p.failing = False
    run.collect({"a": p})
    assert run.report()["search_complete"]
    assert run.report()["unique_candidate_emails"] == 4
    assert sum(q != september_query for q, _ in p.calls) == 2


def test_sources_are_scoped_by_mailbox_and_dates_use_ist(tmp_path):
    run = Inventory(tmp_path, ["a", "b"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    providers = {a: FakeProvider({None: ([{"id": "same-id"}], None)}) for a in ("a", "b")}
    run.collect(providers)
    assert run.report()["unique_candidate_emails"] == 2
    query = providers["a"].calls[0][0]
    assert f"after:{int(datetime(2022, 9, 1, tzinfo=IST).timestamp()) - 1}" in query
    assert f"before:{int(datetime(2022, 10, 1, tzinfo=IST).timestamp())}" in query
    with pytest.raises(ValueError, match="another scope"):
        Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))


@pytest.mark.parametrize("sender,bank", [
    ("HDFC <alerts@hdfcbank.net>", "HDFC"), ("alerts@hdfcbank.bank.in", "HDFC"),
    ("Estatement <estatement@icicibank.com>", "ICICI"), ("x@axisbank.com", "Axis"),
    ("x@alerts.sbi.co.in", "SBI"), ("x@unionbankofindia.com", "Union"),
    ("x@evil-hdfcbank.net", ""), ("x@hdfcbank.net.attacker.test", ""),
])
def test_historical_domains_and_exact_domain_boundaries(sender, bank):
    assert bank_for(sender) == bank


@pytest.mark.parametrize("subject,files,kind,expected", [
    ("ICICI Bank Credit Card Statement for the period August 17 2022 to September 16 2022", [],
     "card_statement", ("2022-08-17", "2022-09-16", "subject_range_unverified")),
    ("HDFC Account Statement for the period 01-Jan-2022 TO 21-Jun-2026", [],
     "bank_statement", ("2022-01-01", "2026-06-21", "subject_range_unverified")),
    ("HDFC Credit Card Statement - September-2022", [], "card_statement",
     ("2022-09-01", "2022-09-30", "cycle_month_only")),
    ("AXIS BANK : Statement for September 2022", [], "bank_statement",
     ("2022-09-01", "2022-09-30", "subject_month_unverified")),
    ("E-account statement for your SBI account(s).", ["8603928470530092022.pdf"], "bank_statement",
     ("2022-09-01", "2022-09-30", "filename_month_unverified")),
    ("Your statement", [], "bank_statement", ("", "", "unknown")),
])
def test_declared_period_does_not_use_email_arrival(subject, files, kind, expected):
    assert declared_period(subject, files, kind) == expected


def test_partial_suffix_and_sbi_document_number_are_not_full_card_identity():
    msg = MailMessage("m", "Your BPCL SBI Card OCTANE Monthly Statement -Sep 2022",
                      "Statements@sbicard.com", "", "", "",
                      attachments=(MailAttachment("att", "8920852415575178_24092022.pdf"),))
    source = describe_source("a", {"id": "m", "date": "2022-09-25"}, msg)
    assert source.suffix == ""  # This numeric filename is not a PAN.
    msg = MailMessage("m", "Your Axis My Zone Credit Card Statement ending XX72 - September 2022",
                      "cc.statements@axisbank.com", "", "", "")
    source = describe_source("a", {"id": "m"}, msg)
    assert (source.suffix, source.suffix_length) == ("72", 2)
    assert source.extraction_status == "not_attempted"


def test_masked_card_identity_in_filenames_with_underscore_delimiters():
    assert masked_suffix("", ["4375XXXXXXXX8004_375319_Retail_HPCL_NORM.pdf"]) == "8004"
    assert masked_suffix("", ["3611XXXXXXXX19_19-09-2022.PDF"]) == "19"
    assert masked_suffix("", ["8920852415575178_24092022.pdf"]) == ""


def test_link_only_statement_is_visible_and_not_access_verified(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 11, 30), ("statements",))
    # One linked September statement; the later arrival must not become October coverage.
    meta = {"id": "m", "date": "2022-10-03", "from": "hdfcbanksmartstatement@hdfcbank.net",
            "subject": "HDFC Statement for September 2022"}
    p = FakeProvider({None: ([meta], None)})
    p.get_message = lambda mid: MailMessage(mid, meta["subject"], meta["from"], "", "View statement", "")
    run.collect({"a": p})
    run.inspect({"a": p})
    report = run.report()
    assert report["sources"][0]["access_status"] == "no_attachment_link_or_body_unverified"
    months = {row["month"]: row for row in report["coverage"]}
    assert months["2022-09"]["status"] == "period_source_declared"
    assert months["2022-10"]["status"] == "activity_unknown"
    assert all(not row["verified"] for row in report["coverage"])
    assert report["verified_spending"] is None
    assert (tmp_path / "inventory.json").stat().st_mode & 0o777 == 0o600
    assert (tmp_path.stat().st_mode & 0o777) == 0o700
    assert read_json(tmp_path / "scope.json")["scope"]["start"] == "2022-09-01"


def test_savings_stays_separate_from_card_and_broker_statements():
    assert source_kind("HDFC", "HDFC Bank Combined Email Statement for Sep-2022", "x@hdfcbank.net") == "bank_statement"
    assert source_kind("HDFC", "Transaction statement for Demat Account", "x@hdfcbank.net") == "other_statement"
    assert source_kind("HDFC", "HDFC Insta Jumbo Loan Statement", "x@hdfcbank.net") == "loan_statement"


def test_failed_message_inspection_stays_visible_and_retries(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    meta = {"id": "m", "from": "credit_cards@icicibank.com", "subject": "Credit Card Statement"}
    p = FakeProvider({None: ([meta], None)})
    calls = []
    def get(mid):
        calls.append(mid)
        if len(calls) == 1:
            raise MailProviderError("outage")
        return MailMessage(mid, meta["subject"], meta["from"], "", "", "")
    p.get_message = get
    run.collect({"a": p})
    run.inspect({"a": p})
    assert run.report()["inspection_failures"][0]["error"] == "MailProviderError"
    assert not run.report()["inspection_complete"]
    run.inspect({"a": p})
    report = run.report()
    assert not report["inspection_failures"]
    assert report["inspection_complete"]
    assert report["sources"][0]["period_basis"] == "unknown"
    run.inspect({"a": p})
    assert calls == ["m", "m"]


def test_csv_exports_do_not_execute_source_strings_as_formulas():
    assert csv_cell("=1+2") == "'=1+2"
    assert csv_cell("@malicious") == "'@malicious"
    assert csv_cell("Credit Card Statement") == "Credit Card Statement"
    assert csv_cell(10) == 10


def test_listing_alone_does_not_claim_statement_inspection_completed(tmp_path):
    run = Inventory(tmp_path, ["a"], date(2022, 9, 1), date(2022, 9, 30), ("statements",))
    p = FakeProvider({None: ([{"id": "m", "from": "credit_cards@icicibank.com",
                              "subject": "Credit Card Statement"}], None)})
    run.collect({"a": p})
    report = run.report()
    assert report["search_complete"]
    assert not report["inspection_complete"]
