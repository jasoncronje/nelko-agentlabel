"""Draws a filled-in template onto a greyscale canvas."""
from __future__ import annotations

import math
from pathlib import Path

import segno
from PIL import Image, ImageDraw

from . import barcode
from .errors import EXIT_TEMPLATE, LabelError
from .fonts import Face, Line, make_line, resolve
from .paths import icon_dirs
from .template import _names, fill, visible

BLACK, WHITE = 0, 255


def rnd(value: float) -> int:
    return math.floor(value + 0.5)


def _color(value, fallback=BLACK) -> int:
    return {"white": WHITE, "black": BLACK}.get(value, fallback)


def render(data: dict, fields: dict[str, str], ws: Path, dot: int = 1) -> tuple[Image.Image, list[dict]]:
    """Returns the artwork and a report on every piece of text drawn.

    `dot` is how many canvas pixels make one printer dot. Lines and outlines are snapped to
    whole dots, so a thin rule cannot fall between two dots and vanish."""
    width, height = data["canvas"]
    image = Image.new("L", (width, height), WHITE)
    antialias = data.get("antialias", True)
    default_case = data.get("case", "none")
    report: list[dict] = []
    for index, element in enumerate(data.get("elements", [])):
        if not visible(element, fields):
            continue
        clip = element.get("clip")
        target = image.copy() if clip else image
        draw = ImageDraw.Draw(target)
        draw.fontmode = "L" if antialias else "1"
        kind = element.get("type")
        if kind in ("rect", "ellipse"):
            _shape(draw, element, dot)
        elif kind == "line":
            _line(draw, element, dot)
        elif kind == "text":
            entry = _text(draw, element, fields, ws, antialias, default_case)
            if entry:
                report.append({"element": index, **entry})
        elif kind == "barcode":
            _barcode(draw, element, fields)
        elif kind == "qr":
            _qr(draw, element, fields)
        elif kind == "image":
            _image(target, element, fields, ws)
        else:
            raise LabelError("template_invalid", f"Unknown element type: {kind}", exit_code=EXIT_TEMPLATE)
        if clip:
            mask = Image.new("L", image.size, 0)
            _shape(ImageDraw.Draw(mask), {**clip, "type": clip.get("shape", "rect"), "fill": "white"})
            image.paste(target, (0, 0), mask)
    rotate = data.get("rotate", 0) % 360
    if rotate == 90:
        image = image.transpose(Image.Transpose.ROTATE_270)   # clockwise
    elif rotate == 270:
        image = image.transpose(Image.Transpose.ROTATE_90)
    elif rotate:
        raise LabelError("template_invalid", "rotate must be 90 or 270", exit_code=EXIT_TEMPLATE)
    return image, report


# ---------------------------------------------------------------- shapes

def _shape(draw: ImageDraw.ImageDraw, element: dict, dot: int = 1) -> None:
    x, y, w, h = element["rect"]
    ellipse = element.get("type") == "ellipse" or element.get("shape") == "ellipse"
    radius = element.get("radius", 0)

    def paint(x0, y0, x1, y1, r, **style):
        if x1 < x0 or y1 < y0:
            return
        if ellipse:
            draw.ellipse([x0, y0, x1, y1], **style)
        elif r > 0:
            draw.rounded_rectangle([x0, y0, x1, y1], radius=r, **style)
        else:
            draw.rectangle([x0, y0, x1, y1], **style)

    if "fill" in element:
        x0, y0 = rnd(x), rnd(y)
        paint(x0, y0, x0 + rnd(w) - 1, y0 + rnd(h) - 1, radius, fill=_color(element["fill"]))
    if "stroke" in element:
        # The stroke is centred on the edge of the rect.
        stroke = max(1, rnd(element["stroke"] / dot)) * dot
        x0, y0 = rnd((x - stroke / 2) / dot) * dot, rnd((y - stroke / 2) / dot) * dot
        x1, y1 = x0 + rnd((w + stroke) / dot) * dot - 1, y0 + rnd((h + stroke) / dot) * dot - 1
        paint(x0, y0, x1, y1, radius + stroke / 2 if radius else 0,
              outline=_color(element.get("strokeColor")), width=stroke)


def _line(draw: ImageDraw.ImageDraw, element: dict, dot: int = 1) -> None:
    (x0, y0), (x1, y1) = element["from"], element["to"]
    width = max(1, rnd(element.get("width", 1) / dot)) * dot
    color = _color(element.get("color"))
    length = math.hypot(x1 - x0, y1 - y0)
    if length == 0:
        return
    dash = [d for d in element.get("dash") or [] if d > 0]
    spans = [(0.0, length)]
    if dash:
        spans, position, i = [], 0.0, 0
        while position < length:
            step = dash[i % len(dash)]
            if i % 2 == 0:
                spans.append((position, min(length, position + step)))
            position += step
            i += 1
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    for start, end in spans:
        ax, ay, bx, by = x0 + ux * start, y0 + uy * start, x0 + ux * end, y0 + uy * end
        if ay == by:      # horizontal: exact rows, centred on the line
            top = rnd((ay - width / 2) / dot) * dot
            draw.rectangle([rnd(min(ax, bx)), top, rnd(max(ax, bx)) - 1, top + width - 1], fill=color)
        elif ax == bx:    # vertical
            left = rnd((ax - width / 2) / dot) * dot
            draw.rectangle([left, rnd(min(ay, by)), left + width - 1, rnd(max(ay, by)) - 1], fill=color)
        else:
            draw.line([(ax, ay), (bx, by)], fill=color, width=width)


