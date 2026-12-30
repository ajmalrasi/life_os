from datetime import date
from decimal import Decimal

from app.services.statement_parsers.hdfc import HdfcStatementParser
from app.services.statement_parsers.icici import IciciStatementParser


LEGACY = """Millennia Credit Card Statement
Statement Date:19/09/2022 Card No: 0036 1234 XXXX 1119
Payment Due Date Total Dues Minimum Amount Due
Please write to the bank 09/10/2022 1,500.00 200.00
Account Summary
Opening Payment/ Purchase/ Finance
Total Dues
Balance Credits Debits Charges
1,200.00 400.00 700.00 0.00 1,500.00
Domestic Transactions
Date Transaction Description Amount (in Rs.)
20/08/2022 TEST SHOP 100.00
20/08/2022 TEST SHOP 100.00
25/08/2022 IMPS PMT (Ref# synthetic) 400.00Cr
Page 1 of 3
Millennia Credit Card Statement
Domestic Transactions
10/09/2022 OTHER SHOP 500.00
Cash points waiting for you
19/09/2022 REWARD SUMMARY 999.00
Page 2 of 3
Merchant EMI Loan Summary
01/09/2022 FUTURE SCHEDULE 1,000.00
"""


def test_legacy_hdfc_preserves_repeated_rows_credits_and_section_boundaries():
    parsed = HdfcStatementParser().parse(LEGACY)
    assert parsed.card_last4 == "1119"
    assert parsed.statement_date == date(2022, 9, 19)
    assert parsed.due_date == date(2022, 10, 9)
    assert parsed.total_due == Decimal("1500.00")
    assert parsed.min_due == Decimal("200.00")
    assert parsed.total_spend == Decimal("700.00")
    assert [x.amount for x in parsed.line_items] == [Decimal("100"), Decimal("100"), Decimal("400"), Decimal("500")]
    assert parsed.line_items[2].direction == "credit"
    assert all(row.card_last4 == "1119" for row in parsed.line_items)
    assert parsed.period_start is None and parsed.period_end is None
    assert all(x.txn_time is None for x in parsed.line_items)


def test_icici_old_filename_identifies_product_without_synthesizing_emi_rows():
    text = """STATEMENT DATE
September 16, 2022
4315XXXXXXXX0010
No Transaction for this period
EMI / PERSONAL LOAN ON CREDIT CARDS
Merchant EMI 23/02/2022 23/10/2022 9 42,098.11 2 9,908.92 4,954.44
"""
    parsed = IciciStatementParser().parse(text, filename="4315XXXXXXXX0010_123_Retail_Amazon_NORM.pdf")
    assert parsed.card_label == "ICICI Amazon"
    assert parsed.card_last4 == "0010"
    assert parsed.line_items == []


def test_amazon_without_reward_points_preserves_description_and_credit_balance():
    text = """Total Amount due
`200.00 CR
Previous Balance Purchases / Charges Cash Advances Payments / Credits
`500.00 CR `700.00 `0.00 `400.00
22/09/2022 6622965946 Processing Fee 199 : 0% 199.00
22/09/2022 6624140269 TEST SHOP 500.00 CR
"""
    parsed = IciciStatementParser().parse(text, filename="4315XXXXXXXX0010_123_Retail_Amazon_NORM.pdf")
    assert parsed.total_due == Decimal("-200.00")
    assert parsed.total_spend == Decimal("700.00")
    assert len(parsed.line_items) == 2
    assert parsed.line_items[0].description == "Processing Fee 199 : 0%"
    assert parsed.line_items[0].amount == Decimal("199.00")
    assert parsed.line_items[1].direction == "credit"


def test_icici_chart_labels_do_not_hide_posted_rows_or_create_schedule_rows():
    text = """Date SerNo. Transaction Details Reward Points Intl.# amount Amount (in`)
Others-23% Dining-6% 22/09/2022 6629549801 TEST SHOP 21 1,043.50
HPCL Credit Card 24/09/2022 6633347657 OTHER SHOP 69 3,450.00
4% 17/08/2022 6490892397 UPI Payment Received 0 1,000.00 CR
Merchant EMI 27/09/2022 27/08/2023 12 122,323.00 11 120,807.00 10,982.45
"""
    parsed = IciciStatementParser().parse(text, filename="4375XXXXXXXX8004_123_Retail_HPCL_NORM.pdf")
    assert len(parsed.line_items) == 3
    assert [x.amount for x in parsed.line_items] == [Decimal("1043.50"), Decimal("3450.00"), Decimal("1000.00")]
    assert parsed.line_items[0].description == "TEST SHOP"
    assert parsed.line_items[2].direction == "credit"


def test_icici_keeps_old_and_current_card_sections_separate():
    text = """Date SerNo. Transaction Details Intl.# Amount (in`)
4315XXXXXXXX0002
22/09/2022 6622965946 Interest Amount Amortization 113.53
4315XXXXXXXX0010
Others-12% 22/09/2022 6622965951 TEST SHOP 100.00
"""
    parsed = IciciStatementParser().parse(text, filename="4315XXXXXXXX0010_123_Retail_Amazon_NORM.pdf")
    assert parsed.card_last4 == "0010"
    assert [row.card_last4 for row in parsed.line_items] == ["0002", "0010"]
