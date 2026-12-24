"""Renders the labels for one request: fills the template, saves artwork and preview, runs the checks."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import raster
from .errors import LabelError
from .render import render
from .template import Template, check, fill, parse_size, prepare, scaled, slug


@dataclass
class Label:
    name: str
    directory: Path
    art: Path
    preview: Path | None
    fields: dict[str, str]
    width: int
    height: int
    text: list[dict]
    warnings: list[dict]
    ids: list[str] = field(default_factory=list)   # one per copy, in print order

    def to_dict(self) -> dict:
        return {"name": self.name, "copies": len(self.ids), "ids": self.ids, "fields": self.fields,
                "art": str(self.art), "preview": str(self.preview) if self.preview else None,
                "raster": {"width": self.width, "height": self.height},
                "text": self.text, "warnings": self.warnings}


@dataclass
class Job:
    template: str
    printer: str
    size: str
    labels: list[Label]

    @property
    def batch(self) -> list[tuple[str, Path]]:
        """(id, artwork) for every copy, in the order the labels were asked for."""
        entries = [(label_id, label.art) for label in self.labels for label_id in label.ids]
        return sorted(entries, key=lambda entry: int(entry[0].rsplit("-", 1)[1]))

    def to_dict(self) -> dict:
        return {"template": self.template, "printer": self.printer, "size": self.size,
                "labels": [label.to_dict() for label in self.labels]}


def read_records(path: str, cli_fields: dict[str, str], copies: int) -> list[dict[str, str]]:
    """`--data` file: a list of labels, or {"labels": [...]}. Each may carry its own `copies`."""
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise LabelError("data_unreadable", f"Cannot read {path}: {error}")
    items = data.get("labels") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise LabelError("data_invalid", "--data must be a list of labels or {\"labels\": [...]}.")
    records = []
    for item in items:
        record = dict(cli_fields)
        record.update({key: str(value) for key, value in item.items() if key not in ("copies", "id")})
        count = item.get("copies", copies)
        records += [record] * (count if isinstance(count, int) and count > 0 else copies)
    return records


def build(template: Template, records: list[dict[str, str]], ws: Path, *, out: str | None = None,
          size: str | None = None, preview: bool = True, loose_keys: bool = False,
          cli_keys: frozenset[str] = frozenset()) -> Job:
    """Render every record. Identical labels are rendered once and counted as copies."""
    check(template)
    data = template.data
    printer = data["printer"]
    design = parse_size(data["size"])
    target = parse_size(size) if size else design
    width, height = raster.raster_size(printer, *target)
    extra_warnings: list[dict] = []
    suffix = ""
    if target != design:
        design_width, design_height = raster.raster_size(printer, *design)
        sx, sy = width / design_width, height / design_height
        if data.get("rotate", 0) in (90, 270):
            sx, sy = sy, sx     # the canvas is drawn before it is turned
        data = scaled(data, sx, sy)
        suffix = "-" + f"{target[0]:g}x{target[1]:g}"
        if target not in [parse_size(s) for s in template.data.get("sizes", [])]:
            extra_warnings.append({"code": "untested_size",
                                   "message": f"'{template.name}' was designed for {template.data['size']} and stretched to "
                                              f"{target[0]:g}x{target[1]:g}. Look at the preview before printing."})

    # Canvas pixels per printer dot, when that is a whole number (e.g. 2 for an 800x480 canvas on 400x240 dots).
    canvas = data["canvas"][::-1] if data.get("rotate", 0) in (90, 270) else data["canvas"]
    ratio = max(canvas[0] / width, canvas[1] / height)
    dot = round(ratio) if ratio >= 1 and abs(ratio - round(ratio)) < 0.02 * ratio else 1

    pattern = data.get("output") or "{" + (sorted(template.fields)[0] if template.fields else "label") + "}"
    group = data.get("outputDir") or template.name
    labels: dict[str, Label] = {}
    for index, raw in enumerate(records):
        if loose_keys:   # --data records may carry extra keys; only command-line fields are strict
            raw = {k: v for k, v in raw.items() if k in template.fields or k in cli_keys}
        fields = prepare(template, raw)
        everything = {key: fields.get(key, "") for key in template.fields}
        name = (slug(fill(pattern, everything) or "") or "label") + suffix
        label = labels.get(name)
        if label is None:
            directory = Path(out).expanduser().resolve() if out else ws / "output" / group / name
            directory.mkdir(parents=True, exist_ok=True)
            art, text = render(data, fields, ws, dot)
            art_path = directory / f"{printer}-art.png"
            art.save(art_path)
            page = raster.rasterize(art, width, height)
            mono = raster.monochrome(page)
            scale = min(width / art.width, height / art.height)
            for entry in text:
                entry["size"] = round(entry["size"], 2)
                entry["cap_height_mm"] = round(entry.pop("cap_height") * scale / raster.DOTS_PER_MM, 2)
            preview_path = None
            if preview:
                preview_path = directory / f"{printer}-preview.png"
                mono.save(preview_path)
            saved = {"template": template.name, "fields": fields}
            if size:
                saved["size"] = f"{target[0]:g}x{target[1]:g}"
            (directory / "fields.json").write_text(json.dumps(saved, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                                   encoding="utf-8")
            label = labels[name] = Label(name, directory, art_path, preview_path, fields, width, height, text,
                                         extra_warnings + raster.checks(printer, mono, text, scale))
        label.ids.append(f"{name}-{index + 1}")
    return Job(template.name, printer, f"{target[0]:g}x{target[1]:g}", list(labels.values()))


def saved(path: str, ws: Path, printer: str | None = None, size: str | None = None) -> tuple[str, tuple[float, float], Path, str]:
    """Find artwork that was rendered earlier: (printer, size, artwork, name).

    `path` is a label folder under output/ or a PNG. The printer comes from the file name
    (`p21-art.png`), the size from `fields.json` or the template it names; both can be given instead."""
    from .template import PRINTERS, find

    target = Path(path).expanduser()
    if not target.is_absolute() and not target.exists():
        target = ws / target
    if target.is_dir():
        found = {p: target / f"{p}-art.png" for p in PRINTERS if (target / f"{p}-art.png").is_file()}
        if not found:
            raise LabelError("art_not_found", f"No saved artwork in {target}.",
                             "Give a label folder under output/ (it holds p21-art.png or pm220-art.png), or a PNG.")
        if printer is None and len(found) > 1:
            raise LabelError("printer_needed", f"{target} holds artwork for both printers.", "Add --printer p21 or --printer pm220.")
        printer = printer or next(iter(found))
        if printer not in found:
            raise LabelError("art_not_found", f"No {printer} artwork in {target}.")
        art, folder, name = found[printer], target, target.name
    elif target.is_file():
        art, folder, name = target, target.parent, target.parent.name if target.name.endswith("-art.png") else target.stem
        guessed = target.name.split("-")[0]
        printer = printer or (guessed if guessed in PRINTERS else None)
        if printer is None:
            raise LabelError("printer_needed", f"Cannot tell which printer {target.name} is for.",
                             "Add --printer p21 or --printer pm220.")
    else:
        raise LabelError("art_not_found", f"{path} does not exist.", "Give a label folder under output/, or a PNG.")

    if size is None:
        try:
            record = json.loads((folder / "fields.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            record = {}
        size = record.get("size")
        if size is None and record.get("template"):
            try:
                template = find(record["template"], ws)
                if template.data.get("printer") == printer:
                    size = template.data.get("size")
            except LabelError:
                pass
    if size is None:
        raise LabelError("size_needed", f"Cannot tell which label size {art.name} was made for.",
                         "Add --size, e.g. --size 40x14 for the P21 or --size 50x30 for the PM220.")
    return printer, parse_size(size), art, slug(name) or "label"
