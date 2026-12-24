# nelko-agentlabel: guide for agents

Renders and prints labels on two Nelko thermal printers:

- **P21**: narrow tape, 12 to 15 mm wide. Sizes are LENGTHxWIDTH, e.g. `40x14`.
- **PM220**: labels up to 50 mm wide, e.g. `50x30`, `50x50`, `50x80`.

Everything works on macOS, Windows and Linux. The PM220 prints over Bluetooth LE, the P21 over Bluetooth Classic.

## Rules

1. **Add `--json` to every command.** You get one JSON object on stdout. `ok` is true or false.
2. **Every label comes from a template.** Pick one with `nelko-agentlabel templates --json`. Never draw a label another way.
3. **Keep the user's exact wording and casing** unless the template says it uppercases.
4. **Read `warnings` on every label you render.** Fix the label before going further if you see
   `text_overflow`, `ink_cropped`, `missing_glyph` or `blank_label`.
5. **Look at the preview PNG** (`labels[].preview`) before using a layout for the first time. It is the exact
   dots the printer gets, one pixel per dot.
6. **Never invent values** such as temperatures, doses or barcodes. Leave optional fields out.
7. **Asked to print? Print.** Do not ask for confirmation first, unless a warning from rule 4 applies.
8. **Several labels are one batch:** one `print` command with `--data` or `--copies`, never one command per label.
9. **Never resend automatically.** If a job fails, read `error.transmitted`, `error.uncertain` and `error.not_sent`,
   and ask the user what came out before sending anything again.
10. **Say "transmitted", not "printed".** The printers never confirm that a label came out. Call a label printed
    only after the user has seen it.

## Commands

```bash
nelko-agentlabel templates --json                 # every template, its printer, size and fields
nelko-agentlabel show TEMPLATE --json             # one template: fields with help, plus its JSON
nelko-agentlabel icons --json                     # icon names for `icon=` fields
nelko-agentlabel render TEMPLATE field=value ... --json   # artwork and preview only
nelko-agentlabel print TEMPLATE field=value ... --json    # render, then send to the printer
nelko-agentlabel reprint output/GROUP/LABEL --json        # send saved artwork again, unchanged
nelko-agentlabel status p21 --json                        # is the printer ready? (does not print)
nelko-agentlabel doctor --json                            # check the install, Bluetooth and both printers
nelko-agentlabel jobs --last --json                       # what the last print job sent, label by label
nelko-agentlabel validate TEMPLATE --json         # check a template you wrote
nelko-agentlabel new NAME --from TEMPLATE --json  # copy a template into ./templates/ to edit
```

### Rendering

```bash
nelko-agentlabel render text-p21 "text=M3×6 SOCKET" --json
nelko-agentlabel render filament-spool-pm220 material=PLA color="Light Gray" brand=Acme --copies 2 --json
nelko-agentlabel render supplement-pm220 --data labels.json --json
```

- **Line breaks:** `\n` inside a value.
- **Copies:** `--copies N`, or a `copies` number on an item in `--data`.
- **Several labels:** `--data FILE`, a JSON list of objects (or `{"labels": [...]}`), each holding field values.
  Fields given on the command line apply to every item.
- **Another label size:** `--size 30x12` stretches the layout and refits the text. You get an `untested_size`
  warning unless the template lists that size, so look at the preview.

Each label in the result has:

| key | meaning |
|---|---|
| `art`, `preview` | PNG paths. `preview` is what prints. |
| `copies`, `ids` | one id per copy, in print order |
| `text[]` | each piece of text: final `size`, `requested_size`, `cap_height_mm` (printed height of a capital letter), `overflow` |
| `warnings[]` | `{code, message}` |

Files go to `output/<group>/<label>/` in the current folder: `<printer>-art.png`, `<printer>-preview.png` and
`fields.json` (the values used, for making the same label again).

### Warnings

| code | meaning | what to do |
|---|---|---|
| `text_overflow` | text does not fit its box at the smallest size | shorten it, add `\n`, or use a bigger template |
| `text_small` | capitals print under 0.75 mm tall | shorten the text or use a bigger label |
| `ink_cropped` | ink lies outside what the print head can reach | fix the template |
| `ink_at_edge` | ink touches the edge of the printable area | move it inward in the template |
| `missing_glyph` | the font cannot draw a character | replace the character |
| `blank_label` | nothing would print | check the fields |
| `untested_size` | layout was stretched to a size it was not designed for | look at the preview |

### Errors

`{"ok": false, "error": {"code": ..., "message": ..., "hint": ...}}`. The hint says what to do next.

