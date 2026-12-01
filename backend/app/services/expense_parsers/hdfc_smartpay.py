"""Read completed KSEB electricity payments charged through HDFC SmartPay."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from email.utils import parseaddr

from app.mail.models import MailMessage
from app.services.expense_parsers.base import ParsedTxn

_SENDER = "hdfcbankbillpay@billdesk.in"
_SUBJECT = "Alert: Bill payment processed successfully on BillPay Check inside for details"
_BILLER = "Kerala State Electricity Board Ltd. (KSEBL)"
_AMOUNT = r"[0-9]+(?:,[0-9]{2,3})*\.[0-9]{2}"
_SUCCESS = re.compile(
    rf"Your {re.escape(_BILLER)} bill of (?P<amount>{_AMOUNT}) "
    r"for (?P<reference>[A-Z0-9]{8,64}) has been processed successfully via SmartPay "
    r"registered on your HDFC Bank Credit Card ending (?P<last4>[0-9]{4})\.",
    re.I,
)
_DETAILS = re.compile(
    rf"Bill Amount \(Rs\.\):\s*(?P<amount>{_AMOUNT}) "
    r"Payment Date:\s*(?P<date>[0-9]{1,2}-[A-Z]{3}-[0-9]{4}) "
    r"Transaction Reference No:\s*(?P<reference>[A-Z0-9]{8,64})\b",
    re.I,
)
_CARD_LABELS = {"6116": "HDFC Diners Privilege CC", "5473": "HDFC RuPay CC"}


class HdfcSmartPayParser:
    name = "hdfc_smartpay"
    gmail_query = f'from:{_SENDER} subject:"Bill payment processed successfully on BillPay" "KSEBL"'

    def parse(self, email: MailMessage) -> list[ParsedTxn]:
        if parseaddr(email.from_addr)[1].casefold() != _SENDER:
            return []
        if email.subject.strip().casefold() != _SUBJECT.casefold():
            return []

        body = " ".join(email.text.split())
        paid = _SUCCESS.search(body)
        details = _DETAILS.search(body, paid.end()) if paid else None
        if not paid or not details:
            return []
        amount = Decimal(details["amount"].replace(",", ""))
        reference = details["reference"].upper()
        if (amount <= 0 or amount != Decimal(paid["amount"].replace(",", ""))
                or reference != paid["reference"].upper()):
            return []
        try:
            txn_date = datetime.strptime(details["date"], "%d-%b-%Y").date()
        except ValueError:
            return []

        last4 = paid["last4"]
        label = _CARD_LABELS.get(last4, "HDFC Card")
        return [ParsedTxn(
            txn_date=txn_date,
            amount=amount,
            direction="debit",
            source="hdfc_card_live",
            account=f"{label} ..{last4}",
            counterparty=_BILLER,
            reference=reference,
            raw_snippet=paid[0],
        )]
