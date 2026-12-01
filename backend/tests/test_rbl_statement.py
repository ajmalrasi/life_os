from datetime import date
from decimal import Decimal

import pikepdf

from app.services.pdf_unlock import extract_pdf_text, password_candidates
from app.services.statement_details import classify_statement_item
from app.services.statement_parsers.rbl import RblStatementParser


def test_rbl_layout_reads_summary_and_color_coded_transactions(tmp_path):
    path = tmp_path / "rbl.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 1008))
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                  BaseFont=pikepdf.Name.Helvetica),
        ))
        page.Contents = pdf.make_stream(b"""
BT /F1 9 Tf
0 g 1 0 0 1 20 819 Tm (Card Number XXXXXXXXXXXX4321) Tj
1 0 0 1 20 799 Tm (Total Amount Due PAY NOW 211.00) Tj
1 0 0 1 20 779 Tm (Min. Amt. Due 200.00) Tj
1 0 0 1 20 749 Tm (Payment Due Date 07 Dec 2026) Tj
1 0 0 1 20 684 Tm (+ New Debits 100.50) Tj
1 0 0 1 20 589 Tm (Statement Period 18-10-2026 to 17-11-2026) Tj
1 0 0 1 20 569 Tm (Statement Date 17-11-2026) Tj
1 0 0 1 224 839 Tm (Date    Description    Amount) Tj
1 0 0 1 224 819 Tm (1 Nov 2026) Tj 1 0 0 1 297 819 Tm (FUEL STATION) Tj
1 0 0 1 540 819 Tm (100.50) Tj
1 0 0 1 224 799 Tm (3 Nov 2026) Tj 1 0 0 1 297 799 Tm (SURCHARGE REVERSAL) Tj
0 0.501 0 rg 1 0 0 1 540 799 Tm (8.40) Tj
0 g 1 0 0 1 224 779 Tm (17 Nov 2026) Tj 1 0 0 1 297 779 Tm (MEMBERSHIP FEE) Tj
1 0 0 1 540 779 Tm (100.00) Tj
1 0 0 1 224 759 Tm (17 Nov 2026) Tj 1 0 0 1 297 759 Tm (Goods & Service Tax) Tj
1 0 0 1 540 759 Tm (18.00) Tj
1 0 0 1 224 739 Tm (Some other section) Tj
1 0 0 1 224 719 Tm (17 Nov 2026 Example transaction 900.00) Tj
ET
""")
        pdf.save(path, encryption=pikepdf.Encryption(owner="owner", user="MIRA240194"))

    parser = RblStatementParser()
    passwords = password_candidates("Mira Sample", "24011994", {}, parser.bank)
    text = extract_pdf_text(str(path), passwords, parser.extract_page_text)
    assert text
    assert parser.parse(text.replace("Card Number", "Account Number")) is None
    statement = parser.parse(text)
    assert statement is not None
    assert statement.card_last4 == "4321"
    assert statement.statement_date == statement.period_end == date(2026, 11, 17)
    assert statement.period_start == date(2026, 10, 18)
    assert statement.due_date == date(2026, 12, 7)
    assert statement.total_due == Decimal("211.00")
    assert statement.min_due == Decimal("200.00")
    assert statement.total_spend == Decimal("100.50")
    assert [(item.direction, item.amount, classify_statement_item(item))
            for item in statement.line_items] == [
        ("debit", Decimal("100.50"), "purchase"),
        ("credit", Decimal("8.40"), "credit"),
        ("debit", Decimal("100.00"), "fee_interest"),
        ("debit", Decimal("18.00"), "fee_interest"),
    ]
