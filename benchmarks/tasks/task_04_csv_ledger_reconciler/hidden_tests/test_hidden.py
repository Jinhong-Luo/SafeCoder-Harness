from decimal import Decimal
from recon.ledger import parse_and_reconcile


def test_decimal_precision_and_refunds():
    rows = ["tx_id,merchant,amount"]
    for i in range(100):
        rows.append(f'tx{i},"Shop, #{i}",0.10')
    rows.append("refund1,Shop,-2.50")
    res = parse_and_reconcile("\n".join(rows))
    assert res["count"] == 101
    assert res["total"] == Decimal("7.50")


def test_blank_lines_and_header_only():
    assert parse_and_reconcile("tx_id,merchant,amount\n\n")["count"] == 0
    assert parse_and_reconcile("")["total"] == Decimal("0.00")
