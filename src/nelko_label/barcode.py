"""UPC-A and EAN-13 barcodes."""
from __future__ import annotations

from .errors import LabelError

LEFT = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
EVEN = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"]
RIGHT = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"]
PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def check_digit(digits: list[int]) -> int:
    """Check digit for the digits that come before it."""
    weighted = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - weighted % 10) % 10


def bits(value: str) -> list[bool]:
    """The 95 bars of a UPC-A (12 digits) or EAN-13 (13 digits) code. True is a black bar."""
    if not (value.isascii() and value.isdigit() and len(value) in (12, 13)):
        raise LabelError("invalid_barcode", f"Barcode must be a 12-digit UPC-A or 13-digit EAN-13: {value}")
    digits = [int(c) for c in value]
    expected = check_digit(digits[:-1])
    if expected != digits[-1]:
        raise LabelError("invalid_barcode", f"Invalid barcode check digit in {value}: expected {expected}",
                         "Check the number against the product. The last digit is a checksum.")
    v = ([0] if len(value) == 12 else []) + digits
    pattern = "101"
    for i in range(1, 7):
        pattern += LEFT[v[i]] if PARITY[v[0]][i - 1] == "L" else EVEN[v[i]]
    pattern += "01010"
    for i in range(7, 13):
        pattern += RIGHT[v[i]]
    pattern += "101"
    return [c == "1" for c in pattern]
