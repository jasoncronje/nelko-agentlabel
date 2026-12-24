import json
from pathlib import Path

import pytest
from PIL import Image

from nelko_agentlabel import barcode, raster
from nelko_agentlabel.cli import main
from nelko_agentlabel.errors import LabelError
from nelko_agentlabel.fonts import make_line, resolve
from nelko_agentlabel.labels import build
from nelko_agentlabel.render import layouts
from nelko_agentlabel.template import Template, available, fill, find, prepare, problems, scaled, slug, visible

SAMPLES = json.loads((Path(__file__).parent / "samples.json").read_text(encoding="utf-8"))


def run(capsys, *argv):
    code = main(list(argv) + ["--json"])
    return code, json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------- barcode

def test_barcode_bits():
    assert len(barcode.bits("036000291452")) == 95          # UPC-A
    bars = barcode.bits("4006381333931")                    # EAN-13
    assert len(bars) == 95 and bars[:3] == [True, False, True] and bars[-3:] == [True, False, True]
    assert bars[45:50] == [False, True, False, True, False]  # centre guard


def test_barcode_rejects_bad_check_digit():
    with pytest.raises(LabelError) as error:
        barcode.bits("036000291453")
    assert error.value.code == "invalid_barcode" and "expected 2" in error.value.message


# ---------------------------------------------------------------- templates

def test_fill_and_visible():
    assert fill("{a}-{b}", {"a": "x", "b": "y"}) == "x-y"
    assert fill("{a}-{b}", {"a": "x"}) is None
    assert fill("plain", {}) == "plain"
    assert visible({"if": "a", "unless": "b"}, {"a": "1"})
    assert not visible({"if": ["a", "b"]}, {"a": "1"})
    assert visible({"ifAny": ["a", "b"]}, {"b": "1"})
    assert not visible({"when": {"a": ["x", "y"]}}, {"a": "z"})
    assert not visible({"whenNot": {"a": "z"}}, {"a": "z"})


def test_slug():
    assert slug("M3×6 SOCKET") == "m3-6-socket"


def test_layouts():
    assert layouts("a b c", 1) == [["a b c"]]
    assert layouts("a b c", 2) == [["a b c"], ["a", "b c"], ["a b", "c"]]
    assert layouts("a\n b", 3) == [["a", "b"]]
    assert len(layouts("a b c d", 3)) == 1 + 3 + 3


def test_builtin_templates_are_valid(tmp_path):
    found = available(tmp_path)
    assert {t.name for t in found} == set(SAMPLES)
    for template in found:
        assert problems(template.data) == [], template.name


def test_prepare_errors(tmp_path):
    template = find("supplement-pm220", tmp_path)
    base = SAMPLES["supplement-pm220"][0]
    for change, code in (({"nope": "1"}, "unknown_field"), ({"schedule": "noon"}, "invalid_choice"),
                         ({"barcode": "12"}, "invalid_value"), ({"product": ""}, "missing_field")):
        with pytest.raises(LabelError) as error:
            prepare(template, {**base, **change})
        assert error.value.code == code


def test_problems_point_at_the_mistake():
    data = {"printer": "p21", "size": "40x14", "canvas": [284, 96], "fields": {"text": {}},
            "elements": [{"type": "text", "text": "{txt}", "rectt": [0, 0, 10, 10]}]}
    found = {p["path"]: p["message"] for p in problems(data)}
    assert "did you mean 'rect'" in found["elements[0].rectt"]
    assert "is required" in found["elements[0].rect"]
    assert "'txt'" in found["elements[0].text"]


def test_workspace_template_hides_builtin(tmp_path):
    (tmp_path / "templates").mkdir()
    custom = json.loads(find("text-p21", tmp_path).path.read_text(encoding="utf-8"))
    custom["description"] = "mine"
    (tmp_path / "templates" / "text-p21.json").write_text(json.dumps(custom), encoding="utf-8")
    template = find("text-p21", tmp_path)
    assert template.source == "workspace" and template.data["description"] == "mine"


# ---------------------------------------------------------------- text

def test_line_metrics_scale_with_size(tmp_path):
    face = resolve("condensed-black", tmp_path)
    small, large = make_line(face, "AVATAR 12", 20), make_line(face, "AVATAR 12", 40)
    assert large.width == pytest.approx(small.width * 2)
    assert make_line(face, "AV", 100).pens[1] < face.glyph("A")[0] * 100       # kerned
    assert make_line(face, "AVATAR", 20, tracking=2).width == pytest.approx(small_width("AVATAR", face) + 10)


