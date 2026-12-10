"""A vehicle's service cost by category, for the visit category suites."""

from decimal import Decimal

from httpx import AsyncClient


async def category_breakdown(
    client: AsyncClient, headers: dict[str, str], vin: str
) -> list[tuple[str, Decimal]]:
    """The vehicle's service cost by category, as its Analytics page reads it."""
    r = await client.get(f"/api/analytics/vehicles/{vin}", headers=headers)
    assert r.status_code == 200, r.text
    return [
        (row["category"], Decimal(str(row["amount"])))
        for row in r.json()["cost_analysis"]["service_category_breakdown"]
    ]