# ---------------------------------------------------------------- text

def layouts(text: str, wrap: int) -> list[list[str]]:
    """Candidate line breaks: the text as given, or every way of splitting its words into up to `wrap` lines."""
    if "\n" in text or wrap < 2:
        return [[part.strip(" \t") for part in text.split("\n")]]
    words = [w for w in text.split(" ") if w]
    result = [[" ".join(words)]]

    def split(start: int, remaining: int, acc: list[str]):
        if remaining == 1:
            result.append(acc + [" ".join(words[start:])])
            return
        for end in range(start + 1, len(words)):
            split(end, remaining - 1, acc + [" ".join(words[start:end])])

    for count in range(2, min(wrap, len(words)) + 1):
        split(0, count, [])
    return [r for r in result if len(r) == 1 or all(r)]


def _text(draw, element: dict, fields: dict, ws: Path, antialias: bool, default_case: str) -> dict | None:
    patterns = element["text"] if isinstance(element.get("text"), list) else [element.get("text", "")]
    parts = [fill(str(p), fields) for p in patterns]
    text = element.get("separator", " ").join(p for p in parts if p)
    if not text:
        return None
    if element.get("case", default_case) == "upper":
        text = text.upper()

    bx, by, bw, bh = element["rect"]
    face: Face = resolve(element.get("font"), ws)
    color = _color(element.get("color"))
    tracking = element.get("kern", 0)
    start_size = element.get("size", bh)
    min_size = element.get("minSize", 6)
    font_metrics = element.get("metrics") == "font"
    gap = element.get("lineGap", 0.18 if font_metrics else 0.22)
    baseline_mode = element.get("valign") == "baseline"

    def measure(lines: list[str], size: float) -> tuple[list[Line], float, float]:
        laid = [make_line(face, line, size, tracking) for line in lines]
        width = max((l.width for l in laid), default=0)
        if baseline_mode:
            height = face.cap_height * size
        elif font_metrics:
            height = sum(l.ascent + l.descent for l in laid) + size * gap * (len(laid) - 1)
        else:
            height = laid[-1].bottom - laid[0].top + size * (1 + gap) * (len(laid) - 1)
        return laid, width, height

    def fit(lines: list[str], max_size: float, w: float, h: float) -> tuple[float, list[Line], float]:
        """Largest size from max_size downwards in half-pixel steps that fits, stopping at min_size."""
        steps = max(0, math.ceil((max_size - min_size) / 0.5))

        def fits(n: int) -> bool:
            _, lw, lh = measure(lines, max_size - 0.5 * n)
            return lw <= w and lh <= h

        low, high = 0, steps
        if not fits(0):
            low = min(1, steps)
            while low < high:
                middle = (low + high) // 2
                if fits(middle):
                    high = middle
                else:
                    low = middle + 1
        size = max_size - 0.5 * low
        laid, _, height = measure(lines, size)
        return size, laid, height

    multi_size = element.get("sizeMultiline", start_size)
    best = None
    for candidate in layouts(text, element.get("wrap", 1)):
        cap = multi_size if len(candidate) > 1 else start_size
        size, laid, height = fit(candidate, cap, bw, bh)
        if best is None or size > best[0] + 0.25:     # fewer lines win ties
            best = (size, laid, height, candidate, cap)
    size, lines, block, texts, requested = best
    ax, ay, aw, ah = bx, by, bw, bh
    if len(texts) > 1 and "rectMultiline" in element:
        ax, ay, aw, ah = element["rectMultiline"]
        size, lines, block = fit(texts, multi_size, aw, ah)
    overflow = max(l.width for l in lines) > aw + 0.5 or (not baseline_mode and block > ah + 0.5)

    align = element.get("align", "center")

    def origin(line: Line) -> float:
        if align == "left":
            return ax - line.left
        if align == "right":
            return ax + aw - line.right
        return ax + aw / 2 - (line.left + line.right) / 2

    font = face.at(size)

    def paint(line: Line, baseline: float):
        x0, y0 = rnd(origin(line)), rnd(baseline)
        for ch, pen in zip(line.text, line.pens):
            if not ch.isspace():
                draw.text((x0 + pen if antialias else rnd(x0 + pen), y0), ch, font=font, fill=color, anchor="ls")

    if baseline_mode:
        # Baseline sits on the bottom edge of the rect; extra lines go upward.
        baseline = ay + ah
        for line in reversed(lines):
            paint(line, baseline)
            baseline -= size * (1 + gap)
    elif font_metrics:
        y = ay + ah / 2 - block / 2
        for line in lines:
            y += line.ascent
            paint(line, y)
            y += line.descent + size * gap
    else:
        baseline = ay + ah / 2 - block / 2 - lines[0].top
        for line in lines:
            paint(line, baseline)
            baseline += size * (1 + gap)

    missing = sorted({ch for ch in text if not face.has(ch)})
    entry = {"text": text, "lines": texts, "size": size, "requested_size": requested,
             "cap_height": face.cap_height * size, "overflow": overflow}
    if missing:
        entry["missing_glyphs"] = missing
    return entry


