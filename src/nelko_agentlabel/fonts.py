"""Fonts and text measurement.

Text is laid out glyph by glyph from metrics measured once per font, so a label comes out the
same on macOS, Windows and Linux. Nothing here depends on fonts installed on the machine.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import ImageFont

from .errors import EXIT_TEMPLATE, LabelError
from .paths import DATA, template_dirs

REF = 1000  # glyphs are measured at this pixel size and scaled

BUILTIN = {
    "regular": "archivo-regular.ttf",
    "medium": "archivo-medium.ttf",
    "bold": "archivo-bold.ttf",
    "condensed-black": "archivo-condensed-black.ttf",
}
# Names used by templates written for the original macOS-only tool.
LEGACY = {
    "Helvetica": "regular",
    "HelveticaNeue": "regular",
    "HelveticaNeue-Medium": "medium",
    "Helvetica-Bold": "bold",
    "HelveticaNeue-Bold": "bold",
    "HelveticaNeue-CondensedBlack": "condensed-black",
}
DEFAULT = "bold"


class Face:
    def __init__(self, path: Path, index: int = 0):
        self.path = path
        self.index = index
        try:
            self._ref = ImageFont.truetype(str(path), REF, index=index, layout_engine=ImageFont.Layout.BASIC)
        except OSError as error:
            raise LabelError("font_unreadable", f"Cannot read font {path}: {error}",
                             "Use a .ttf, .otf or .ttc file.", EXIT_TEMPLATE)
        ascent, descent = self._ref.getmetrics()
        self.ascent = ascent / REF
        self.descent = descent / REF
        self._glyphs: dict[str, tuple[float, tuple[float, float, float, float] | None]] = {}
        self._sized: dict[float, ImageFont.FreeTypeFont] = {}
        # Optional side file: pair kerning and advance overrides, in font units.
        self._kern: dict[str, float] = {}
        self._advances: dict[str, float] = {}
        metrics_file = path.with_suffix(".metrics.json")
        if metrics_file.is_file():
            data = json.loads(metrics_file.read_text(encoding="utf-8"))
            units = data["unitsPerEm"]
            self._kern = {pair: value / units for pair, value in data.get("pairs", {}).items()}
            self._advances = {ch: value / units for ch, value in data.get("advances", {}).items()}
        cap = self.glyph("H")[1]
        self.cap_height = -cap[1] if cap else 0.7
        self._missing = self.glyph("\uffff")

    def glyph(self, ch: str) -> tuple[float, tuple[float, float, float, float] | None]:
        """(advance, ink box) in ems. The ink box is (left, top, right, bottom) from the pen
        position on the baseline, y down, or None for a glyph with no ink."""
        cached = self._glyphs.get(ch)
        if cached is None:
            advance = self._advances.get(ch, self._ref.getlength(ch) / REF)
            box = None
            if not ch.isspace():
                mask, offset = self._ref.getmask2(ch, anchor="ls")
                ink = mask.getbbox() if mask.size[0] and mask.size[1] else None
                if ink:
                    box = ((offset[0] + ink[0]) / REF, (offset[1] + ink[1]) / REF,
                           (offset[0] + ink[2]) / REF, (offset[1] + ink[3]) / REF)
            cached = self._glyphs[ch] = (advance, box)
        return cached

    def has(self, ch: str) -> bool:
        """False when the font would draw its 'missing glyph' box for this character."""
        return ch.isascii() or ch.isspace() or self.glyph(ch) != self._missing

    def kern(self, left: str, right: str) -> float:
        return self._kern.get(left + right, 0.0)

    def at(self, size: float) -> ImageFont.FreeTypeFont:
        font = self._sized.get(size)
        if font is None:
            font = self._sized[size] = ImageFont.truetype(
                str(self.path), size, index=self.index, layout_engine=ImageFont.Layout.BASIC)
        return font


@dataclass
class Line:
    text: str
    pens: list[float]   # pen x of each character, in pixels from the line origin
    left: float         # ink bounds from the line origin on the baseline, y down
    top: float
    right: float
    bottom: float
    ascent: float
    descent: float

    @property
    def width(self) -> float:
        return self.right - self.left


def make_line(face: Face, text: str, size: float, tracking: float = 0.0) -> Line:
    """Lay out one line. `tracking` is extra pixels after every glyph (the template's `kern`)."""
    pens: list[float] = []
    x = 0.0
    left = top = right = bottom = None
    previous = None
    for ch in text:
        if previous is not None:
            x += face.kern(previous, ch) * size
        pens.append(x)
        advance, box = face.glyph(ch)
        if box:
            l, t, r, b = x + box[0] * size, box[1] * size, x + box[2] * size, box[3] * size
            left = l if left is None else min(left, l)
            right = r if right is None else max(right, r)
            top = t if top is None else min(top, t)
            bottom = b if bottom is None else max(bottom, b)
        x += advance * size + tracking
        previous = ch
    return Line(text, pens, left or 0.0, top or 0.0, right or 0.0, bottom or 0.0,
                face.ascent * size, face.descent * size)


_faces: dict[tuple[str, int], Face] = {}


def _aliases(ws: Path) -> dict[str, tuple[str, Path]]:
    """User font names from `templates/fonts.json`, e.g. {"brand": "fonts/Brand.ttf"}."""
    found: dict[str, tuple[str, Path]] = {}
    for _, folder in reversed(template_dirs(ws)[:2]):
        file = folder / "fonts.json"
        if file.is_file():
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise LabelError("fonts_file_invalid", f"Invalid JSON in {file}: {error}", exit_code=EXIT_TEMPLATE)
            for name, target in data.items():
                found[name] = (str(target), folder)
    return found


def resolve(name: str | None, ws: Path) -> Face:
    """A built-in style, a name from `templates/fonts.json`, or a path to a font file.
    Append `#N` to a path to pick face N of a .ttc collection."""
    name = name or DEFAULT
    aliases = _aliases(ws)
    base = ws
    seen = set()
    while name in aliases and name not in seen:
        seen.add(name)
        name, base = aliases[name]
    name = LEGACY.get(name, name)
    if name in BUILTIN:
        path, index = DATA / "fonts" / BUILTIN[name], 0
    else:
        file, _, face_index = name.partition("#")
        path = Path(file).expanduser()
        if not path.is_absolute():
            path = base / path
        index = int(face_index) if face_index.isdigit() else 0
        if not path.is_file():
            raise LabelError(
                "unknown_font", f"Unknown font '{name}'.",
                "Use one of: " + ", ".join(BUILTIN) + ". Or give a path to a .ttf file, "
                "or name one in templates/fonts.json.", EXIT_TEMPLATE)
    key = (str(path), index)
    if key not in _faces:
        _faces[key] = Face(path, index)
    return _faces[key]
