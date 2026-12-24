"""Loading, checking and filling JSON label templates. The format is in docs/templates.md."""
from __future__ import annotations

import copy
import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import EXIT_TEMPLATE, LabelError
from .paths import template_dirs

PRINTERS = ("p21", "pm220")
TOP_KEYS = {"description", "printer", "size", "sizes", "canvas", "rotate", "antialias", "case",
            "output", "outputDir", "fields", "elements"}
FIELD_KEYS = {"required", "default", "choices", "pattern", "patternHelp", "description"}
CONDITION_KEYS = {"if", "ifAny", "unless", "when", "whenNot", "clip"}
ELEMENT_KEYS = {
    "rect": {"rect", "radius", "fill", "stroke", "strokeColor"},
    "ellipse": {"rect", "fill", "stroke", "strokeColor"},
    "line": {"from", "to", "width", "color", "dash"},
    "text": {"text", "rect", "font", "size", "minSize", "align", "valign", "metrics", "wrap",
             "sizeMultiline", "rectMultiline", "lineGap", "color", "kern", "case", "separator"},
    "barcode": {"value", "rect", "module"},
    "qr": {"value", "rect", "grid", "correction"},
    "image": {"src", "rect"},
}
REQUIRED_KEYS = {
    "rect": ["rect"], "ellipse": ["rect"], "line": ["from", "to"], "text": ["text", "rect"],
    "barcode": ["value", "rect"], "qr": ["value", "rect"], "image": ["src", "rect"],
}
SIZE_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)$")


@dataclass
class Template:
    name: str
    path: Path
    source: str      # workspace, user, builtin or file
    data: dict

    @property
    def fields(self) -> dict:
        return self.data.get("fields") or {}


def parse_size(value: str) -> tuple[float, float]:
    match = SIZE_PATTERN.match(str(value).strip().lower())
    if not match:
        raise LabelError("invalid_size", f"Invalid size '{value}'.", "Use millimetres, e.g. 50x30 or 40x14.")
    return float(match.group(1)), float(match.group(2))


# ---------------------------------------------------------------- finding and loading

def available(ws: Path) -> list[Template]:
    """Every template the workspace can see. A workspace template hides a built-in of the same name."""
    found: dict[str, Template] = {}
    for source, folder in reversed(template_dirs(ws)):
        if folder.is_dir():
            for file in sorted(folder.glob("*.json")):
                if file.name == "fonts.json":
                    continue
                try:
                    found[file.stem] = Template(file.stem, file, source, _read(file))
                except LabelError:
                    found[file.stem] = Template(file.stem, file, source, {})
    return [found[name] for name in sorted(found)]


def find(name: str, ws: Path) -> Template:
    if name.endswith(".json") or "/" in name or "\\" in name:
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = ws / path
        if not path.is_file():
            raise LabelError("template_not_found", f"No template file {path}.", "Run: nelko-agentlabel templates")
        return Template(path.stem, path, "file", _read(path))
    for source, folder in template_dirs(ws):
        path = folder / f"{name}.json"
        if path.is_file():
            return Template(name, path, source, _read(path))
    names = [t.name for t in available(ws)]
    close = difflib.get_close_matches(name, names, n=3)
    hint = ("Did you mean: " + ", ".join(close) + "? " if close else "") + "Run: nelko-agentlabel templates"
    raise LabelError("template_not_found", f"No template named '{name}'.", hint, available=names)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise LabelError("template_invalid_json", f"Invalid JSON in {path.name}, line {error.lineno} column {error.colno}: {error.msg}",
                         exit_code=EXIT_TEMPLATE, path=str(path))
    if not isinstance(data, dict):
        raise LabelError("template_invalid", f"{path.name} must be a JSON object.", exit_code=EXIT_TEMPLATE, path=str(path))
    return data


# ---------------------------------------------------------------- validation

def _placeholders(value) -> list[str]:
    patterns = value if isinstance(value, list) else [value]
    return [key for p in patterns if isinstance(p, str) for key in re.findall(r"\{([^{}]*)\}", p)]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_numbers(value, count: int) -> bool:
    return isinstance(value, list) and len(value) == count and all(_is_number(v) for v in value)


