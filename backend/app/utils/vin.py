"""VIN (Vehicle Identification Number) validation utilities."""

import logging
import re

from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)

#: What's wrong with a VIN's shape, in words a person reads.
VIN_PROBLEMS = {
    "length": "VIN must be exactly 17 characters",
    "letters": "VIN cannot contain the letters I, O, or Q",
    "characters": "VIN contains invalid characters",
}


def vin_problem(vin: str) -> str | None:
    """The `VIN_PROBLEMS` key for a malformed VIN, or None when its shape is fine."""
    vin = vin.strip().upper()
    if len(vin) != 17:
        return "length"
    # I, O and Q aren't allowed per ISO 3779
    if re.search(r"[IOQ]", vin):
        return "letters"
    if not re.match(r"^[A-HJ-NPR-Z0-9]{17}$", vin):
        return "characters"
    return None


def check_vin(vin: str) -> None:
    """Raise the plain-words reason a VIN is malformed, for a schema's field validator.

    The words come straight from the table so the body message sweep can read them.
    """
    problem = vin_problem(vin)
    if problem is not None:
        raise ValueError(VIN_PROBLEMS[problem])
    validate_vin(vin)  # logs a North American check digit mismatch


def validate_vin(vin: str) -> tuple[bool, str | None]:
    """
    Validate a Vehicle Identification Number (VIN).

    VIN must be exactly 17 characters and follow ISO 3779 standard.
    - Must not contain I, O, or Q (to avoid confusion with 1, 0)
    - Must pass check digit validation for North American VINs

    Args:
        vin: The VIN to validate

    Returns:
        Tuple of (is_valid, error_message)
        - (True, None) if valid
        - (False, error_message) if invalid
    """
    # Remove whitespace and convert to uppercase
    vin = vin.strip().upper()

    problem = vin_problem(vin)
    if problem == "length":
        return False, f"{VIN_PROBLEMS['length']} (got {len(vin)})"
    if problem is not None:
        return False, VIN_PROBLEMS[problem]

    # Validate check digit (9th position) for North American VINs. The rule
    # exists only there (#211): a European or Asian VIN carries a plant or
    # series character in position 9, so a mismatch says nothing about it
    # and is not logged. A North American mismatch is still accepted (a
    # typo is the person's to fix), just logged.
    from app.utils.wmi import is_north_american

    check_digit = vin[8]
    calculated_check = calculate_check_digit(vin)

    if calculated_check and check_digit != calculated_check and is_north_american(vin):
        logger.warning(
            "VIN check digit mismatch for %s: expected '%s', got '%s'. This may be a typo.",
            sanitize_for_log(vin),
            sanitize_for_log(calculated_check),
            sanitize_for_log(check_digit),
        )

    return True, None


def calculate_check_digit(vin: str) -> str | None:
    """
    Calculate the check digit for a VIN (9th position).

    This follows the North American VIN standard (ISO 3779).
    Non-North American VINs may not follow this standard.

    Args:
        vin: The 17-character VIN

    Returns:
        The calculated check digit (0-9 or X), or None if calculation fails
    """
    if len(vin) != 17:
        return None

    # VIN character to value mapping
    transliteration = {
        "A": 1,
        "B": 2,
        "C": 3,
        "D": 4,
        "E": 5,
        "F": 6,
        "G": 7,
        "H": 8,
        "J": 1,
        "K": 2,
        "L": 3,
        "M": 4,
        "N": 5,
        "P": 7,
        "R": 9,
        "S": 2,
        "T": 3,
        "U": 4,
        "V": 5,
        "W": 6,
        "X": 7,
        "Y": 8,
        "Z": 9,
        "0": 0,
        "1": 1,
        "2": 2,
        "3": 3,
        "4": 4,
        "5": 5,
        "6": 6,
        "7": 7,
        "8": 8,
        "9": 9,
    }

    # Position weights (position 9 is the check digit, so it's 0)
    weights = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]

    try:
        # Calculate weighted sum
        total = 0
        for i, char in enumerate(vin.upper()):
            if char not in transliteration:
                return None
            total += transliteration[char] * weights[i]

        # Calculate check digit
        remainder = total % 11

        # If remainder is 10, check digit is 'X'
        if remainder == 10:
            return "X"
        else:
            return str(remainder)
    except KeyError, ValueError:
        return None


def format_vin(vin: str) -> str:
    """
    Format a VIN to standard uppercase with no spaces.

    Args:
        vin: The VIN to format

    Returns:
        Formatted VIN in uppercase
    """
    return vin.strip().upper()
