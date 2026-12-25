"""Ethanol blend constants: the energy model and the economy-by-blend bands.

The energy model is a straight volume mix of E0 and E100, so a tank at E70
holds 70% of E100's energy per gallon plus 30% of E0's. Live AFDC gives petrol
as a range, so anything built on it is an estimate.
"""

from __future__ import annotations

from decimal import Decimal

E0_BTU_PER_GAL = Decimal("115400")  # AFDC price report, July 2026 (gasoline, no ethanol)
E100_BTU_PER_GAL = Decimal("76330")  # https://afdc.energy.gov/fuels/properties

#: Economy-by-blend bands, inclusive. 51 is the floor so every pump E85 (51 to 83%)
#: lands in one band whatever the season.
ETHANOL_BANDS: tuple[tuple[int, int], ...] = ((0, 15), (16, 35), (36, 50), (51, 100))


def gasoline_equivalent_ratio(pct: Decimal | int) -> Decimal:
    """Petrol-equivalent litres per litre of a blend with ``pct`` percent ethanol.

    ``1 - (pct / 100) x (E0 - E100) / E0``: 1 for E0, about 0.763 for E70.
    """
    return 1 - (Decimal(pct) / 100) * (E0_BTU_PER_GAL - E100_BTU_PER_GAL) / E0_BTU_PER_GAL


def band_for(pct: int) -> tuple[int, int] | None:
    """The band a reading falls in, or None outside 0 to 100 (not a reading)."""
    return next((band for band in ETHANOL_BANDS if band[0] <= pct <= band[1]), None)
