# nelko-agentlabel

Label printing for the Nelko **P21** and **PM220** thermal printers, built to be driven by an AI agent.
One tool for macOS, Windows and Linux.

> Work in progress. Printing is tested on real printers on macOS only. The Windows and Linux Bluetooth code
> is written and passes its tests against simulated printers, but has not yet printed a real label.

## What it does

- Fills a JSON **template** with your values and renders the exact dots the printer gets.
- Ships its own fonts, so a label looks the same on every computer.
- Answers in JSON (`--json`), with stable error codes and a next step for each error.
- Checks every label for text that does not fit, text too small to read, and ink the print head cannot reach.
- Prints a batch through one Bluetooth connection and keeps a journal of what each job sent, because the
  printers never confirm output. Nothing is ever resent automatically.

```bash
nelko-agentlabel templates
nelko-agentlabel render text-p21 "text=M3×6 SOCKET"
nelko-agentlabel render filament-spool-pm220 material=PLA color="Light Gray" brand=Acme --json
nelko-agentlabel print text-p21 "text=M3×6 SOCKET"
nelko-agentlabel doctor          # checks the install, Bluetooth and both printers
nelko-agentlabel jobs --last     # what the last job sent
```

## Install

Needs Python 3.10 or newer.

```bash
uv tool install nelko-agentlabel     # or: pipx install nelko-agentlabel
nelko-agentlabel doctor
```

## Printers

- **PM220:** turn it on. It is found by itself; no pairing needed.
- **P21:** pair it once in the computer's Bluetooth settings. If the tool cannot find it by itself, pass its
  address: `--device AA:BB:CC:11:22:33` (`nelko-agentlabel discover p21` lists addresses).
- Close the Nelko phone app first. It holds the connection.
- macOS asks once to let your terminal use Bluetooth.
- Linux needs BlueZ running (`sudo systemctl enable --now bluetooth`).
- Labels print at the darkest setting. `--density N` (1 to 15) makes them lighter.

## For agents

Run `nelko-agentlabel guide`. A ready-made skill is in [skills/nelko-agentlabel](skills/nelko-agentlabel/SKILL.md).

## Your own templates

Put them in `./templates/`. See [docs/templates.md](docs/templates.md).

## Development

```bash
uv sync
uv run pytest
uv run python tools/contact_sheet.py sheet.png   # every built-in template on one image
```

## Credits

- Fonts: [Archivo](https://github.com/Omnibus-Type/Archivo) by Omnibus-Type, SIL Open Font License 1.1.
  The bundled files are fixed instances of the variable font, built by `tools/build_fonts.py`.
- The P21 protocol was worked out by others. This tool is its own implementation of what they documented:
  [merlinschumacher/nelko-p21-print](https://github.com/merlinschumacher/nelko-p21-print) (the original reverse
  engineering) and [agiledivider/LabelPrinter-esp](https://github.com/agiledivider/LabelPrinter-esp) (protocol notes).
- Icons were drawn for this project and are under the same license as the code.

## License

MIT, see [LICENSE](LICENSE). The bundled fonts are under the SIL Open Font License 1.1
(`src/nelko_agentlabel/data/fonts/OFL.txt`).

This is an independent project. It is not affiliated with or endorsed by Nelko. "Nelko", "P21" and "PM220"
are used only to say which printers it works with.