| exit | meaning | codes |
|---|---|---|
| 2 | bad arguments or values | `template_not_found`, `unknown_field`, `missing_field`, `invalid_choice`, `invalid_value`, `invalid_size`, `invalid_barcode`, `icon_not_found`, `bad_argument` |
| 3 | the template is wrong | `template_invalid` (with `problems[]`), `template_invalid_json`, `unknown_font` |
| 4 | printer or Bluetooth problem | `printer_not_found`, `printer_not_paired`, `printer_unreachable`, `printer_disconnected`, `printer_not_ready`, `printer_rejected`, `printer_no_response`, `printer_reply_invalid`, `roll_mismatch`, `transfer_interrupted`, `several_printers`, `bad_device`, `bluetooth_unavailable`, `bluetooth_denied`, `bluetooth_error`, `unsupported_platform` |
| 5 | busy | `job_active` (another job is running), `printer_busy` (still feeding) |

## Printing

```bash
nelko-agentlabel print text-p21 "text=M3×6 SOCKET" --json
nelko-agentlabel print supplement-pm220 --data labels.json --json     # one batch, one Bluetooth connection
nelko-agentlabel reprint output/text-p21/m3-6-socket --copies 2 --json
```

`print` takes everything `render` takes. It renders, saves the files, then sends.

- **Before a layout's first print**, run `render` and look at the preview. For a reprint or a layout the user
  already approved, go straight to `print`.
- **Reprints:** use `reprint` with the label's folder under `output/`. It sends the saved artwork as it is,
  so wording, layout, printer and size stay the same.
- **Which printer** comes from the template. `--device ADDRESS` picks one when several are in range
  (`nelko-agentlabel discover p21` or `discover pm220` lists addresses).
- **P21 roll size:** the printer reads the size off the roll. If it differs from the label you get
  `roll_mismatch`, and the hint names the `--size` to use.
- **Darkness:** labels print at the darkest setting. `--density N` (1 to 15) lowers it for `print` and
  `reprint`. Only change it when the user says the print is too dark or fine detail is filling in.
- **Progress:** each label that goes out prints `transmitted-id: ID` (on stderr with `--json`).

A successful print returns `job`:

| key | meaning |
|---|---|
| `id` | job id, also shown by `nelko-agentlabel jobs` |
| `state` | `transmitted`, or `failed` |
| `labels[]` | `{id, state}` in print order |
| `warnings[]` | e.g. `roll_unreadable`: the P21 roll has no size tag, so the size was not checked |

Label states:

| state | meaning | resend? |
|---|---|---|
| `transmitted` | every byte reached the printer | no |
| `uncertain` | the connection broke mid-label | only after the user says it did not come out |
| `rejected` | the printer refused it | not unchanged |
| `not_sent` | never left the computer | yes |

When a print fails, `error` also carries `job`, `transmitted`, `uncertain` and `not_sent` (lists of label ids).
To resend the rest, make a `--data` file with only the labels that did not come out.

### Printer problems

Run `nelko-agentlabel doctor --json` first. It checks the install, Bluetooth and both printers without printing,
and each failed check has a `hint`.

| code | usual cause |
|---|---|
| `printer_unreachable`, `printer_not_found` | printer is off, out of range, or held by the Nelko phone app |
| `printer_not_paired` | the P21 must be paired once in the computer's Bluetooth settings |
| `device_needed` | the P21 cannot be looked up on this system; pass `--device ADDRESS` |
| `bluetooth_unavailable` | Bluetooth is off; on Linux the BlueZ service may not be running |
| `printer_not_ready` | cover open, no labels, or low battery |
| `job_active` | another print is running; wait, then check `nelko-agentlabel jobs --last` |
| `bluetooth_denied` | macOS: allow the terminal app under Privacy & Security > Bluetooth |

`nelko-agentlabel selftest` prints the P21's built-in test label. Only run it when the user asks.

## No suitable template

1. `nelko-agentlabel new my-label --from CLOSEST --json` copies the closest template to `./templates/my-label.json`.
2. Edit the copy. `nelko-agentlabel show TEMPLATE --json` prints any template to learn from. The format is short:
   a canvas in pixels, `fields`, and a list of `elements` (`rect`, `ellipse`, `line`, `text`, `barcode`, `qr`,
   `image`) drawn in order, with rects as `[x, y, width, height]` from the top-left.
3. `nelko-agentlabel validate my-label --json` lists every mistake with its JSON path.
4. Render it, read the warnings and look at the preview.

Templates in `./templates/` are found by name and hide built-in ones with the same name. Icons are
black-on-transparent PNGs in `./templates/icons/`. Fonts are `regular`, `medium`, `bold` and
`condensed-black`; a path to a `.ttf` file also works.
