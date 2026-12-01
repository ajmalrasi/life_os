"""Parse RBL card statements with a summary beside the transaction table."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from app.services.statement_parsers.base import ParsedStatement, StatementTxn

if TYPE_CHECKING:
    from pdfplumber.page import Page

_AMOUNT = r"[\d,]+\.\d{2}"
_DATE = r"\d{1,2} [A-Za-z]{3} \d{4}"
_NUMERIC_DATE = r"\d{2}-\d{2}-\d{4}"
_TABLE_HEADER = re.compile(r"Date\s+Description\s+Amount(?:\s+₹)?", re.I)
_TABLE_ROW = re.compile(rf"({_DATE})\s+(.+?)\s+({_AMOUNT})", re.I)
_MARKED_ROW = re.compile(rf"{_TABLE_ROW.pattern} (Cr|Dr)", re.I)


def _read_amount(summary: str, label: str) -> Decimal | None:
    match = re.search(rf"^{label}\s+({_AMOUNT})$", summary, re.I | re.M)
    return Decimal(match[1].replace(",", "")) if match else None


def _date(value: str, template: str) -> date | None:
    try:
        return datetime.strptime(value, template).date()
    except ValueError:
        return None


def _direction(line: dict, amount: str) -> str | None:
    # The PDF prints credit amounts in green and debits in black, without a
    # minus sign or text marker. Check the amount glyphs, not the description.
    chars = [char for char in line["chars"] if not char["text"].isspace()][-len(amount):]
    if "".join(char["text"] for char in chars) != amount:
        return None
    colors = {tuple(char["non_stroking_color"] or ()) for char in chars}
    if colors == {(0, 0.501, 0)}:
        return "Cr"
    if colors in ({(0,)}, {(0, 0, 0)}):
        return "Dr"
    return None


class RblStatementParser:
    bank = "rbl"
    gmail_query = 'from:statements@rbl.bank.in subject:"Credit Card E-statement" has:attachment'

    def extract_page_text(self, page: Page) -> str:
        # The left summary and right transaction table overlap vertically.
        # Read each column on its own before normalizing the amount signs.
        divider = page.width * 0.35
        summary = page.crop((0, 0, divider, page.height)).extract_text() or ""
        table = page.crop((divider, 0, page.width, page.height))
        rows: list[str] = []
        in_table = False
        for line in table.extract_text_lines():
            value = line["text"]
            if not in_table:
                in_table = bool(_TABLE_HEADER.fullmatch(value))
                continue
            match = _TABLE_ROW.fullmatch(value)
            if match:
                direction = _direction(line, match[3])
                if direction:
                    rows.append(f"{value} {direction}")
            elif not re.match(rf"^{_DATE}\b", value):
                break
        return "\n".join([summary, *rows])

    def parse(self, text: str, filename: str = "") -> ParsedStatement | None:
        suffix = re.search(r"^Card Number\s+X+([0-9]{2,4})$", text, re.M | re.I)
        period = re.search(rf"^Statement Period\s+({_NUMERIC_DATE}) to ({_NUMERIC_DATE})$", text, re.M)
        statement = re.search(rf"^Statement Date\s+({_NUMERIC_DATE})$", text, re.M)
        due = re.search(rf"^Payment Due Date\s+({_DATE})$", text, re.M)
        total_due = _read_amount(text, r"Total Amount Due(?: PAY NOW)?")
        min_due = _read_amount(text, r"Min\. Amt\. Due")
        if not (suffix and period and statement and due) or total_due is None or min_due is None:
            return None

        start = _date(period[1], "%d-%m-%Y")
        end = _date(period[2], "%d-%m-%Y")
        statement_date = _date(statement[1], "%d-%m-%Y")
        due_date = _date(due[1], "%d %b %Y")
        if not (start and end and statement_date and due_date and start <= end <= statement_date <= due_date):
            return None

        items = []
        for row in text.splitlines():
            match = _MARKED_ROW.fullmatch(row)
            if not match:
                continue
            day, description, amount, direction = match.groups()
            txn_date = _date(day, "%d %b %Y")
            if txn_date and start <= txn_date <= end:
                items.append(StatementTxn(
                    txn_date=txn_date,
                    description=description,
                    amount=Decimal(amount.replace(",", "")),
                    direction="credit" if direction.lower() == "cr" else "debit",
                ))

        return ParsedStatement(
            bank=self.bank,
            card_label="RBL Bank Credit Card",
            card_last4=suffix[1],
            statement_date=statement_date,
            period_start=start,
            period_end=end,
            total_due=total_due,
            min_due=min_due,
            due_date=due_date,
            total_spend=_read_amount(text, r"\+ New Debits"),
            line_items=items,
        )