def small_width(text, face):
    return make_line(face, text, 20).width


def test_legacy_font_names_still_work(tmp_path):
    assert resolve("HelveticaNeue-CondensedBlack", tmp_path) is resolve("condensed-black", tmp_path)
    with pytest.raises(LabelError) as error:
        resolve("Comic Sans", tmp_path)
    assert error.value.code == "unknown_font"


# ---------------------------------------------------------------- rendering

@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_every_template_renders_cleanly(name, tmp_path):
    template = find(name, tmp_path)
    job = build(template, SAMPLES[name], tmp_path)
    width, height = raster.raster_size(job.printer, *map(float, job.size.split("x")))
    for label in job.labels:
        assert (label.width, label.height) == (width, height)
        assert Image.open(label.preview).size == (width, height)
        assert Image.open(label.preview).mode == "1"
        codes = {w["code"] for w in label.warnings}
        assert not codes & {"text_overflow", "blank_label", "ink_cropped", "ink_at_edge", "missing_glyph"}, label.warnings
        assert json.loads((label.directory / "fields.json").read_text(encoding="utf-8"))["template"] == name


def test_rendering_is_repeatable(tmp_path):
    template = find("filament-spool-pm220", tmp_path)
    first = build(template, SAMPLES["filament-spool-pm220"], tmp_path, out=str(tmp_path / "a")).labels[0]
    second = build(template, SAMPLES["filament-spool-pm220"], tmp_path, out=str(tmp_path / "b")).labels[0]
    assert first.preview.read_bytes() == second.preview.read_bytes()


def test_text_shrinks_to_fit_and_reports_overflow(tmp_path):
    template = find("text-p21", tmp_path)
    short = build(template, [{"text": "OK"}], tmp_path).labels[0]
    long = build(template, [{"text": "A MUCH LONGER LINE OF TEXT"}], tmp_path).labels[0]
    assert short.text[0]["size"] > long.text[0]["size"] >= 6
    hopeless = build(template, [{"text": "X" * 120}], tmp_path).labels[0]
    assert {w["code"] for w in hopeless.warnings} >= {"text_overflow"}


def test_other_label_size(tmp_path):
    template = find("text-p21", tmp_path)
    job = build(template, [{"text": "M3×6"}], tmp_path, size="30x12")
    label = job.labels[0]
    assert (label.width, label.height) == (raster.dots(30) - 36, 96)
    assert label.name.endswith("-30x12")
    assert [w["code"] for w in label.warnings] == ["untested_size"]


def test_scaled_layout():
    data = {"canvas": [100, 50], "elements": [{"type": "text", "text": "x", "rect": [10, 10, 80, 30], "size": 20},
                                              {"type": "rect", "rect": [0, 0, 100, 50], "stroke": 2}]}
    out = scaled(data, 2, 1)
    assert out["canvas"] == [200, 50]
    assert out["elements"][0]["rect"] == [20, 10, 160, 30] and out["elements"][0]["size"] == 20
    assert out["elements"][1]["stroke"] == 2


def test_copies_and_data_file(tmp_path):
    data = tmp_path / "labels.json"
    data.write_text(json.dumps({"labels": [{"text": "ONE", "copies": 2, "extra": "ignored"}, {"text": "TWO"}]}), encoding="utf-8")
    from nelko_agentlabel.labels import read_records
    records = read_records(str(data), {}, 1)
    job = build(find("text-p21", tmp_path), records, tmp_path, loose_keys=True)
    assert [label.name for label in job.labels] == ["one", "two"]
    assert [entry[0] for entry in job.batch] == ["one-1", "one-2", "two-3"]


# ---------------------------------------------------------------- raster and payloads

def test_raster_sizes():
    assert raster.raster_size("p21", 40, 14) == (284, 96)
    assert raster.raster_size("pm220", 50, 30) == (400, 240)
    assert raster.raster_size("pm220", 50, 80) == (400, 639)
    assert raster.pm220_window(400) == (12, 384)
    with pytest.raises(LabelError):
        raster.raster_size("p21", 100, 14)


def test_pm220_payload():
    mono = Image.new("1", (400, 240), 255)
    mono.putpixel((12, 0), 0)        # first dot the head can reach
    mono.putpixel((0, 0), 0)         # outside the head: not sent
    data = raster.pm220_payload(mono, 50, 30)
    header = b"SIZE 50.0 mm,30.0 mm\r\nDENSITY 15\r\nDIRECTION 0,0\r\nREFERENCE 0,0\r\nCLS\r\nBITMAP 0,0,48,240,0,"
    assert data.startswith(header) and data.endswith(b"\r\nPRINT 1,1\r\n")
    bitmap = data[len(header):-len(b"\r\nPRINT 1,1\r\n")]
    assert len(bitmap) == 48 * 240
    assert bitmap[0] == 0x7F and set(bitmap[1:]) == {0xFF}


