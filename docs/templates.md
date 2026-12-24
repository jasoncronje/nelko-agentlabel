# Label templates

A template is one JSON file. `nelko-agentlabel render` fills it with field values, draws the artwork and saves a
preview of the exact dots that print.

Templates are looked up by name in this order:

1. `./templates/` in the folder you run the tool in (or `--dir`)
2. the per-user folder: `~/Library/Application Support/nelko-agentlabel/templates` (macOS),
   `~/.config/nelko-agentlabel/templates` (Linux), `%APPDATA%\nelko-agentlabel\templates` (Windows)
3. the templates built into the package

A template in `./templates/` hides a built-in one with the same name.

## Writing one

```bash
nelko-agentlabel new my-label --from text-pm220   # copy the closest template into ./templates/
nelko-agentlabel validate my-label                # lists every mistake with its JSON path
nelko-agentlabel render my-label text=Hello       # then look at the preview PNG
```

## Format

```json
{
  "description": "Shown by `nelko-agentlabel templates`",
  "printer": "pm220",
  "size": "50x30",
  "sizes": ["40x30"],
  "canvas": [800, 480],
  "rotate": 90,
  "antialias": true,
  "case": "upper",
  "output": "{brand}-{material}",
  "outputDir": "filament-spool",
  "fields": { "material": { "required": true }, "brand": { "default": "Acme" } },
  "elements": []
}
```

| key | meaning |
|---|---|
| `printer` | `p21` or `pm220` |
| `size` | label size in mm the layout is designed for. P21 sizes are LENGTHxWIDTH, e.g. `40x14` |
| `sizes` | other sizes the layout has been checked on. `--size` works for any size, but warns for ones not listed |
| `canvas` | drawing size in pixels, `[width, height]`. Both printers are 203 DPI, 8 dots per mm. PM220 50x30 is 400x240 dots, so use `[400, 240]` or `[800, 480]`. P21 40x14 is `[284, 96]`: the P21 head is always 96 dots, and 36 dots of the length are kept for feeding |
| `rotate` | optional. Draw in landscape, print turned clockwise (`90`) or anticlockwise (`270`) |
| `antialias` | `false` gives crisper small text on the P21 |
| `case` | default text case: `upper` or `none` |
| `output`, `outputDir` | files go to `output/<outputDir>/<output>/`. Empty fields are skipped in `output` |
| `fields` | name to options: `required`, `default`, `choices`, `pattern` (a regex the whole value must match), `patternHelp`, `description` |
| `elements` | drawn in order |

Coordinates are pixels from the **top-left**. Rects are `[x, y, width, height]`.

### Elements

| type | keys |
|---|---|
| `rect` | `rect`, `radius`, `fill` (`black` or `white`), `stroke` (line width, centred on the edge), `strokeColor` |
| `ellipse` | `rect`, `fill`, `stroke`, `strokeColor` |
| `line` | `from` `[x, y]`, `to`, `width`, `color`, `dash` (e.g. `[8, 8]`) |
| `text` | `text`, `rect`, `font`, `size`, `minSize`, `align`, `valign`, `metrics`, `wrap`, `sizeMultiline`, `rectMultiline`, `lineGap`, `color`, `kern`, `case`, `separator` |
| `barcode` | `value` (UPC-A or EAN-13, check digit verified), `rect`, `module` (bar width in pixels) |
| `qr` | `value` (a pattern, or a list: the first with no empty field wins), `rect` (fits inside, centred), `grid` (canvas pixels per printer dot, 2 on an 800x480 canvas), `correction` (`L`, `M`, `Q`, `H`; default `M`) |
| `image` | `src` (an icon name, or a path), `rect` (fits inside, centred) |

- **Text fitting:** text starts at `size` and shrinks in half-pixel steps until it fits inside `rect`, down to
  `minSize` (default 6).
- **Line breaks:** `\n` in a value forces one. `wrap: N` tries every split into up to N lines and keeps
  whichever gives the largest text. `sizeMultiline` and `rectMultiline` set the size and box used when the
  text runs to more than one line.
- **Vertical position:** the ink is centred in `rect`. `valign: "baseline"` puts the baseline on the bottom
  edge of `rect` instead, which keeps rows of text aligned.
- **Measuring:** `metrics: "font"` sizes text by the font's ascent and descent instead of by its ink.
- **Spacing:** `kern` adds pixels between letters. `lineGap` is the space between lines, as a fraction of the
  text size.
- **Placeholders:** `{field}` is replaced with the field's value. A `text` list drops any part that uses an
  empty field and joins the rest with `separator`.
- **Conditions:** `if` (all set), `ifAny` (any set), `unless` (none set), `when: {"field": "value"}` (or a list
  of values) and `whenNot`.
- **Clipping:** `clip: {"rect": [...], "radius": 8}` or `clip: {"shape": "ellipse", "rect": [...]}`.
- **Whole dots:** lines and outlines are snapped to whole printer dots, so thin rules print cleanly.

### Fonts

| name | look |
|---|---|
| `regular`, `medium`, `bold` | Archivo at normal width. `bold` is the default |
| `condensed-black` | narrow and heavy, for headings and short words |

The fonts ship with the tool, so a label is the same on every computer. To use your own, give a path to a
`.ttf` or `.otf` file (add `#N` for face N of a `.ttc`), or name it in `templates/fonts.json`:

```json
{ "brand": "fonts/Brand-Bold.ttf" }
```

A name in `fonts.json` can also replace a built-in one, e.g. `"bold"`. Templates written for the original
macOS tool keep working: `Helvetica`, `Helvetica-Bold`, `HelveticaNeue-Bold`, `HelveticaNeue-Medium` and
`HelveticaNeue-CondensedBlack` map to the closest bundled style.

### Icons

`nelko-agentlabel icons` lists them. To add one, put a black-on-transparent PNG in `./templates/icons/`.

### Other label sizes

`nelko-agentlabel render TEMPLATE ... --size 40x30` stretches the layout to another size: boxes scale, text refits
inside them. Look at the preview, then add the size to the template's `sizes` once you are happy with it.
