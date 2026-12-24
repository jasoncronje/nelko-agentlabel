---
name: nelko-label
description: Make and print labels on a Nelko P21 or PM220 label printer with the nelko-label command line tool. Use when the user asks for a label, sticker, bin label, asset tag, filament spool label or similar.
---

# nelko-label

1. Run `nelko-label guide` and follow it. It is short and always matches the installed version.
   If the command is missing, run it as `uvx nelko-label guide`.
2. Add `--json` to every command and read `ok`, `error.hint` and each label's `warnings`.
3. Pick a template with `nelko-label templates --json`. Never draw a label any other way. If none fits,
   make one with `nelko-label new NAME --from CLOSEST`, as the guide describes.
4. Look at the preview PNG before using a layout for the first time.
5. To print, use `nelko-label print` (or `reprint` for a label made before). Send several labels as one
   batch. Never resend after an error without asking what came out, and report labels as "transmitted"
   until the user has seen them.
6. If printing fails, run `nelko-label doctor --json` and follow the hints.
