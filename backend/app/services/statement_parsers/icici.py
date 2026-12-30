"""ICICI Bank credit-card statement parser (Coral, Amazon Pay, HPCL, ...).

ICICI uses one generic email subject for every card; the card type comes from
the attachment filename, e.g. ``6528XXXXXXXX3006_925424_Retail_Coral_A.pdf``.

Line item shape (serial number then optional points then amount, CR = credit):

    19/05/2026 13442059612 UPI-613978022793-AM AUTOM OTIVE 377 18,880.00
    30/05/2026 13504819520 BBPS Payment received 0 17,725.98 CR

Note: some ICICI PDFs render header words with doubled glyphs
("PPAAYYMMEENNTT DDUUEE DDAATTEE"), so header regexes tolerate both forms.
"""

from __future__ import annotations

import re
from pdfplumber.page import Page
from datetime import date, datetime
from decimal import Decimal

from app.services.statement_parsers.base import ParsedStatement, StatementTxn

_LINE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+\d{8,}\s+(.+?)\s+(-?\d+)\s+([\d,]+\.\d{2})(\s+CR)?\s*$",
    re.M,
)
_NO_POINTS_LINE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+\d{8,}\s+(.+?)\s+([\d,]+\.\d{2})(\s+CR)?\s*$", re.M
)
_DATE_SERIAL = re.compile(r"\b\d{2}/\d{2}/\d{4}\s+\d{8,}\s+")


def _d(raw: str) -> date | None:
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _dedouble(s: str) -> str:
    """Collapse doubled characters: 'JJuunnee 1166' -> 'June 16' (best effort)."""
    if len(s) < 4:
        return s
    half = len(s) // 2
    if len(s) % 2 == 0 and all(s[i] == s[i + 1] for i in range(0, len(s), 2)):
        return s[::2]
    return s


def _decode_summary(words: list[dict], labels: list[dict]) -> str:
    alphabets = {"VartaSet2": "QHIJKLMNOP", "VartaSet3": "ARSTUVWXYZ"}
    # Match the two fields by their printed labels, never by transaction sums.
    fields = []
    for label in ("Total", "Minimum"):
        anchors = [w for w in labels if w["text"] == label and w["x0"] < 180
                   and any(x["text"] == "due" and abs(x["top"] - w["top"]) < 2
                           and w["x0"] < x["x0"] < 185 for x in labels)]
        if len(anchors) != 1:
            raise ValueError("ICICI summary label missing or ambiguous")
        candidates = [w for w in words if w["x0"] < 180 and 5 < w["top"] - anchors[0]["top"] < 18]
        if len(candidates) != 1:
            raise ValueError("ICICI summary value missing or ambiguous")
        word = candidates[0]
        alphabet = alphabets.get(word["fontname"].split("_")[0])
        if not alphabet:
            raise ValueError("Unsupported ICICI amount font")
        value = word["text"].translate(str.maketrans(alphabet, "0123456789"))
        if any(c not in alphabet + ",." for c in word["text"]) or not re.fullmatch(
            r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{2})*,[0-9]{3})\.[0-9]{2}", value
        ):
            raise ValueError("Unsupported ICICI amount")
        fields.append(f"{label} Amount due\n`{value}")
    return "\n".join(fields)


