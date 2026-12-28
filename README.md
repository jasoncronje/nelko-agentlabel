# nelko-agentlabel

Print labels on Nelko **P21** and **PM220** printers from macOS, Windows and Linux. Built for AI agents.

## Install with your agent

Paste this to your agent:

```text
Install nelko-agentlabel with `uv tool install git+https://github.com/jasoncronje/nelko-agentlabel` (or `pipx install git+https://github.com/jasoncronje/nelko-agentlabel`), run `nelko-agentlabel doctor`, then read `nelko-agentlabel guide` and use it whenever I ask for a label.
```

Or install it yourself (Python 3.10 or newer):

```bash
uv tool install git+https://github.com/jasoncronje/nelko-agentlabel
nelko-agentlabel doctor
```

A ready-made skill is in [skills/nelko-agentlabel](skills/nelko-agentlabel/SKILL.md).

## What it does

- Fills a JSON template with your values and saves a preview before printing.
- Bundles its fonts, so a label looks the same on every computer.
- Answers in JSON, with an error code and a next step for every failure.
- Warns about text that does not fit or is too small to read.
- Prints a batch over one connection and logs what each job sent. It never resends by itself.

```bash
nelko-agentlabel templates
nelko-agentlabel print text-p21 "text=M3×6 SOCKET"
nelko-agentlabel jobs --last     # what the last job sent
```

## Printers

- **PM220:** turn it on. No pairing needed.
- **P21:** turn it on. On Windows, pair it once in Bluetooth settings first.
- Close the Nelko phone app first. It holds the connection.
- Linux needs BlueZ running (`sudo systemctl enable --now bluetooth`).
- Something not working? Run `nelko-agentlabel doctor`.

## Your own templates

Put them in `./templates/`. See [docs/templates.md](docs/templates.md).

## Development

```bash
uv sync
uv run pytest
```

## Credits

- Fonts: [Archivo](https://github.com/Omnibus-Type/Archivo) by Omnibus-Type, SIL Open Font License 1.1.
- P21 protocol: documented by [merlinschumacher/nelko-p21-print](https://github.com/merlinschumacher/nelko-p21-print)
  and [agiledivider/LabelPrinter-esp](https://github.com/agiledivider/LabelPrinter-esp). This tool is its own
  implementation.

## License

MIT, see [LICENSE](LICENSE). Fonts are under the SIL Open Font License 1.1.

Not affiliated with or endorsed by Nelko.