def problems(data: dict) -> list[dict]:
    """Everything wrong with a template, each with the JSON path it is at."""
    found: list[dict] = []

    def add(path: str, message: str):
        found.append({"path": path, "message": message})

    def unknown(path: str, key: str, allowed: set[str]):
        close = difflib.get_close_matches(key, sorted(allowed), n=1)
        add(f"{path}.{key}" if path else key, "unknown key" + (f" (did you mean '{close[0]}'?)" if close else ""))

    for key in data:
        if key not in TOP_KEYS:
            unknown("", key, TOP_KEYS)
    if data.get("printer") not in PRINTERS:
        add("printer", "must be 'p21' or 'pm220'")
    sizes = [("size", data.get("size"))] + [(f"sizes[{i}]", s) for i, s in enumerate(data.get("sizes") or [])]
    for path, size in sizes:
        if not isinstance(size, str) or not SIZE_PATTERN.match(size):
            add(path, "must be millimetres like '50x30' (P21: length x width, e.g. '40x14')")
    canvas = data.get("canvas")
    if not (_is_numbers(canvas, 2) and all(isinstance(v, int) and v > 0 for v in canvas)):
        add("canvas", "must be [width, height] in whole pixels")
    if data.get("rotate", 0) not in (0, 90, 270):
        add("rotate", "must be 90 or 270")
    if data.get("case", "none") not in ("upper", "none"):
        add("case", "must be 'upper' or 'none'")

    fields = data.get("fields", {})
    if not isinstance(fields, dict):
        add("fields", "must be an object of field name to options")
        fields = {}
    for name, spec in fields.items():
        if not isinstance(spec, dict):
            add(f"fields.{name}", "must be an object, e.g. {\"required\": true}")
            continue
        for key in spec:
            if key not in FIELD_KEYS:
                unknown(f"fields.{name}", key, FIELD_KEYS)
        if "pattern" in spec:
            try:
                re.compile(spec["pattern"])
            except (re.error, TypeError) as error:
                add(f"fields.{name}.pattern", f"not a valid regular expression: {error}")
        if "choices" in spec and not (isinstance(spec["choices"], list) and all(isinstance(c, str) for c in spec["choices"])):
            add(f"fields.{name}.choices", "must be a list of strings")

    def check_fields(path: str, names):
        for name in names:
            if name not in fields:
                add(path, f"uses field '{name}', which is not declared in fields")

    check_fields("output", _placeholders(data.get("output", "")))
    elements = data.get("elements")
    if not isinstance(elements, list) or not elements:
        add("elements", "must be a non-empty list")
        elements = []
    for index, element in enumerate(elements):
        path = f"elements[{index}]"
        if not isinstance(element, dict):
            add(path, "must be an object")
            continue
        kind = element.get("type")
        if kind not in ELEMENT_KEYS:
            add(f"{path}.type", "must be one of: " + ", ".join(ELEMENT_KEYS))
            continue
        allowed = ELEMENT_KEYS[kind] | CONDITION_KEYS | {"type"}
        for key in element:
            if key not in allowed:
                unknown(path, key, allowed)
        for key in REQUIRED_KEYS[kind]:
            if key not in element:
                add(f"{path}.{key}", f"is required for a {kind} element")
        for key in ("rect", "rectMultiline"):
            if key in element and not _is_numbers(element[key], 4):
                add(f"{path}.{key}", "must be [x, y, width, height]")
        for key in ("from", "to"):
            if key in element and not _is_numbers(element[key], 2):
                add(f"{path}.{key}", "must be [x, y]")
        for key in ("radius", "stroke", "width", "size", "minSize", "sizeMultiline", "lineGap", "kern", "module", "grid"):
            if key in element and not _is_number(element[key]):
                add(f"{path}.{key}", "must be a number")
        if "wrap" in element and not (isinstance(element["wrap"], int) and element["wrap"] >= 1):
            add(f"{path}.wrap", "must be a whole number of lines")
        for key, allowed_values in (("align", ("left", "center", "right")), ("valign", ("baseline", "center")),
                                    ("metrics", ("font", "ink")), ("case", ("upper", "none")),
                                    ("correction", ("L", "M", "Q", "H")), ("fill", ("black", "white")),
                                    ("color", ("black", "white")), ("strokeColor", ("black", "white"))):
            if key in element and element[key] not in allowed_values:
                add(f"{path}.{key}", "must be one of: " + ", ".join(allowed_values))
        for key in ("text", "value", "src"):
            check_fields(f"{path}.{key}", _placeholders(element.get(key, "")))
        for key in ("if", "ifAny", "unless"):
            check_fields(f"{path}.{key}", _names(element.get(key)))
        for key in ("when", "whenNot"):
            if key in element and not isinstance(element[key], dict):
                add(f"{path}.{key}", "must be an object of field name to value or list of values")
            else:
                check_fields(f"{path}.{key}", (element.get(key) or {}).keys())
        clip = element.get("clip")
        if clip is not None and not (isinstance(clip, dict) and _is_numbers(clip.get("rect"), 4)):
            add(f"{path}.clip", "must be an object with rect [x, y, width, height]")
    return found


