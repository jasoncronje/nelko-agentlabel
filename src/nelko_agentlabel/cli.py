"""Command line. Every command takes --json: one JSON object on stdout, logs on stderr."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import __version__, labels, template as templates
from .template import parse_size
from .errors import EXIT_UNEXPECTED, LabelError
from .paths import DATA, workspace
from .render import icons


def _emit(args, payload: dict, text: str) -> None:
    if args.json:
        print(json.dumps({"ok": True, **payload}, indent=2, ensure_ascii=False))
    elif text:
        print(text)


def _field_summary(spec: dict) -> dict:
    return {key: spec[key] for key in ("required", "default", "choices", "pattern", "description") if key in spec}


def _describe(t: templates.Template) -> dict:
    data = t.data
    return {"name": t.name, "source": t.source, "path": str(t.path), "printer": data.get("printer"),
            "size": data.get("size"), "sizes": data.get("sizes", []), "description": data.get("description", ""),
            "fields": {name: _field_summary(spec) for name, spec in t.fields.items()}}


def _fields_line(t: templates.Template) -> str:
    parts = []
    for name in sorted(t.fields):
        spec = t.fields[name]
        part = name + ("*" if spec.get("required") else "")
        if spec.get("choices"):
            part += "(" + "|".join(spec["choices"]) + ")"
        parts.append(part)
    return " ".join(parts)


def cmd_templates(args) -> None:
    found = templates.available(workspace(args.dir))
    lines = [f"{t.name}  [{t.data.get('printer', '?')} {t.data.get('size', '')}]  {t.data.get('description', '')}\n    {_fields_line(t)}"
             for t in found]
    _emit(args, {"templates": [_describe(t) for t in found]}, "\n".join(lines) + "\n\n* = required")


def cmd_show(args) -> None:
    t = templates.find(args.template, workspace(args.dir))
    info = _describe(t)
    text = [f"{t.name}  [{info['printer']} {info['size']}]  ({t.source}: {t.path})", info["description"], "", "Fields:"]
    for name, spec in info["fields"].items():
        notes = [key if key == "required" else f"{key}: {spec[key]}" for key in spec if spec[key] not in (False, None)]
        text.append(f"  {name}" + (f"  ({', '.join(notes)})" if notes else ""))
    _emit(args, {**info, "template": t.data}, "\n".join(text))


def cmd_icons(args) -> None:
    found = icons(workspace(args.dir))
    _emit(args, {"icons": [{"name": name, "source": source, "path": str(path)} for name, (source, path) in sorted(found.items())]},
          ", ".join(sorted(found)))


def cmd_validate(args) -> None:
    t = templates.find(args.template, workspace(args.dir))
    found = templates.problems(t.data)
    if found:
        raise LabelError("template_invalid", f"{t.name}: {len(found)} problem(s)\n" + "\n".join(f"  {p['path']}: {p['message']}" for p in found),
                         "Fix these in " + str(t.path), 3, problems=found, path=str(t.path))
    _emit(args, {"template": t.name, "path": str(t.path), "problems": []}, f"{t.name}: valid")


def cmd_new(args) -> None:
    ws = workspace(args.dir)
    source = templates.find(args.source, ws)
    name = templates.slug(args.name)
    target = ws / "templates" / f"{name}.json"
    if not name:
        raise LabelError("invalid_name", "A template name needs letters or digits.")
    if target.exists():
        raise LabelError("template_exists", f"{target} already exists.", "Edit it, or pick another name.")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source.path, target)
    _emit(args, {"template": name, "path": str(target), "copied_from": source.name},
          f"created: {target} (copy of {source.name})\nEdit it, then: nelko-agentlabel validate {name}")


def _parse_fields(values: list[str]) -> dict[str, str]:
    fields = {}
    for value in values:
        key, separator, rest = value.partition("=")
        if not separator or not key:
            raise LabelError("bad_argument", f"Unexpected argument: {value}", "Give fields as name=value, quoted if they contain spaces.")
        fields[key] = rest
    return fields


def _build(args):
    ws = workspace(args.dir)
    t = templates.find(args.template, ws)
    fields = _parse_fields(args.fields)
    if args.copies < 1:
        raise LabelError("bad_argument", "--copies must be 1 or more.")
    records = labels.read_records(args.data, fields, args.copies) if args.data else [fields] * args.copies
    return labels.build(t, records, ws, out=args.out, size=args.size, preview=not args.no_preview,
                        loose_keys=bool(args.data), cli_keys=frozenset(fields))


def _render_lines(job) -> list[str]:
    lines = []
    for label in job.labels:
        lines.append(f"rendered: {label.art}")
        if label.preview:
            lines.append(f"preview: {label.preview} ({label.width}x{label.height})")
        for entry in label.text:
            lines.append(f"text: '{entry['text'].replace(chr(10), ' / ')}' at size {entry['size']:g}, {entry['cap_height_mm']:g} mm tall")
        lines += [f"warning: [{w['code']}] {w['message']}" for w in label.warnings]
    return lines


def cmd_render(args) -> None:
    job = _build(args)
    _emit(args, job.to_dict(), "\n".join(_render_lines(job)))


NOTE = "Transmitted is not printed: the printers do not confirm output. Check the labels that came out."


def _send(args, printer: str, size, batch, template=None, payload=None, lines=None) -> None:
    from . import printing

    def progress(label_id: str) -> None:   # one line per label as it goes out; stdout stays pure JSON with --json
        print(f"transmitted-id: {label_id}", file=sys.stderr if args.json else sys.stdout, flush=True)

    if not args.json and lines:
        print("\n".join(lines), flush=True)
    record = printing.send(printer, size, batch, device=args.device, template=template, density=args.density,
                           on_transmitted=progress)
    count = len(record["labels"])
    text = [f"warning: [{w['code']}] {w['message']}" for w in record["warnings"]]
    text.append(f"transmitted: {count} label{'s' if count != 1 else ''} to the {printer.upper()} (job {record['id']}). {NOTE}")
    _emit(args, {**(payload or {}), "job": record, "note": NOTE}, "\n".join(text))


def cmd_print(args) -> None:
    job = _build(args)
    _send(args, job.printer, parse_size(job.size), job.batch, job.template, job.to_dict(), _render_lines(job))


def cmd_reprint(args) -> None:
    if args.copies < 1:
        raise LabelError("bad_argument", "--copies must be 1 or more.")
    printer, size, art, name = labels.saved(args.path, workspace(args.dir), args.printer, args.size)
    batch = [(f"{name}-{index + 1}", art) for index in range(args.copies)]
    _send(args, printer, size, batch, None, {"art": str(art), "printer": printer, "size": f"{size[0]:g}x{size[1]:g}"},
          [f"reprinting: {art}"])


def cmd_status(args) -> None:
    from . import printing
    info = printing.info(args.printer, args.device)
    text = f"{args.printer.upper()}: " + ("ready" if info["ready"] else f"not ready (status 0x{info['status']:02x})")
    if args.printer == "p21":
        text += f", roll {info['roll'] or 'has no readable size tag'}, firmware {info['firmware']}"
    _emit(args, info, text + f", {info['dpi']} DPI, device {info['device']}")


def cmd_discover(args) -> None:
    from . import bluetooth
    found = bluetooth.discover(args.printer)
    lines = [f"{d['name']}  {d['address']}" + ("  (paired)" if d.get("paired") else "") + ("  (saved)" if d.get("saved") else "")
             for d in found]
    _emit(args, {"printer": args.printer, "devices": found},
          "\n".join(lines) if lines else f"No {args.printer.upper()} found. Turn it on and close the Nelko phone app.")


def cmd_selftest(args) -> None:
    from . import printing
    record = printing.selftest(args.device)
    _emit(args, {"job": record, "note": NOTE}, f"transmitted: the P21's built-in test label (job {record['id']}). {NOTE}")


def cmd_doctor(args) -> None:
    from . import doctor
    checks = doctor.run(workspace(args.dir), offline=args.offline)
    healthy = all(check["ok"] is not False for check in checks)
    lines = []
    for check in checks:
        lines.append(f"{ {True: 'ok  ', False: 'FAIL', None: 'skip'}[check['ok']] }  {check['name']}: {check['detail']}")
        if check.get("hint"):
            lines.append(f"      fix: {check['hint']}")
    lines.append("" if healthy else "\nSome checks failed. Fix those marked FAIL, then run doctor again.")
    _emit(args, {"healthy": healthy, "checks": checks}, "\n".join(lines).rstrip())


def cmd_jobs(args) -> None:
    from . import jobs
    records = jobs.history(1 if args.last else args.count)
    if args.last:
        if not records:
            raise LabelError("no_jobs", "No print jobs have been recorded on this computer yet.")
        record = records[0]
        lines = [f"job {record['id']}: {record['state']}, {record['printer'].upper()}"
                 + (f", {record['template']}" if record.get("template") else "") + f", started {record['started']}"]
        lines += [f"  {label['state']:<12} {label['id']}" for label in record["labels"]]
        if record.get("error"):
            lines.append(f"  error: {record['error'].get('message', '')}")
        _emit(args, {"job": record, "summary": jobs.summary(record)}, "\n".join(lines))
        return
    lines = [f"{r['id']}  {r['state']:<11} {r['printer']:<5} "
             + ", ".join(f"{len(ids)} {state}" for state, ids in jobs.summary(r).items())
             + (f"  {r['template']}" if r.get("template") else "") for r in records]
    _emit(args, {"jobs": records}, "\n".join(lines) if lines else "No print jobs recorded yet.")


def cmd_guide(args) -> None:
    text = (DATA / "guide.md").read_text(encoding="utf-8")
    _emit(args, {"guide": text}, text)


def build_parser() -> argparse.ArgumentParser:
    def common_options(**default):
        # The same options are accepted before and after the command. On the
        # command they have no default, so they never undo the ones before it.
        options = argparse.ArgumentParser(add_help=False)
        options.add_argument("--json", action="store_true", help="print one JSON object instead of text", **default)
        options.add_argument("--dir", metavar="DIR", help="workspace folder holding templates/ and output/ (default: current folder)", **default)
        return options

    common = common_options(default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(prog="nelko-agentlabel", parents=[common_options()],
                                     description="Label printing for Nelko P21 and PM220. Agents: run `nelko-agentlabel guide` first.")
    parser.add_argument("--version", action="version", version=f"nelko-agentlabel {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, function, help_text):
        command = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        command.set_defaults(function=function)
        return command

    add("guide", cmd_guide, "how to use this tool, written for AI agents")
    add("templates", cmd_templates, "list templates and their fields")
    add("show", cmd_show, "show one template: its fields and its JSON").add_argument("template")
    add("icons", cmd_icons, "list icon names")
    def label_arguments(command):
        command.add_argument("template")
        command.add_argument("fields", nargs="*", metavar="field=value", help=r"field values; \n makes a line break")
        command.add_argument("--data", metavar="FILE", help="JSON list of labels (or {\"labels\": [...]}), each with field values and optional copies")
        command.add_argument("--copies", type=int, default=1, metavar="N")
        command.add_argument("--size", metavar="LxW", help="print on another label size in mm; the layout stretches and text refits")
        command.add_argument("--out", metavar="DIR", help="write files here instead of output/<group>/<label>/")
        command.add_argument("--no-preview", action="store_true")

    density_help = "how dark to print, 1 to 15 (default 15, the darkest); lower it if fine detail fills in"
    device_help = "which printer, when there are several: an address from `nelko-agentlabel discover`"
    label_arguments(add("render", cmd_render, "fill in a template and save its artwork and preview (does not print)"))
    send = add("print", cmd_print, "render and send to the printer; several labels go out as one batch")
    label_arguments(send)
    send.add_argument("--device", metavar="ADDRESS", help=device_help)
    send.add_argument("--density", type=int, metavar="N", help=density_help)
    again = add("reprint", cmd_reprint, "send artwork that was rendered earlier, unchanged")
    again.add_argument("path", help="a label folder under output/, or a PNG")
    again.add_argument("--copies", type=int, default=1, metavar="N")
    again.add_argument("--printer", choices=("p21", "pm220"), help="needed only when the file name does not say")
    again.add_argument("--size", metavar="LxW", help="needed only when no fields.json sits next to the artwork")
    again.add_argument("--device", metavar="ADDRESS", help=device_help)
    again.add_argument("--density", type=int, metavar="N", help=density_help)
    status = add("status", cmd_status, "ask a printer whether it is ready (does not print)")
    status.add_argument("printer", choices=("p21", "pm220"))
    status.add_argument("--device", metavar="ADDRESS", help=device_help)
    add("discover", cmd_discover, "list printers in range").add_argument("printer", choices=("p21", "pm220"))
    add("selftest", cmd_selftest, "print the P21's built-in test label").add_argument("--device", metavar="ADDRESS", help=device_help)
    add("doctor", cmd_doctor, "check the installation, Bluetooth and both printers (does not print)").add_argument(
        "--offline", action="store_true", help="skip Bluetooth and the printers")
    history = add("jobs", cmd_jobs, "what recent print jobs sent, label by label")
    history.add_argument("--last", action="store_true", help="the most recent job in full")
    history.add_argument("-n", dest="count", type=int, default=10, metavar="N", help="how many jobs to list (default 10)")
    add("validate", cmd_validate, "check a template file and list every problem").add_argument("template")
    new = add("new", cmd_new, "copy a template into ./templates/ as a starting point for a new layout")
    new.add_argument("name")
    new.add_argument("--from", dest="source", required=True, metavar="TEMPLATE", help="the closest existing template")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    # Fields may come before or after options, so collect the leftovers as fields too.
    args, extra = parser.parse_known_args(argv)
    if not getattr(args, "function", None):
        parser.print_help()
        return 0
    try:
        unknown = [value for value in extra if value.startswith("-") or not hasattr(args, "fields")]
        if unknown:
            raise LabelError("bad_argument", f"Unexpected argument: {unknown[0]}", f"Run: nelko-agentlabel {args.command} --help")
        if extra:
            args.fields = args.fields + extra
        args.function(args)
        return 0
    except LabelError as error:
        if args.json:
            print(json.dumps({"ok": False, "error": error.to_dict()}, indent=2, ensure_ascii=False))
        else:
            print(f"error: {error.message}" + (f"\nhint: {error.hint}" if error.hint else ""), file=sys.stderr)
        return error.exit_code
    except Exception as error:  # a bug: still answer in the format that was asked for
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "internal_error", "message": f"{type(error).__name__}: {error}"}}, indent=2))
            return EXIT_UNEXPECTED
        raise


if __name__ == "__main__":
    sys.exit(main())
