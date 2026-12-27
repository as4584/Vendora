"""A New Jersey shop's evening sales count today, this month and this tax year."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.models.transaction import Transaction
from app.routers import dashboard, export
from app.services.tax_pack import build_tax_csv, build_tax_summary

NY = "America/New_York"


@pytest.fixture()
def new_years_eve(monkeypatch):
    """8:30 PM on December 31 in New Jersey; already January 1 in London."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 1, 1, 30, tzinfo=timezone.utc).astimezone(tz)
    for module in (dashboard, export):
        monkeypatch.setattr(module, "datetime", Clock)


def test_evening_sales_stay_in_their_own_day_month_and_year(client, auth_headers, db, test_user, new_years_eve):
    test_user.subscription_tier = "pro"
    for when, amount in ((datetime(2026, 12, 31, 16, tzinfo=timezone.utc), "100"), (datetime(2027, 1, 1, 1, tzinfo=timezone.utc), "40")):
        db.add(Transaction(user_id=test_user.id, method="cash", status="completed", gross_amount=Decimal(amount),
                           net_amount=Decimal(amount), created_at=when))
    db.commit()

    def get(path, **params):
        res = client.get(f"/api/v1{path}", headers=auth_headers, params=params)
        assert res.status_code == 200, res.text
        return res.json()
    home = get("/dashboard", tz=NY)
    assert [Decimal(home[k]) for k in ("revenue_today", "revenue_week", "revenue_month")] == [140, 140, 140]
    assert Decimal(get("/dashboard")["revenue_today"]) == 40  # no zone, like older apps
    assert Decimal(get("/dashboard", tz="Not/AZone")["revenue_today"]) == 40
    chart = get("/dashboard/advanced", days=7, tz=NY)["daily"]
    assert (chart[-1]["date"], Decimal(chart[-1]["revenue"])) == ("2026-12-31", 140)
    assert Decimal(get("/export/tax-summary", tz=NY)["gross_sales"]) == 140  # the year is still 2026
    from zoneinfo import ZoneInfo
    assert build_tax_summary(db, test_user.id, 2027, ZoneInfo(NY))["sales_count"] == 0
    assert build_tax_csv(db, test_user.id, 2026, ZoneInfo(NY)).count("2026-12-31") == 2
    assert get("/dashboard/savings", tz=NY)["since"].startswith("2026-12-01")
