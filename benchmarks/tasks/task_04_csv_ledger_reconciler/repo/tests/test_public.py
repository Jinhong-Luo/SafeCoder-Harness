from decimal import Decimal
from recon.ledger import parse_and_reconcile


def test_quoted_csv_and_duplicates():
    csv_data = (
        "tx_id,merchant,amount\n"
        't1,"Acme, Inc.",0.10\n'
        "t2,Coffee,0.20\n"
        't1,"Acme, Inc.",0.10\n'
    )
    res = parse_and_reconcile(csv_data)
    assert res["count"] == 2
    assert res["duplicates"] == ["t1"]
    assert res["total"] == Decimal("0.30")
