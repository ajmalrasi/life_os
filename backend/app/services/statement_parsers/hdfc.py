"""HDFC credit-card statement parser (Diners Privilege, Tata Neu Plus, ...).

Line item shapes (text extracted via pdfplumber):

    20/05/2026| 12:29 UPI-SHIHAB K P C 156.00 l                      (debit)
    24/05/2026| 15:37 EVERSUB INDIA PRIVATELCALICUT + 12 C 576.00 l  (debit, +12 points)
    30/05/2026| 09:34 BPPY CC PAYMENT DP0161... + C 17,843.00 l      (credit: bare "+")
    08/06/2026 | 15:30 CURSOR, AI POWERED IDE83... USD 23.60 + 44 C 2,259.96 l
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from app.services.statement_parsers.base import ParsedStatement, StatementTxn

_LINE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s*\|\s*(\d{2}:\d{2})\s+(.+?)\s+C\s?([\d,]+\.\d{2})\s*l?\s*$",
    re.M,
)
_POINTS_TAIL = re.compile(r"\s*\+\s*\d+\s*$")
_LEGACY_LINE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+(.+?)\s+([\d,]+\.\d{2})\s*(Cr)?\s*$", re.I
)


def _d(raw: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(raw, fmt).date()
    except ValueError:
        return None


class HdfcStatementParser:
    bank = "hdfc"
    gmail_query = "from:Emailstatements.cards@hdfcbank.bank.in has:attachment"

    def parse(self, text: str, filename: str = "") -> ParsedStatement:
        if re.search(r"Statement Date:\s*\d{2}/\d{2}/\d{4}", text):
            return self._parse_legacy(text)
        m = re.search(r"^(.*?Credit Card) Statement", text)
        label = ("HDFC " + m.group(1).replace("HDFC Bank", "").strip()) if m else "HDFC Card"

        m = re.search(r"Credit Card No\. [\dX]+?(\d{4})\b", text)
        last4 = m.group(1) if m else None

        m = re.search(r"Statement Date (\d{2} \w{3}, \d{4})", text)
        stmt_date = _d(m.group(1), "%d %b, %Y") if m else None

        period_start = period_end = None
        m = re.search(r"Billing Period (\d{2} \w{3}, \d{4}) - (\d{2} \w{3}, \d{4})", text)
        if m:
            period_start = _d(m.group(1), "%d %b, %Y")
            period_end = _d(m.group(2), "%d %b, %Y")

        m = re.search(r"TOTAL AMOUNT DUE.*?C([\d,]+\.\d{2})", text, re.S)
        total_due = Decimal(m.group(1).replace(",", "")) if m else None

        min_due = due_date = None
        m = re.search(r"MINIMUM DUE DUE DATE\s*\nC([\d,]+\.\d{2})\s+(\d{2} \w{3}, \d{4})", text)
        if m:
            min_due = Decimal(m.group(1).replace(",", ""))
            due_date = _d(m.group(2), "%d %b, %Y")

        m = re.search(r"\+ C([\d,]+\.\d{2}) \+ C[\d,]+\.\d{2} =", text)
        total_spend = Decimal(m.group(1).replace(",", "")) if m else None

        items: list[StatementTxn] = []
        for dm, tm, desc, amt in _LINE.findall(text):
            desc = desc.strip()
            direction = "debit"
            if desc.endswith("+"):  # bare "+" before C -> payment/credit
                direction = "credit"
                desc = desc[:-1].strip()
            else:
                desc = _POINTS_TAIL.sub("", desc)  # "+ NN" tail is reward points
            txn_date = _d(dm, "%d/%m/%Y")
            if txn_date is None:
                continue
            items.append(
                StatementTxn(
                    txn_date=txn_date,
                    description=desc,
                    amount=Decimal(amt.replace(",", "")),
                    direction=direction,
                    txn_time=datetime.strptime(tm, "%H:%M").time(),
                    card_last4=last4,
                )
            )

        return ParsedStatement(
            bank=self.bank,
            card_label=label,
            card_last4=last4,
            statement_date=stmt_date,
            period_start=period_start,
            period_end=period_end,
            total_due=total_due,
            min_due=min_due,
            due_date=due_date,
            total_spend=total_spend,
            line_items=items,
        )

    def _parse_legacy(self, text: str) -> ParsedStatement:
        """Older Millennia PDFs: date-only rows and a trailing Cr marker.

        Only transaction sections are eligible. Loan schedules, reward tables
        and due-date summary rows must never become purchases. No billing
        period or clock time is inferred where the source does not print one.
        """
        header = re.split(r"Domestic Transactions|International Transactions", text, maxsplit=1)[0]
        m = re.search(r"^(.*?Credit Card) Statement", header)
        label = "HDFC " + m[1].strip() if m else "HDFC Card"
        m = re.search(r"Card No:\s*([0-9Xx* ]+)", header)
        suffix = re.search(r"(\d{4})\s*$", m[1]) if m else None
        last4 = suffix[1] if suffix else None
        m = re.search(r"Statement Date:\s*(\d{2}/\d{2}/\d{4})", header)
        statement_date = _d(m[1], "%d/%m/%Y") if m else None
        m = re.search(r"(\d{2}/\d{2}/\d{4})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*(?:\n|$)", header)
        due_date = _d(m[1], "%d/%m/%Y") if m else None
        total_due = Decimal(m[2].replace(",", "")) if m else None
        min_due = Decimal(m[3].replace(",", "")) if m else None
        m = re.search(r"Account Summary[\s\S]*?\n([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+"
                      r"([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})", header)
        total_spend = Decimal(m[3].replace(",", "")) if m else None
        items = []
        active = False
        for line in text.splitlines():
            line = line.strip()
            if re.match(r"(?:Domestic|International) Transactions", line, re.I):
                active = True
                continue
            if re.match(r"(?:Page \d|Cash points|Rewards Program|GST Summary|Merchant EMI Loan|Important Information)", line, re.I):
                active = False
            match = _LEGACY_LINE.match(line) if active else None
            if match:
                dm, description, amount, credit = match.groups()
                day = _d(dm, "%d/%m/%Y")
                if day:
                    items.append(StatementTxn(day, description.strip(), Decimal(amount.replace(",", "")),
                                              "credit" if credit else "debit", card_last4=last4))
        return ParsedStatement(bank=self.bank, card_label=label, card_last4=last4,
                               statement_date=statement_date, period_start=None, period_end=None,
                               due_date=due_date, total_due=total_due, min_due=min_due,
                               total_spend=total_spend, line_items=items)
