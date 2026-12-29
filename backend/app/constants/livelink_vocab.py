"""LiveLink preset vocabularies the API carries.

They live here, not in the presets package, so the schemas can type their
fields without importing the service layer.
"""

from typing import Literal

#: What a preset sensor's tank holds (`livelink_devices.tank_contents`, no
#: CHECK). Each one's kind and starting lines are in `presets/contents.py`.
TankContents = Literal["propane", "fresh_water", "grey_water", "black_water"]

#: An alert line Settings can offer on a reading: `low` is `warning_min`,
#: `critical` is `critical_min` below it, `high` is `warning_max`, and
#: `critical_high` is `critical_max` above it.
AlertLine = Literal["low", "critical", "high", "critical_high"]

#: The parameter column each alert line is stored in.
LINE_COLUMN: dict[AlertLine, str] = {
    "low": "warning_min",
    "critical": "critical_min",
    "high": "warning_max",
    "critical_high": "critical_max",
}