def check(template: Template) -> None:
    found = problems(template.data)
    if found:
        first = found[0]
        raise LabelError(
            "template_invalid", f"Template '{template.name}' has {len(found)} problem(s). First: {first['path']} {first['message']}",
            f"Run: nelko-agentlabel validate {template.name}", EXIT_TEMPLATE, problems=found, path=str(template.path))


# ---------------------------------------------------------------- fields

def prepare(template: Template, raw: dict[str, str], strict: bool = True) -> dict[str, str]:
    """Apply defaults and check values. Empty fields are left out of the result."""
    specs = template.fields
    for key in raw:
        if strict and key not in specs:
            close = difflib.get_close_matches(key, list(specs), n=1)
            raise LabelError("unknown_field", f"Unknown field '{key}' for template '{template.name}'.",
                             ("Did you mean '" + close[0] + "'? " if close else "") + "Fields: " + ", ".join(sorted(specs)),
                             fields=sorted(specs))
    fields: dict[str, str] = {}
    for key, spec in specs.items():
        value = str(raw.get(key, spec.get("default", "")) or "").replace("\\n", "\n").strip()
        if not value:
            if spec.get("required"):
                raise LabelError("missing_field", f"Missing required field: {key}",
                                 f"Add {key}=VALUE. Run: nelko-agentlabel show {template.name}", field=key)
            continue
        choices = spec.get("choices")
        if choices and value not in choices:
            raise LabelError("invalid_choice", f"{key} must be one of: {', '.join(choices)}", field=key, choices=choices)
        pattern = spec.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            raise LabelError("invalid_value", f"{key} '{value}' does not match {spec.get('patternHelp', pattern)}", field=key)
        fields[key] = value
    return fields


def fill(pattern: str, fields: dict[str, str]) -> str | None:
    """Replace {field} placeholders. None when a referenced field is empty."""
    result = []
    rest = pattern
    while "{" in rest:
        start = rest.index("{")
        end = rest.find("}", start)
        if end < 0:
            break
        value = fields.get(rest[start + 1:end])
        if value is None:
            return None
        result.append(rest[:start])
        result.append(value)
        rest = rest[end + 1:]
    result.append(rest)
    return "".join(result)


def _names(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def visible(element: dict, fields: dict[str, str]) -> bool:
    if not all(name in fields for name in _names(element.get("if"))):
        return False
    any_of = _names(element.get("ifAny"))
    if any_of and not any(name in fields for name in any_of):
        return False
    if any(name in fields for name in _names(element.get("unless"))):
        return False
    for key, expected in (element.get("when") or {}).items():
        if key not in fields or fields[key] not in _names(expected):
            return False
    for key, rejected in (element.get("whenNot") or {}).items():
        if key in fields and fields[key] in _names(rejected):
            return False
    return True


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---------------------------------------------------------------- other label sizes

def scaled(data: dict, sx: float, sy: float) -> dict:
    """The same layout stretched to another label size. Boxes stretch; text refits inside them."""
    out = copy.deepcopy(data)
    k = min(sx, sy)
    out["canvas"] = [max(1, round(data["canvas"][0] * sx)), max(1, round(data["canvas"][1] * sy))]

    def box(values):
        return [values[0] * sx, values[1] * sy, values[2] * sx, values[3] * sy]

    for element in out.get("elements", []):
        for key in ("rect", "rectMultiline"):
            if key in element:
                element[key] = box(element[key])
        for key in ("from", "to"):
            if key in element:
                element[key] = [element[key][0] * sx, element[key][1] * sy]
        for key in ("radius", "size", "sizeMultiline", "kern"):
            if key in element:
                element[key] = element[key] * k
        for key in ("stroke", "width"):
            if key in element:
                element[key] = max(1, round(element[key] * k))
        if "module" in element:
            element["module"] = max(1, int(element["module"] * sx))
        if "dash" in element:
            element["dash"] = [max(1, v * k) for v in element["dash"]]
        clip = element.get("clip")
        if isinstance(clip, dict):
            clip["rect"] = box(clip["rect"])
            if "radius" in clip:
                clip["radius"] = clip["radius"] * k
    return out