# ---------------------------------------------------------------- barcode, QR, image

def _barcode(draw, element: dict, fields: dict) -> None:
    value = fill(element.get("value", ""), fields)
    if not value:
        return
    bars = barcode.bits(value)
    x, y, w, h = element["rect"]
    module = element.get("module", math.floor(w / len(bars)))
    if module < 1:
        raise LabelError("barcode_too_wide", f"The barcode needs {len(bars)} pixels of width and its box has {w:g}.",
                         "Use a wider box or a larger label.", EXIT_TEMPLATE)
    x0 = x + w / 2 - len(bars) * module / 2
    for i, black in enumerate(bars):
        if black:
            left = rnd(x0 + i * module)
            draw.rectangle([left, rnd(y), left + rnd(module) - 1, rnd(y) + rnd(h) - 1], fill=BLACK)


def _qr(draw, element: dict, fields: dict) -> None:
    """`value` is a pattern or a list of patterns; the first with no empty field is used.
    Modules are whole multiples of `grid` canvas pixels, so they land on printer dots."""
    value = next((v for v in (fill(p, fields) for p in _names(element.get("value"))) if v), None)
    if not value:
        return
    try:
        code = segno.make(value, error=element.get("correction", "M").lower(), micro=False, boost_error=False)
    except (segno.DataOverflowError, ValueError) as error:
        raise LabelError("qr_failed", f"Cannot make a QR code for '{value}': {error}")
    matrix = code.matrix
    count = len(matrix)
    x, y, w, h = element["rect"]
    grid = max(1, element.get("grid", 1))
    module = math.floor(min(w, h) / count / grid) * grid
    if module <= 0:
        raise LabelError("qr_too_long", f"QR value is too long for its box: {value}",
                         "Shorten the value, lower the correction level, or use a bigger box.")
    side = (count + 2) * module       # one module of white border on each side
    x0 = rnd((x + w / 2 - side / 2) / grid) * grid
    y0 = rnd((y + h / 2 - side / 2) / grid) * grid
    draw.rectangle([x0, y0, x0 + side - 1, y0 + side - 1], fill=WHITE)
    for row, cells in enumerate(matrix):
        for column, dark in enumerate(cells):
            if dark:
                left, top = x0 + (column + 1) * module, y0 + (row + 1) * module
                draw.rectangle([left, top, left + module - 1, top + module - 1], fill=BLACK)


def icons(ws: Path) -> dict[str, tuple[str, Path]]:
    """Icon name -> (source, path). Workspace icons hide built-in ones of the same name."""
    found: dict[str, tuple[str, Path]] = {}
    for source, folder in reversed(icon_dirs(ws)):
        if folder.is_dir():
            for file in sorted(folder.glob("*.png")):
                found[file.stem] = (source, file)
    return found


def _image(target: Image.Image, element: dict, fields: dict, ws: Path) -> None:
    name = fill(element.get("src", ""), fields)
    if not name:
        return
    if "/" in name or "\\" in name:
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = ws / path
    else:
        known = icons(ws)
        stem = name[:-4] if name.lower().endswith(".png") else name
        if stem not in known:
            raise LabelError("icon_not_found", f"No icon named '{stem}'.",
                             "Icons: " + ", ".join(sorted(known)) + ". Add your own as a black-on-transparent PNG in templates/icons/.",
                             icons=sorted(known))
        path = known[stem][1]
    try:
        icon = Image.open(path).convert("RGBA")
    except OSError as error:
        raise LabelError("image_unreadable", f"Cannot load image {path}: {error}")
    x, y, w, h = element["rect"]
    scale = min(w / icon.width, h / icon.height)
    size = (max(1, rnd(icon.width * scale)), max(1, rnd(icon.height * scale)))
    icon = icon.resize(size, Image.Resampling.LANCZOS)
    target.paste(icon.convert("L"), (rnd(x + w / 2 - size[0] / 2), rnd(y + h / 2 - size[1] / 2)), icon.getchannel("A"))
