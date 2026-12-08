#!/usr/bin/env bash
set -euo pipefail

ARCHIFY="${ARCHIFY:-$HOME/.agents/skills/archify}"
SOURCE="assets/readme/source/how-it-works.json"
LIGHT_SVG="assets/readme/how-it-works-light.svg"
DARK_SVG="assets/readme/how-it-works-dark.svg"

if [[ -z "${ARCHIFY_CHROME:-}" ]]; then
  for bin in google-chrome chromium chromium-browser; do
    if command -v "${bin}" >/dev/null 2>&1; then
      export ARCHIFY_CHROME
      ARCHIFY_CHROME="$(command -v "${bin}")"
      break
    fi
  done
fi

if [[ -z "${ARCHIFY_CHROME:-}" ]]; then
  for candidate in \
    "$HOME"/.cache/ms-playwright/chromium-*/chrome-linux64/chrome \
    "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell; do
    if [[ -x "${candidate}" ]]; then
      export ARCHIFY_CHROME="${candidate}"
    fi
  done
fi

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir:?}"' EXIT

node "${ARCHIFY}/bin/archify.mjs" finalize workflow "${SOURCE}" "${tmp_dir}/how-it-works.html" --repo-root . --quality showcase --json

rm -f assets/readme/how-it-works-light.svg assets/readme/how-it-works-dark.svg
node "${ARCHIFY}/bin/export-svg.mjs" "${tmp_dir}/how-it-works.html" "${LIGHT_SVG}" light
node "${ARCHIFY}/bin/export-svg.mjs" "${tmp_dir}/how-it-works.html" "${DARK_SVG}" dark

python3 - "${LIGHT_SVG}" "${DARK_SVG}" <<'PY'
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TITLE_TEXT = "cpuperf-tui 5-Layer Policy Workflow"
DESC_TEXT = (
    "Code-backed workflow showing how cpuperf-tui observes, diagnoses, "
    "plans, confirms, applies, and verifies Linux CPU frequency policy across five layers."
)

ET.register_namespace("", "http://www.w3.org/2000/svg")
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

for svg_arg in sys.argv[1:]:
    path = Path(svg_arg)
    tree = ET.parse(path)
    root = tree.getroot()
    ns = "http://www.w3.org/2000/svg"
    has_title = any(el.tag.rsplit("}", 1)[-1] == "title" for el in root)
    has_desc = any(el.tag.rsplit("}", 1)[-1] == "desc" for el in root)
    idx = 0
    if not has_title:
        title_el = ET.Element(f"{{{ns}}}title")
        title_el.text = TITLE_TEXT
        root.insert(idx, title_el)
        idx += 1
    else:
        idx += 1
    if not has_desc:
        desc_el = ET.Element(f"{{{ns}}}desc")
        desc_el.text = DESC_TEXT
        root.insert(idx, desc_el)
    tree.write(path, encoding="utf-8", xml_declaration=False)
PY
