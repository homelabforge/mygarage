"""Fuel line test data the fuel lines tests share (#344).

Plain dicts with the numbers as strings, so a test can post them as JSON, put
them in a JSON import row or spread them over CSV groups as they are.
"""

from __future__ import annotations


def overflow_lines() -> list[dict[str, str]]:
    """Two lines that each fit their own caps as sent, but Fuel 1 works out too dear.

    0.001 L for 1000000.00 is 1000000000.0000 a litre, one past what a line's
    price column holds. The parent they'd make (10.001 L for 1000010.00) fits,
    so only the per-line cap stops them. Fresh dicts each call, so a test can
    change one without touching the next test's.
    """
    return [
        {"fuel_type": "e85", "liters": "0.001", "cost": "1000000.00"},
        {"fuel_type": "gasoline", "liters": "10.000", "cost": "10.00"},
    ]
