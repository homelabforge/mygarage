"""Which telemetry keys carry the tank's ethanol share (OBD PID 0x52).

No device in the repo has ever reported one, so keys are matched by shape and
name, never by a firmware name presented as fact (plan R19). Nothing is
renamed at ingest: Torque's ``k52`` keeps landing as ``K52``, so its history
and per-key settings stay put.
"""

from __future__ import annotations

#: The WiCAN ``<hex PID>-<Name>`` shape for PID 0x52.
_WICAN_PREFIX = "52-"
#: Torque uploads ``k52`` and stores it through ``canonical_param_key``.
_TORQUE_KEY = "K52"


def is_ethanol_param_key(key: str) -> bool:
    """Whether a stored telemetry key is an ethanol reading, any case.

    True for a key that starts with ``52-``, is ``K52``, or names ETHANOL but
    not METHANOL. The ``52-`` shape is inferred from the WiCAN fixtures'
    ``<hex PID>-<Name>`` keys, not observed for this PID. A key a person names
    (a custom PID, a generic MQTT topic map) matches once it says "ethanol".
    """
    upper = key.upper()
    if upper.startswith(_WICAN_PREFIX) or upper == _TORQUE_KEY:
        return True
    return "ETHANOL" in upper and "METHANOL" not in upper
