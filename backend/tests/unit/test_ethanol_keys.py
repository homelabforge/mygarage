"""Which telemetry keys carry the tank's ethanol share (OBD PID 0x52).

Matched by shape and name only (R19): the WiCAN `52-` prefix, Torque's stored
`K52`, or anything naming ethanol. Methanol is a different fuel.
"""

import pytest

from app.utils.ethanol_keys import is_ethanol_param_key


@pytest.mark.parametrize(
    "key",
    [
        "52-EthanolFuel",
        "52-ETHANOL",
        # Torque uploads k52 and stores it as K52; either case matches.
        "k52",
        "K52",
        # A user-named key (a custom PID, a generic MQTT topic map).
        "ethanol_percent",
    ],
)
def test_an_ethanol_key_matches(key: str) -> None:
    assert is_ethanol_param_key(key) is True


@pytest.mark.parametrize(
    "key",
    [
        # PID 0x51 is the fuel type, not the blend.
        "51-FuelType",
        "METHANOL",
        "K5C",
        # 0x152 isn't 0x52: the prefix has to start the key.
        "152-X",
    ],
)
def test_anything_else_does_not(key: str) -> None:
    assert is_ethanol_param_key(key) is False
