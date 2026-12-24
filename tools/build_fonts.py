"""Build the bundled fonts from the Archivo variable font (SIL OFL 1.1, no Reserved Font Name).

    uv run python tools/build_fonts.py "path/to/Archivo[wdth,wght].ttf" path/to/OFL.txt

Each style is a fixed instance of the variable font. The instances were chosen to match the
width and weight of the Helvetica styles the original templates were designed with.
The font's pair kerning is saved next to each font as `<name>.metrics.json`, because the drawing
library's cross-platform layout does not read GPOS kerning itself.
"""
import json
import shutil
import sys
from io import BytesIO
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

# style -> (wdth, wght, word space in font units)
# Archivo's own word space is about 0.2 em (0.13 em condensed), which runs words together on a
# small label. These are the word spaces of the Helvetica styles the templates were drawn with.
INSTANCES = {
    "regular": (100, 400, 278),
    "medium": (100, 550, 278),
    "bold": (98, 700, 278),
    "condensed-black": (74, 875, 260),
}
CHARS = [chr(c) for c in range(0x20, 0x7F)] + [chr(c) for c in range(0xA0, 0x100)] + list("–—‘’“”•…€™×·°")
OUT = Path(__file__).resolve().parent.parent / "src" / "nelko_agentlabel" / "data" / "fonts"


def kerning_pairs(data: bytes, font: TTFont) -> dict:
    """Pair kerning in font units, keyed by the two characters."""
    hbfont = hb.Font(hb.Face(data))
    cmap = font.getBestCmap()
    advance = {name: font["hmtx"][name][0] for name in font.getGlyphOrder()}
    chars = [c for c in CHARS if ord(c) in cmap]
    by_glyph = {}
    pairs = {}
    features = {"kern": True, "liga": False, "clig": False, "calt": False}
    for left in chars:
        for right in chars:
            key = (cmap[ord(left)], cmap[ord(right)])
            if key not in by_glyph:
                buf = hb.Buffer()
                buf.add_str(left + right)
                buf.guess_segment_properties()
                hb.shape(hbfont, buf, features)
                by_glyph[key] = buf.glyph_positions[0].x_advance - advance[key[0]] if len(buf.glyph_infos) == 2 else 0
            if by_glyph[key]:
                pairs[left + right] = by_glyph[key]
    return pairs


def main():
    source, license_file = sys.argv[1], sys.argv[2]
    OUT.mkdir(parents=True, exist_ok=True)
    for style, (wdth, wght, space) in INSTANCES.items():
        font = instancer.instantiateVariableFont(TTFont(source), {"wdth": wdth, "wght": wght})
        buffer = BytesIO()
        font.save(buffer)
        pairs = kerning_pairs(buffer.getvalue(), font)
        target = OUT / f"archivo-{style}.ttf"
        font.save(target)
        metrics = {"unitsPerEm": font["head"].unitsPerEm, "advances": {" ": space, "\u00a0": space},
                   "pairs": dict(sorted(pairs.items()))}
        target.with_suffix(".metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"{target.name}: wdth={wdth} wght={wght}, {len(pairs)} kerning pairs, {target.stat().st_size // 1024} KB")
    shutil.copyfile(license_file, OUT / "OFL.txt")


main()
