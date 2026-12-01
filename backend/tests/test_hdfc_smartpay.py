from dataclasses import replace
from datetime import date
from decimal import Decimal

from app.api.routes.expenses import _to_out
from app.database import SessionLocal
from app.mail.models import MailMessage
from app.services.expense_collector import ExpenseCollector
from app.services.expense_parsers.hdfc_smartpay import HdfcSmartPayParser


def test_smartpay_expense_imports_once_and_skips_scheduled_notice(client):
    mail = MailMessage(
        message_id="smartpay-success",
        subject="Alert: Bill payment processed successfully on BillPay Check inside for details",
        from_addr="HDFC Bank Bill Pay <hdfcbankbillpay@billdesk.in>",
        received="",
        raw_body="",
        text=(
            "Your Kerala State Electricity Board Ltd. (KSEBL) bill of 2,345.00 "
            "for TESTREFERENCE0001 has been processed successfully via SmartPay "
            "registered on your HDFC Bank Credit Card ending 6116. Details are as follows:\n"
            "Biller Name: Kerala State Electricity Board Ltd. (KSEBL)\n"
            "Bill Amount (Rs.): 2345.00\nPayment Date: 20-Nov-2026\n"
            "Transaction Reference No: TESTREFERENCE0001"
        ),
    )
    messages = [
        mail,
        replace(mail, message_id="smartpay-duplicate"),
        replace(mail, message_id="smartpay-scheduled",
                subject="Bill Scheduled for automatic payment under Standing Instruction in BillPay & Recharge"),
        replace(mail, message_id="smartpay-mismatch",
                text=mail.text.replace("Rs.): 2345.00", "Rs.): 1234.00")),
    ]

    class FakeGmail:
        account = "test@example.com"

        def is_available(self):
            return True

        def search(self, query, max_results):
            return [{"id": item.message_id} for item in messages]

        def get_message(self, message_id):
            return next(item for item in messages if item.message_id == message_id)

    with SessionLocal() as db:
        collector = ExpenseCollector(
            db, FakeGmail(), parsers=[HdfcSmartPayParser()],
            since_date=date(2026, 11, 1), txn_time_enabled=False,
        )
        first = collector.sync()
        assert first.transactions_new == 1
        txn, = _to_out(first.created, db)
        assert (txn.txn_date, txn.amount, txn.direction) == (date(2026, 11, 20), Decimal("2345"), "debit")
        assert txn.account == "HDFC Diners Privilege CC ..6116"
        assert txn.spend_category == "utilities"
        assert txn.reference == "TESTREFERENCE0001"
        assert collector.sync().transactions_new == 0
