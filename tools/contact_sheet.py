"""Render every built-in template with the sample data and tile the previews into one image.

    uv run python tools/contact_sheet.py OUT.png
"""
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from nelko_agentlabel.fonts import resolve
from nelko_agentlabel.labels import build
from nelko_agentlabel.template import find

root = Path(__file__).resolve().parent.parent
samples = json.loads((root / "tests" / "samples.json").read_text(encoding="utf-8"))
ws = Path(tempfile.mkdtemp())
caption = resolve("regular", ws).at(16)
tiles = []
for name in sorted(samples):
    for label in build(find(name, ws), samples[name], ws).labels:
        preview = Image.open(label.preview).convert("L")
        notes = ", ".join(w["code"] for w in label.warnings) or "no warnings"
        tiles.append((preview, f"{name}  {label.width}x{label.height} dots  [{notes}]"))
        for w in label.warnings:
            print(f"{name}/{label.name}: [{w['code']}] {w['message']}")

column_width, gap = 660, 20
columns = [[], [], []]
heights = [0, 0, 0]
for tile in tiles:
    i = heights.index(min(heights))
    columns[i].append(tile)
    heights[i] += tile[0].height + 34 + gap
sheet = Image.new("L", (len(columns) * (column_width + gap) + gap, max(heights) + gap), 205)
draw = ImageDraw.Draw(sheet)
for i, column in enumerate(columns):
    x, y = gap + i * (column_width + gap), gap
    for preview, title in column:
        draw.text((x, y), title, font=caption, fill=0)
        sheet.paste(preview, (x, y + 24))
        y += preview.height + 34 + gap
sheet.save(sys.argv[1])
print(f"{len(tiles)} labels -> {sys.argv[1]}")