def test_p21_payload_is_turned_clockwise():
    mono = Image.new("1", (284, 96), 255)
    mono.putpixel((0, 95), 0)        # bottom-left of the label is the first dot of the first row sent
    mono.putpixel((5, 0), 0)         # top edge, 5 dots in: last dot of row 5
    data = raster.p21_payload(mono, 40, 14)
    header = b"\r\nSIZE 14.0 mm,40.0 mm\r\nGAP 5 mm,0 mm\r\nDIRECTION 0,0\r\nDENSITY 15\r\nCLS\r\nBITMAP 0,0,12,284,1,"
    assert data.startswith(header) and data.endswith(b"\r\nPRINT 1\r\n")
    bitmap = data[len(header):-len(b"\r\nPRINT 1\r\n")]
    assert len(bitmap) == 12 * 284
    assert bitmap[0] == 0x7F and bitmap[5 * 12 + 11] == 0xFE
    assert sum(1 for byte in bitmap if byte != 0xFF) == 2


# ---------------------------------------------------------------- command line

def test_cli_render_json(tmp_path, capsys):
    code, out = run(capsys, "render", "text-p21", "text=M3×6 SOCKET", "--copies", "2", "--dir", str(tmp_path))
    assert code == 0 and out["ok"] and out["printer"] == "p21"
    label = out["labels"][0]
    assert label["copies"] == 2 and Path(label["preview"]).is_file() and label["warnings"] == []
    assert label["text"][0]["cap_height_mm"] > 1


def test_cli_fields_after_options(tmp_path, capsys):
    code, out = run(capsys, "render", "icon-p21", "--dir", str(tmp_path), "icon=hammer", "text=Hammers")
    assert code == 0 and out["labels"][0]["fields"] == {"icon": "hammer", "text": "Hammers"}


def test_cli_errors_have_codes(tmp_path, capsys):
    for argv, code_name, exit_code in (
            (["render", "nope", "text=x"], "template_not_found", 2),
            (["render", "text-p21"], "missing_field", 2),
            (["render", "text-p21", "text=x", "--bogus"], "bad_argument", 2),
            (["render", "icon-p21", "icon=unicorn", "text=x"], "icon_not_found", 2),
            (["render", "text-p21", "text=x", "--size", "200x14"], "invalid_size", 2)):
        code, out = run(capsys, *argv, "--dir", str(tmp_path))
        assert (code, out["ok"], out["error"]["code"]) == (exit_code, False, code_name), argv


def test_cli_new_and_validate(tmp_path, capsys):
    code, out = run(capsys, "new", "My Label", "--from", "text-p21", "--dir", str(tmp_path))
    path = Path(out["path"])
    assert code == 0 and path == tmp_path / "templates" / "my-label.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["elements"][0]["strok"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    code, out = run(capsys, "validate", "my-label", "--dir", str(tmp_path))
    assert code == 3 and out["error"]["problems"][0]["path"] == "elements[0].strok"


def test_cli_lists(tmp_path, capsys):
    code, out = run(capsys, "templates", "--dir", str(tmp_path))
    assert code == 0 and {t["name"] for t in out["templates"]} == set(SAMPLES)
    code, out = run(capsys, "icons", "--dir", str(tmp_path))
    assert "hammer" in {icon["name"] for icon in out["icons"]}
    code, out = run(capsys, "guide")
    assert "nelko-agentlabel render" in out["guide"]


def test_thin_rules_survive_on_a_stretched_layout(tmp_path):
    # A 2 px rule on a 2x canvas used to straddle two printer dots and average out to nothing.
    label = build(find("filament-spool-pm220", tmp_path), [{"material": "PLA", "color": "Gray", "batch": "B1"}],
                  tmp_path, size="40x30").labels[0]
    preview = Image.open(label.preview).convert("L")
    rows = [y for y in range(150, 200) if sum(preview.getpixel((x, y)) == 0 for x in range(40, 280)) > 200]
    assert rows, "the separator line is missing"


def test_global_options_work_before_the_command(tmp_path, capsys):
    from nelko_agentlabel import cli

    code = cli.main(["--json", "--dir", str(tmp_path), "render", "text-p21", "text=HELLO"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["ok"] is True
    assert (tmp_path / "output" / "text-p21" / "hello" / "p21-art.png").exists()
