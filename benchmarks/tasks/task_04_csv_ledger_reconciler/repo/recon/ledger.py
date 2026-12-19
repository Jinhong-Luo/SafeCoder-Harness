"""CSV transaction ledger reconciler."""

from __future__ import annotations

from decimal import Decimal


def parse_and_reconcile(csv_text: str) -> dict[str, object]:
    lines = csv_text.strip().splitlines()
    if not lines:
        return {"count": 0, "total": Decimal("0.00"), "duplicates": [], "tx_ids": []}

    seen: set[str] = set()
    duplicates: list[str] = []
    tx_ids: list[str] = []
    # BUG 1: accumulates with binary float instead of Decimal
    total = 0.0

    for raw in lines[1:]:
        if not raw.strip():
            continue
        # BUG 2: naive split(',') breaks quoted merchant names like "Acme, Inc."
        tx_id, _merchant, amount_str = raw.split(",")
        tx_id = tx_id.strip()
        if tx_id in seen:
            duplicates.append(tx_id)
            # BUG 3: forgets to skip duplicate amount from total
        else:
            seen.add(tx_id)
            tx_ids.append(tx_id)
        total += float(amount_str.strip())

    return {
        "count": len(tx_ids),
        "total": Decimal(str(total)).quantize(Decimal("0.01")),
        "duplicates": duplicates,
        "tx_ids": tx_ids,
    }
