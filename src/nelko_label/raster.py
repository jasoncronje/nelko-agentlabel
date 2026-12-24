"""Turns artwork into the exact dots a printer gets, and into the bytes sent to it.

Both printers are 203 DPI and speak TSPL. Protocol facts for the P21 come from
https://github.com/agiledivider/LabelPrinter-esp/blob/main/NelkoProtocol.md
"""
from __future__ import annotations

import math

from PIL import Image

from .errors import LabelError

DPI = 203.0
DOTS_PER_MM = DPI / 25.4
P21_HEAD_DOTS = 96       # the P21 head is 12 mm wide, even on wider stock
P21_FEED_ALLOWANCE = 36  # dots of feed the P21 keeps for itself on each label
PM220_HEAD_MM = 48.0     # printable width of the PM220


def dots(mm: float) -> int:
    return math.floor(mm * DOTS_PER_MM + 0.5)


def raster_size(printer: str, length_mm: float, width_mm: float) -> tuple[int, int]:
    """Raster size in dots for a label size as written in a template (`50x30`, or `40x14` for the P21)."""
    if printer == "p21":
        if not (15 <= length_mm <= 75 and 12 <= width_mm <= 15):
            raise LabelError("invalid_size", f"P21 size {length_mm:g}x{width_mm:g} is out of range.",
                             "P21 sizes are LENGTHxWIDTH: length 15 to 75 mm, width 12 to 15 mm, e.g. 40x14.")
        return max(1, dots(length_mm) - P21_FEED_ALLOWANCE), P21_HEAD_DOTS
    if length_mm <= 0 or width_mm <= 0:
        raise LabelError("invalid_size", "Label size must be positive.")
    return dots(length_mm), dots(width_mm)


def rasterize(art: Image.Image, width: int, height: int) -> Image.Image:
    """Fit the artwork onto a white page of the printer's size, in greyscale."""
    if art.mode != "L":
        background = Image.new("RGBA", art.size, (255, 255, 255, 255))
        background.alpha_composite(art.convert("RGBA"))
        art = background.convert("L")
    if art.size == (width, height):
        return art.copy()
    scale = min(width / art.width, height / art.height)
    size = (max(1, math.floor(art.width * scale + 0.5)), max(1, math.floor(art.height * scale + 0.5)))
    if width - size[0] <= 1 and height - size[1] <= 1:
        size = (width, height)   # a label length that rounds a dot short: fill the page
    whole = art.width % size[0] == 0 and art.height % size[1] == 0
    page = Image.new("L", (width, height), 255)
    page.paste(art.resize(size, Image.Resampling.BOX if whole else Image.Resampling.LANCZOS),
               ((width - size[0]) // 2, (height - size[1]) // 2))
    return page


def monochrome(page: Image.Image) -> Image.Image:
    """What the printer prints: every pixel darker than mid-grey becomes a dot."""
    return page.point(lambda value: 0 if value < 128 else 255, mode="1")


def pm220_window(width: int) -> tuple[int, int]:
    """(first column, columns) of the raster the PM220 head can reach.

    The 48 mm head sits about 0.5 mm right of centre on 50 mm stock, so the window is taken
    0.5 mm further right, which lands the artwork 0.5 mm left on the label."""
    printable = min(width, dots(PM220_HEAD_MM))
    return min(width - printable, (width - printable) // 2 + dots(0.5)), printable


def _pack(mono: Image.Image) -> tuple[bytes, int]:
    """Rows packed 8 dots to a byte, most significant bit first. A zero bit is ink."""
    row_bytes = (mono.width + 7) // 8
    padded = Image.new("1", (row_bytes * 8, mono.height), 255)
    padded.paste(mono, (0, 0))
    return padded.tobytes(), row_bytes


DENSITY = 15              # darkest; thin lines came out weak at 10 on real labels
DENSITY_RANGE = (1, 15)   # TSPL: 15 is the hottest head, so the darkest print


def pm220_payload(mono: Image.Image, width_mm: float, height_mm: float, density: int | None = None) -> bytes:
    x, printable = pm220_window(mono.width)
    data, row_bytes = _pack(mono.crop((x, 0, x + printable, mono.height)))
    header = (f"SIZE {float(width_mm)} mm,{float(height_mm)} mm\r\nDENSITY {DENSITY if density is None else density}\r\nDIRECTION 0,0\r\nREFERENCE 0,0\r\nCLS\r\n"
              f"BITMAP 0,0,{row_bytes},{mono.height},0,")
    return header.encode() + data + b"\r\nPRINT 1,1\r\n"


def p21_payload(mono: Image.Image, length_mm: float, width_mm: float, density: int | None = None) -> bytes:
    # Turn the landscape raster clockwise into 96 head dots by feed length.
    turned = mono.transpose(Image.Transpose.ROTATE_270)
    data, row_bytes = _pack(turned)
    header = (f"\r\nSIZE {float(width_mm)} mm,{float(length_mm)} mm\r\nGAP 5 mm,0 mm\r\nDIRECTION 0,0\r\n"
              f"DENSITY {DENSITY if density is None else density}\r\nCLS\r\nBITMAP 0,0,{row_bytes},{turned.height},1,")
    return header.encode() + data + b"\r\nPRINT 1\r\n"


def payload(printer: str, mono: Image.Image, length_mm: float, width_mm: float, density: int | None = None) -> bytes:
    build = p21_payload if printer == "p21" else pm220_payload
    return build(mono, length_mm, width_mm, density)


# ---------------------------------------------------------------- checks

MIN_CAP_HEIGHT_MM = 0.75   # about 6 dots: smaller text is hard to read off a thermal label


def checks(printer: str, mono: Image.Image, text: list[dict], scale: float) -> list[dict]:
    """Problems an agent should know about without having to look at the preview."""
    warnings: list[dict] = []

    def warn(code: str, message: str, **extra):
        warnings.append({"code": code, "message": message, **extra})

    ink = mono.point(lambda value: 255 if value == 0 else 0, mode="L")
    if ink.getbbox() is None:
        warn("blank_label", "The label has no ink on it.")
        return warnings
    x0, x1 = 0, mono.width
    if printer == "pm220":
        start, printable = pm220_window(mono.width)
        x0, x1 = start, start + printable
        outside = [box for box in ((0, 0, x0, mono.height), (x1, 0, mono.width, mono.height)) if box[2] > box[0]]
        if any(ink.crop(box).getbbox() for box in outside):
            warn("ink_cropped", f"Ink outside the {PM220_HEAD_MM:g} mm the PM220 head can reach will not print.")
    edges = {"left": (x0, 0, x0 + 1, mono.height), "right": (x1 - 1, 0, x1, mono.height),
             "top": (x0, 0, x1, 1), "bottom": (x0, mono.height - 1, x1, mono.height)}
    touching = [name for name, box in edges.items() if ink.crop(box).getbbox()]
    if touching:
        warn("ink_at_edge", "Ink reaches the " + ", ".join(touching) + " edge of the printable area and may be cut off.",
             edges=touching)
    for entry in text:
        label = entry["text"].replace("\n", " / ")
        if entry["overflow"]:
            warn("text_overflow", f"'{label}' does not fit its box even at the smallest size.", element=entry["element"])
        if entry["cap_height_mm"] < MIN_CAP_HEIGHT_MM:
            warn("text_small", f"'{label}' prints {entry['cap_height_mm']:.1f} mm tall, which is hard to read.",
                 element=entry["element"])
        if entry.get("missing_glyphs"):
            warn("missing_glyph", f"The font has no glyph for: {' '.join(entry['missing_glyphs'])}", element=entry["element"])
    return warnings
