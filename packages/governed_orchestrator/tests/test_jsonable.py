from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from governed_orchestrator.postgres_store import _jsonable


def test_normalizes_database_native_scalars_for_report_storage():
    moment = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)

    normalized = _jsonable(
        {
            "rows": [
                {
                    "amount": Decimal("120000.00"),
                    "month": date(2026, 7, 1),
                    "at": moment,
                    "clock": time(9, 30),
                    "id": UUID("12345678-1234-5678-1234-567812345678"),
                    "raw": b"\x00\xff",
                }
            ]
        }
    )

    row = normalized["rows"][0]
    assert row["amount"] == "120000.00"
    assert row["month"] == "2026-07-01"
    assert row["at"] == str(moment)
    assert row["clock"] == "09:30:00"
    assert row["id"] == "12345678-1234-5678-1234-567812345678"
    assert row["raw"] == "00ff"


def test_still_rejects_values_that_have_no_safe_representation():
    with pytest.raises(ValueError, match="JSON serializable"):
        _jsonable({"unsupported": object()})