class IciciStatementParser:
    bank = "icici"
    gmail_query = "from:credit_cards@icici.bank.in subject:statement has:attachment"

    @staticmethod
    def extract_page_text(page: Page) -> str:
        # In the layered template the accessibility copy overlaps visible text.
        # Only the visible Varta amount fonts use these digit alphabets.
        text = page.extract_text() or ""
        if page.page_number != 1 or "Total Amount due" not in text or "Statement period" not in text:
            return text
        amounts = page.filter(lambda obj: "VartaSet" in obj.get("fontname", ""))
        if not amounts.chars:
            return text
        summary = _decode_summary(amounts.extract_words(extra_attrs=["fontname"]), page.extract_words())
        # The table's plain text layer has decimal amounts and duplicated glyphs.
        # Keep the statement headers and extract just the serial-numbered rows.
        table = page.dedupe_chars().filter(
            lambda obj: obj.get("fontname") == "Mulish-SemiBold" and obj["x0"] > page.width * 0.33
        )
        rows = [line for line in table.extract_text().splitlines()
                if re.match(r"^\d{2}/\d{2}/\d{4}\s+\d{8,}\s", line)]
        return "\n".join([summary, text, *rows])

    def parse(self, text: str, filename: str = "") -> ParsedStatement:
        m = re.search(r"Retail_([^_.]+)_(?:A|NORM)(?:\.|$)", filename, re.I)
        label = f"ICICI {m.group(1)}" if m else "ICICI Card"

        m = re.search(r"\d{4}X{4,}(\d{4})", filename)
        if not m:
            m = re.search(r"\d{4}X{4,}(\d{4})", text)
        last4 = m.group(1) if m else None

        m = re.search(r"Total Amount due\s*\n`?([\d,]+\.\d{2})(\s+CR\b)?", text, re.I)
        total_due = Decimal(m.group(1).replace(",", "")) * (-1 if m[2] else 1) if m else None

        m = re.search(r"Minimum Amount due[^\n]*\n`?([\d,]+\.\d{2})", text, re.I)
        min_due = Decimal(m.group(1).replace(",", "")) if m else None

        stmt_date = due_date = None
        for pat, target in (
            (r"S?STATEMENT DATE|SSTTAATTEEMMEENNTT DDAATTEE", "stmt"),
            (r"PAYMENT DUE DATE|PPAAYYMMEENNTT DDUUEE DDAATTEE", "due"),
        ):
            m = re.search(rf"(?:{pat})\s*\n([^\n]+)", text)
            if m:
                parsed = _d(_dedouble(m.group(1).strip()))
                if target == "stmt":
                    stmt_date = parsed
                else:
                    due_date = parsed

        period_start = period_end = None
        m = re.search(r"Statement period : (\w+ \d{1,2}, \d{4}) to (\w+ \d{1,2}, \d{4})", text)
        if m:
            period_start, period_end = _d(m.group(1)), _d(m.group(2))

        m = re.search(r"Previous Balance Purchases.*?\n`[\d,]+\.\d{2}(?:\s+CR)?\s+`([\d,]+\.\d{2})", text, re.S)
        total_spend = Decimal(m.group(1).replace(",", "")) if m else None

        items: list[StatementTxn] = []
        no_points = ("amazon" in label.lower() or bool(re.search(
            r"Date SerNo\.\s+Transaction Details\s+Intl\.", text)))
        # The first-page chart is beside the transaction table. pdfplumber can
        # prepend chart labels ("Others-23% Dining-6%") to genuine rows. Anchor
        # on date + bank serial, not the left edge of the whole page. A loan
        # schedule has date + another date, so it cannot satisfy this anchor.
        rows = []
        row_card = None
        for line in text.splitlines():
            identity = re.search(r"\b\d{4}X{4,}(\d{4})\b", line)
            if identity:
                row_card = identity[1]
            anchor = _DATE_SERIAL.search(line)
            if not anchor:
                continue
            matched = (_NO_POINTS_LINE if no_points else _LINE).fullmatch(line[anchor.start():])
            if matched:
                values = matched.groups()
                if no_points:
                    dm, desc, amt, cr = values
                else:
                    dm, desc, _points, amt, cr = values
                rows.append((dm, desc, amt, cr, row_card))
        for dm, desc, amt, cr, row_card in rows:
            try:
                txn_date = datetime.strptime(dm, "%d/%m/%Y").date()
            except ValueError:
                continue
            items.append(
                StatementTxn(
                    txn_date=txn_date,
                    description=desc.strip(),
                    amount=Decimal(amt.replace(",", "")),
                    direction="credit" if cr else "debit",
                    card_last4=row_card,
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
