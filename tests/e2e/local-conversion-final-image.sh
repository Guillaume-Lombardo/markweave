#!/usr/bin/env bash
# Final rootless image E2E for `markweave convert --local`.
# Covers the documented container invocation, approved-pin enforcement, Mermaid,
# editable PPTX (D22), missing engines, invalid input, global timeout, and SIGTERM cancellation.
set -euo pipefail

readonly image="${1:-localhost/md-converter:t20-ci}"
readonly runtime_uid="${T106_RUNTIME_UID:-54000}"
repository="$(pwd)"
readonly repository
readonly seccomp_profile="$repository/toolchain/document-engines/chrome-seccomp.json"
readonly env_file="$repository/examples/local-conversion.env"
readonly cancel_name="markweave-t106-local-cancel-$$"
readonly watch_name="markweave-t120-local-watch-$$"
readonly shared_watch_name="markweave-t187-shared-watch-$$"
readonly locked_name="markweave-t106-local-locked-$$"
readonly first_name="markweave-t106-local-first-$$"
readonly second_name="markweave-t106-local-second-$$"
readonly sync_hook="$repository/tests/e2e/fixtures/local-publication-sync"
lock_holder=""

work="$(mktemp -d "${TMPDIR:-/tmp}/markweave-t106-local.XXXXXX")"
readonly work
cleanup() {
  podman rm --force --ignore "$cancel_name" "$locked_name" "$first_name" \
    "$second_name" "$watch_name" "$shared_watch_name" >/dev/null 2>&1 || true
  if [[ -n "$lock_holder" ]]; then
    kill "$lock_holder" >/dev/null 2>&1 || true
    wait "$lock_holder" 2>/dev/null || true
  fi
  podman unshare rm -rf -- "$work"
}
trap cleanup EXIT

fail() {
  echo "Local conversion final-image E2E failed: $*" >&2
  exit 1
}

mkdir -- "$work/input"
{
  printf '# Local final image\n\nReal **conversion** without a server.\n'
  for paragraph in $(seq 1 160); do
    printf '\nParagraph %s. This sample checks that a document with more than five pages can be converted with the bundled settings.\n' "$paragraph"
  done
} >"$work/input/document.md"
cat >"$work/input/diagram.md" <<'MARKDOWN'
# Diagram

```mermaid
```

```mermaid
%%{init: { "theme": "dark", "securityLevel": "loose" }}%%
---
title: A graph
config:
  fontFamily: Untrusted font
---
flowchart LR
  A --> B
```
MARKDOWN
printf '```mermaid\n```\n' >"$work/input/empty-diagram.md"
printf '<script>sample</script>\n' >"$work/input/invalid.md"
printf '<script\n' >"$work/input/unfinished-active.md"
printf '# Diagram\n\n```mermaid\nflowchart LR\nPrivate input -->\n```\n' >"$work/input/invalid-diagram.md"
base64 --decode "$repository/examples/quickstart-template.docx.base64" \
  >"$work/input/template.docx"
uv run python - "$work/input/template.docx" <<'PY'
import io
import sys
import zipfile
from pathlib import Path

path = Path(sys.argv[1])
output = io.BytesIO()
office = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships"
opc = b"http://schemas.openxmlformats.org/package/2006/relationships"
rels = "word/_rels/settings.xml.rels"
link = (
    b'<Relationship Id="linkedTemplate" Type="' + office + b'/attachedTemplate" '
    b'TargetMode="External" Target="https://example.invalid/template.dotx"/>'
)
with zipfile.ZipFile(path) as source, zipfile.ZipFile(output, "w") as target:
    for info in source.infolist():
        payload = source.read(info)
        if info.filename == "word/settings.xml":
            payload = payload.replace(
                b"</w:settings>",
                b'<w:attachedTemplate xmlns:r="' + office + b'" r:id="linkedTemplate"/></w:settings>',
            )
        elif info.filename == rels:
            payload = payload.replace(b"</Relationships>", link + b"</Relationships>")
        target.writestr(info, payload)
    if rels not in source.namelist():
        target.writestr(rels, b'<Relationships xmlns="' + opc + b'">' + link + b'</Relationships>')
path.write_bytes(output.getvalue())
PY
cat >"$work/input/slow-pandoc" <<'ENGINE'
#!/bin/sh
if [ "$1" = --version ]; then echo "pandoc 3.10.2"; exit 0; fi
exec sleep 300
ENGINE
cat >"$work/input/older-pandoc" <<'ENGINE'
#!/bin/sh
if [ "$1" = --version ]; then echo "pandoc 3.9.0"; exit 0; fi
exec pandoc "$@"
ENGINE
chmod 0755 "$work/input" "$work/input/slow-pandoc" "$work/input/older-pandoc"
chmod 0644 "$work/input/"*.md "$work/input/template.docx"

# One private output directory per scenario, writable by the arbitrary runtime UID.
new_output() {
  local directory="$work/output-$1"
  mkdir -- "$directory"
  chmod 0770 -- "$directory"
  podman unshare chown "$runtime_uid:0" "$directory"
  printf '%s\n' "$directory"
}

# Make an output directory readable by the host user for inspection.
reclaim() {
  podman unshare chown -R 0:0 "$1"
}

local_run() {
  local output="$1"
  shift
  podman run --rm \
    --user "$runtime_uid:0" \
    --read-only \
    --cap-drop=all \
    --security-opt=no-new-privileges \
    --security-opt="seccomp=$seccomp_profile" \
    --network=none \
    --memory=1g \
    --cpus=2 \
    --pids-limit=256 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
    --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 \
    --shm-size=256m \
    --env-file "$env_file" \
    --volume "$work/input:/work/input:ro,Z" \
    --volume "$output:/work/output:Z" \
    "$@"
}

expect_failure() {
  local name="$1" code="$2" output
  shift 2
  output="$(new_output "$name")"
  if local_run "$output" "$@" >"$work/$name.out" 2>"$work/$name.err"; then
    fail "$name unexpectedly succeeded"
  fi
  test ! -s "$work/$name.out" || fail "$name wrote to stdout"
  cat -- "$work/$name.err"
  uv run python - "$work/$name.err" "$code" <<'PY'
import json
import sys
from pathlib import Path

error = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["error"]
assert error["code"] == sys.argv[2], error
PY
  reclaim "$output"
  test -z "$(ls -A -- "$output")" || fail "$name left outputs"
}

# Primary path: documented invocation, template, DOCX and PDF, pinned engines.
success_output="$(new_output success)"
local_run "$success_output" "$image" --json convert /work/input/document.md \
  --local --to docx,pdf --template /work/input/template.docx --require-pinned \
  -o /work/output >"$work/success.json"
reclaim "$success_output"
uv run python - "$work/success.json" "$success_output" <<'PY'
import io
import json
import sys
import zipfile
from pathlib import Path

from pypdf import PdfReader

result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
output = Path(sys.argv[2])
assert result["status"] == "succeeded", result
assert result["engines_pinned"] is True, result
assert result["warnings"] == [
    "[template_attached_template] Removed attached template relationships before conversion."
], result
assert sorted(path.name for path in output.iterdir()) == [
    "document.docx",
    "document.pdf",
    "document.traceability.json",
]
with zipfile.ZipFile(io.BytesIO((output / "document.docx").read_bytes())) as docx:
    assert b"without a server" in docx.read("word/document.xml")
    assert b"attachedTemplate" not in docx.read("word/settings.xml")
assert 5 < len(PdfReader(output / "document.pdf").pages) <= 50
manifest = json.loads((output / "document.traceability.json").read_bytes())
assert manifest["mode"] == "local"
assert manifest["template"]["mode"] == "local-file"
assert [engine["name"] for engine in manifest["engines"]] == ["pandoc", "libreoffice"]
assert all(engine["status"] == "pinned" for engine in manifest["engines"])
assert manifest["pdf"]["libreoffice_version"] == manifest["engines"][1]["actual_version"]
assert manifest["pdf"]["template_mode"] == "local-file"
assert "/work" not in json.dumps(manifest)
PY

# Mermaid path: the diagram engines are required and their versions recorded.
mermaid_output="$(new_output mermaid)"
local_run "$mermaid_output" "$image" --json convert /work/input/diagram.md \
  --local -o /work/output >"$work/mermaid.json"
reclaim "$mermaid_output"
mmdc_version="$(local_run "$mermaid_output" --entrypoint mmdc "$image" --version)"
uv run python - "$mermaid_output" "$mmdc_version" "$work/mermaid.json" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

output = Path(sys.argv[1])
with zipfile.ZipFile(output / "diagram.docx") as docx:
    assert any(name.startswith("word/media/") for name in docx.namelist())
manifest = json.loads((output / "diagram.traceability.json").read_bytes())
engines = {engine["name"]: engine for engine in manifest["engines"]}
assert set(engines) == {"pandoc", "mermaid-cli", "chromium"}, engines
assert engines["mermaid-cli"]["actual_version"] == sys.argv[2].strip(), engines
assert engines["chromium"]["actual_version"], engines
warnings = json.loads(Path(sys.argv[3]).read_bytes())["warnings"]
assert any(item.startswith("[mermaid_empty at 3:1]") for item in warnings), warnings
assert any(item.startswith("[mermaid_directive at 6:1]") for item in warnings), warnings
assert any(item.startswith("[mermaid_metadata at 6:1]") for item in warnings), warnings
PY

empty_output="$(new_output empty-diagram)"
local_run "$empty_output" "$image" --json convert /work/input/empty-diagram.md \
  --local -o /work/output >"$work/empty-diagram.json"
reclaim "$empty_output"
test -s "$empty_output/empty-diagram.docx"
grep -q 'mermaid_empty at 1:1' "$work/empty-diagram.json"

# Self-contained HTML embeds the diagram and LibreOffice outputs keep the template.
mkdir -- "$work/input/html-odt"
{
  printf '%s\n' '---' "lang: 'en\" data-test=\"x'" 'dir: ltr' 'idprefix: author-' '---' ''
  cat "$work/input/diagram.md"
  printf '\n[Bonjour]{lang=fr} with an equation $x^2$.\n'
  printf '\n<script\n\n<?xml\n\n<![CDATA[\n\n<!DOCTYPE\n'
} >"$work/input/html-odt/diagram.md"
chmod 0755 "$work/input/html-odt"
chmod 0644 "$work/input/html-odt/diagram.md"
html_odt_output="$(new_output html-odt)"
local_run "$html_odt_output" "$image" --json convert /work/input/html-odt/diagram.md \
  --local --to html,odt,pdf --template /work/input/template.docx --toc true --require-pinned \
  -o /work/output >"$work/html-odt.json"
reclaim "$html_odt_output"
uv run python - "$work/html-odt.json" "$html_odt_output" <<'PY'
import json
import sys
from pathlib import Path

from pypdf import PdfReader

from tests.golden.html_odt import (
    assert_self_contained_html,
    odt_heading_colors,
    odt_parts,
    odt_text,
)
from tests.golden.html_policy import UNFINISHED_ACTIVE_TEXT

result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
output = Path(sys.argv[2])
assert result["status"] == "succeeded", result
assert any(item.startswith("[template_not_applied]") for item in result["warnings"])
assert sum(item.startswith("[html_attributes_removed]") for item in result["warnings"]) == 1
assert sum(item.startswith("html_literal ") for item in result["warnings"]) == 1, result
assert sorted(path.name for path in output.iterdir()) == [
    "diagram.html",
    "diagram.odt",
    "diagram.pdf",
    "diagram.traceability.json",
]
content = (output / "diagram.html").read_bytes()
html = assert_self_contained_html(content)
assert [source[:22] for source in html.image_sources] == ["data:image/png;base64,"]
assert b'<nav id="TOC" role="doc-toc">' in content
assert b'data-test' not in content
assert b'<span lang="fr">Bonjour</span>' in content
assert all(fragment in " ".join(html.text) for fragment in UNFINISHED_ACTIVE_TEXT)
parts = odt_parts((output / "diagram.odt").read_bytes())
text = odt_text(parts)
assert "Diagram" in text
assert all(fragment in text for fragment in UNFINISHED_ACTIVE_TEXT)
pdf_text = " ".join(page.extract_text() for page in PdfReader(output / "diagram.pdf").pages)
assert all(fragment in pdf_text for fragment in UNFINISHED_ACTIVE_TEXT)
assert any(name.startswith("Pictures/") for name in parts)
assert any(name.startswith("Object ") and name.endswith("/content.xml") for name in parts)
assert odt_heading_colors(parts).get("Heading_20_1") == "#0f4761"
manifest = json.loads((output / "diagram.traceability.json").read_bytes())
assert [item["format"] for item in manifest["outputs"]] == ["pdf", "html", "odt"]
assert "/work" not in json.dumps(manifest)
PY

expect_failure unfinished-active-strict validation "$image" --json convert \
  /work/input/unfinished-active.md --local --strict -o /work/output
grep -q 'html_literal at 1:1' "$work/unfinished-active-strict.err" ||
  fail "Strict mode did not reject the literal HTML warning"

# Editable PPTX path (D22): Marp notes, Mermaid, and a validated PowerPoint template.
mkdir -- "$work/input/pptx"
cat >"$work/input/pptx/deck.md" <<'MARKDOWN'
---
marp: true
paginate: true
---
# First slide

Visible text

<script

<!-- Speaker note -->

---

# Diagram slide

```mermaid
flowchart LR
  A --> B
```
MARKDOWN
podman run --rm --network=none --entrypoint pandoc "$image" \
  --print-default-data-file=reference.pptx >"$work/input/pptx/reference.pptx"
uv run python - "$work/input/pptx" <<'PY'
import io
import sys
import zipfile
from pathlib import Path

directory = Path(sys.argv[1])
reference = (directory / "reference.pptx").read_bytes()


def rewrite(prefix: str, old: bytes, new: bytes) -> bytes:
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(reference)) as source,
        zipfile.ZipFile(output, "w") as target,
    ):
        for info in source.infolist():
            payload = source.read(info)
            if info.filename.startswith(prefix):
                payload = payload.replace(old, new)
            target.writestr(info, payload)
    return output.getvalue()


(directory / "brand.pptx").write_bytes(
    rewrite("ppt/theme/theme1.xml", b'val="4F81BD"', b'val="13579B"')
)
(directory / "incomplete.pptx").write_bytes(
    rewrite("ppt/slideLayouts/", b'name="Title Slide"', b'name="Unrecognized"')
)
(directory / "rejected.md").write_text("# Deck\n\n<script>sample</script>\n")
PY
chmod 0755 "$work/input/pptx"
chmod 0644 "$work/input/pptx/"*
pptx_output="$(new_output pptx)"
local_run "$pptx_output" "$image" --json convert /work/input/pptx/deck.md \
  --local --to pptx --presentation-dialect marp --slide-level 2 \
  --template /work/input/pptx/brand.pptx --require-pinned \
  -o /work/output >"$work/pptx.json"
reclaim "$pptx_output"
uv run python - "$work/pptx.json" "$pptx_output" <<'PY'
import json
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}t"
result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
output = Path(sys.argv[2])
assert result["status"] == "succeeded", result
assert result["engines_pinned"] is True, result
assert {engine["name"] for engine in result["engines"]} == {
    "pandoc",
    "mermaid-cli",
    "chromium",
}
assert "[presentation_metadata at 3:1]" in " ".join(result["warnings"]), result
assert sorted(path.name for path in output.iterdir()) == [
    "deck.pptx",
    "deck.traceability.json",
]


def texts(archive: zipfile.ZipFile, part: str) -> list[str | None]:
    root = ElementTree.fromstring(archive.read(part))  # noqa: S314 - generated output
    return [node.text for node in root.iter(drawing)]


with zipfile.ZipFile(output / "deck.pptx") as deck:
    assert "Visible text" in texts(deck, "ppt/slides/slide1.xml")
    assert "<script" in texts(deck, "ppt/slides/slide1.xml")
    assert "Speaker note" in texts(deck, "ppt/notesSlides/notesSlide1.xml")
    assert "Speaker note" not in texts(deck, "ppt/slides/slide1.xml")
    assert any(name.startswith("ppt/media/") for name in deck.namelist())
    assert b'val="13579B"' in deck.read("ppt/theme/theme1.xml")
    assert not any(name.endswith(".bin") for name in deck.namelist())
manifest = json.loads((output / "deck.traceability.json").read_bytes())
assert [item["format"] for item in manifest["outputs"]] == ["pptx"]
assert manifest["template"]["kind"] == "pptx"
assert manifest["presentation"] == {
    "dialect": "marp",
    "explicit_breaks": True,
    "slide_level": 2,
}
assert manifest["engines_pinned"] is True
assert "/work" not in json.dumps(manifest)
PY
expect_failure pptx-word-template template_type_invalid "$image" --json convert \
  /work/input/pptx/deck.md --local --to pptx --template /work/input/template.docx \
  -o /work/output
expect_failure pptx-incomplete-template template_required_styles "$image" --json \
  convert /work/input/pptx/deck.md --local --to pptx \
  --template /work/input/pptx/incomplete.pptx -o /work/output
expect_failure pptx-raw-html validation "$image" --json convert \
  /work/input/pptx/rejected.md --local --to pptx -o /work/output
grep -q 'html_active_markup at 3:1' "$work/pptx-raw-html.err" ||
  fail "PPTX raw HTML error lacks its category and location"
expect_failure pptx-older-pandoc engine_version_unpinned \
  --env MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=/work/input/older-pandoc \
  "$image" --json convert /work/input/pptx/deck.md --local --to pptx \
  --require-pinned -o /work/output

# A failed profile export can still return a validated PDF with a warning.
install -m 0755 "$repository/scripts/container/profile-export-unavailable.py" \
  "$work/input/standard-pdf-only"
fallback_output="$(new_output pdf-profile-fallback)"
local_run "$fallback_output" \
  --env MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE=/work/input/standard-pdf-only \
  "$image" --json convert /work/input/document.md --local --to pdf --pdf-profile pdf-a-2b \
  -o /work/output >"$work/pdf-profile-fallback.json"
reclaim "$fallback_output"
uv run python - "$work/pdf-profile-fallback.json" "$fallback_output" <<'PY'
import json
import sys
from pathlib import Path

from pypdf import PdfReader

result = json.loads(Path(sys.argv[1]).read_bytes())
output = Path(sys.argv[2])
manifest = json.loads((output / "document.traceability.json").read_bytes())["pdf"]
assert result["status"] == "succeeded", result
assert any("pdf-a-2b profile" in warning for warning in result["warnings"]), result
assert manifest["document_options"]["pdf_profile"] == "pdf-a-2b"
assert manifest["pdf_profile_applied"] is False
assert PdfReader(output / "document.pdf", strict=True).pages
PY

# Failure paths leave no outputs and keep stable, content-free errors.
expect_failure missing-engine engine_missing \
  --env MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE=/nonexistent/soffice \
  "$image" --json convert /work/input/document.md --local --to pdf -o /work/output
expect_failure invalid-input validation \
  "$image" --json convert /work/input/invalid.md --local -o /work/output
expect_failure invalid-diagram mermaid_failure \
  "$image" --json convert /work/input/invalid-diagram.md --local -o /work/output
uv run python - "$work/invalid-diagram.err" <<'PY'
import json
import sys
from pathlib import Path

error = json.loads(Path(sys.argv[1]).read_bytes())["error"]
assert "[mermaid_failure at 3:1] Mermaid diagram 1" in error["message"], error
assert "Private input" not in error["message"], error
PY
expect_failure unpinned engine_version_unpinned \
  --env MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=/work/input/older-pandoc \
  "$image" --json convert /work/input/document.md --local --require-pinned \
  -o /work/output
started="$(date +%s)"
expect_failure timeout conversion_timeout \
  --env MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=/work/input/slow-pandoc \
  "$image" --json --timeout 5 convert /work/input/document.md --local -o /work/output
test "$(($(date +%s) - started))" -lt 120 || fail "timeout was not bounded"

# A failed overwrite keeps the previous complete output set: the runtime UID can
# inspect but not write this host-owned directory, so staging fails.
mkdir -- "$work/output-overwrite"
printf 'previous docx' >"$work/output-overwrite/document.docx"
printf 'previous manifest' >"$work/output-overwrite/document.traceability.json"
chmod 0755 "$work/output-overwrite"
chmod 0644 "$work/output-overwrite/"*
if local_run "$work/output-overwrite" "$image" --json convert \
  /work/input/document.md --local --overwrite -o /work/output \
  >"$work/overwrite.out" 2>"$work/overwrite.err"; then
  fail "read-only overwrite unexpectedly succeeded"
fi
grep -Fq '"code":"output_write_failed"' "$work/overwrite.err" \
  || fail "read-only overwrite did not report output_write_failed"
test "$(cat "$work/output-overwrite/document.docx")" = "previous docx" \
  || fail "failed overwrite changed the previous DOCX"
test "$(cat "$work/output-overwrite/document.traceability.json")" = "previous manifest" \
  || fail "failed overwrite changed the previous manifest"
test "$(find "$work/output-overwrite" -mindepth 1 | wc -l)" = 2 \
  || fail "failed overwrite left staged files"

# Cancellation: SIGTERM to the container's markweave process stops the engine.
cancel_output="$(new_output cancel)"
podman run --detach --name "$cancel_name" \
  --user "$runtime_uid:0" --read-only --cap-drop=all \
  --security-opt=no-new-privileges --security-opt="seccomp=$seccomp_profile" \
  --network=none --memory=1g --cpus=2 --pids-limit=256 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
  --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 --shm-size=256m \
  --env-file "$env_file" \
  --env MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=/work/input/slow-pandoc \
  --volume "$work/input:/work/input:ro,Z" --volume "$cancel_output:/work/output:Z" \
  "$image" --json convert /work/input/document.md --local -o /work/output >/dev/null
for _ in $(seq 1 120); do
  if podman top "$cancel_name" args 2>/dev/null | grep -Fq 'sleep 300'; then
    break
  fi
  sleep 0.5
done
podman top "$cancel_name" args | grep -Fq 'sleep 300' || fail "engine never started"
podman stop --time 30 "$cancel_name" >/dev/null
test "$(podman inspect "$cancel_name" --format '{{.State.ExitCode}}')" = 1 \
  || fail "cancellation did not exit with status 1"
podman logs "$cancel_name" 2>&1 | grep -Fq '"code":"conversion_cancelled"' \
  || fail "cancellation error was not reported"
reclaim "$cancel_output"
test -z "$(ls -A -- "$cancel_output")" || fail "cancellation left outputs"

# Overlapping publication: while another publisher holds the output directory
# lock, an --overwrite run waits with the previous set intact; SIGTERM cancels it
# without publishing, and releasing the lock lets a run publish its complete set.
locked_run() {
  local output="$1"
  podman run --detach --name "$locked_name" \
    --user "$runtime_uid:0" --read-only --cap-drop=all \
    --security-opt=no-new-privileges --security-opt="seccomp=$seccomp_profile" \
    --network=none --memory=1g --cpus=2 --pids-limit=256 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
    --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 --shm-size=256m \
    --env-file "$env_file" \
    --volume "$work/input:/work/input:ro,Z" --volume "$output:/work/output:Z" \
    "$image" --json convert /work/input/document.md --local --overwrite \
    -o /work/output >/dev/null
}
# Hold the lock for a fixed period: releasing means waiting for the holder.
hold_lock() {
  podman unshare flock --exclusive "$1" sleep 25 &
  lock_holder=$!
  for _ in $(seq 1 100); do
    if ! podman unshare flock --nonblock "$1" true 2>/dev/null; then
      return 0
    fi
    sleep 0.1
  done
  fail "the publication lock was not acquired"
}
release_lock() {
  wait "$lock_holder" || fail "the publication lock holder failed"
  lock_holder=""
}
previous_set() {
  printf 'previous docx' | podman unshare tee "$1/document.docx" >/dev/null
  printf 'previous manifest' \
    | podman unshare tee "$1/document.traceability.json" >/dev/null
  podman unshare chown "$runtime_uid:0" \
    "$1/document.docx" "$1/document.traceability.json"
}
expect_previous_set() {
  test "$(podman unshare cat "$1/document.docx")" = "previous docx" \
    || fail "$2 changed the previous DOCX"
  test "$(podman unshare cat "$1/document.traceability.json")" = "previous manifest" \
    || fail "$2 changed the previous manifest"
  test "$(podman unshare find "$1" -mindepth 1 | wc -l)" = 2 \
    || fail "$2 left extra files"
}
for outcome in cancelled released; do
  locked_output="$(new_output "locked-$outcome")"
  previous_set "$locked_output"
  hold_lock "$locked_output"
  locked_run "$locked_output"
  sleep 12
  test "$(podman inspect "$locked_name" --format '{{.State.Running}}')" = true \
    || fail "$outcome publication did not wait for the output lock"
  expect_previous_set "$locked_output" "waiting $outcome publication"
  if [[ "$outcome" == cancelled ]]; then
    podman stop --time 30 "$locked_name" >/dev/null
    release_lock
    test "$(podman inspect "$locked_name" --format '{{.State.ExitCode}}')" = 1 \
      || fail "cancelled locked publication did not exit with status 1"
    podman logs "$locked_name" 2>&1 | grep -Fq '"code":"conversion_cancelled"' \
      || fail "cancelled locked publication did not report cancellation"
    expect_previous_set "$locked_output" "cancelled locked publication"
  else
    release_lock
    test "$(podman wait "$locked_name")" = 0 \
      || fail "released locked publication failed"
    reclaim "$locked_output"
    uv run python - "$locked_output" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

output = Path(sys.argv[1])
manifest = json.loads((output / "document.traceability.json").read_bytes())
docx = (output / "document.docx").read_bytes()
assert manifest["mode"] == "local", manifest
assert manifest["outputs"][0]["sha256"] == hashlib.sha256(docx).hexdigest()
PY
  fi
  podman rm --force "$locked_name" >/dev/null
done

# Interrupted partial commits. Each previous set has a DOCX, PDF, and manifest
# owned by the runtime UID, so a run can hard-link originals before replacing them.
full_previous_set() {
  local name
  for name in document.docx document.pdf document.traceability.json; do
    printf 'previous %s' "$name" | podman unshare tee "$1/$name" >/dev/null
  done
  podman unshare chown "$runtime_uid:0" \
    "$1/document.docx" "$1/document.pdf" "$1/document.traceability.json"
}
set_digests() {
  podman unshare sh -c 'cd "$1" && find . -mindepth 1 | LC_ALL=C sort | \
    while read -r name; do printf "%s " "$name"; sha256sum <"$name"; done' \
    sh "$1"
}
inode_of() {
  podman unshare stat -c '%i' "$1"
}
ctime_of() {
  podman unshare stat -c '%z' "$1"
}
wait_for_marker() {
  local _
  for _ in $(seq 1 600); do
    if podman unshare test -e "$1"; then
      return 0
    fi
    sleep 0.2
  done
  fail "synchronization marker $(basename "$1") never appeared"
}
new_sync() {
  local directory="$work/sync-$1"
  mkdir -- "$directory"
  chmod 0770 -- "$directory"
  podman unshare chown "$runtime_uid:0" "$directory"
  printf '%s\n' "$directory"
}
publication_run() {
  local name="$1" output="$2" sync="$3" modes="$4"
  shift 4
  podman run --detach --name "$name" \
    --user "$runtime_uid:0" --read-only --cap-drop=all \
    --security-opt=no-new-privileges --security-opt="seccomp=$seccomp_profile" \
    --network=none --memory=1g --cpus=2 --pids-limit=256 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
    --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 --shm-size=256m \
    --env-file "$env_file" \
    --env PYTHONPATH=/work/hooks \
    --env "MARKWEAVE_E2E_PUBLICATION_SYNC=$modes" \
    --volume "$sync_hook:/work/hooks:ro,Z" \
    --volume "$sync:/work/sync:Z" \
    --volume "$work/input:/work/input:ro,Z" --volume "$output:/work/output:Z" \
    "$@" \
    "$image" --json convert /work/input/document.md --local --overwrite \
    --to docx,pdf -o /work/output >/dev/null
}

# 1. Failure after a real first replacement, without any hook: the PDF
# destination is a read-only single-file bind mount, so its commit fails after
# the DOCX was replaced. The original DOCX inode must be restored (its ctime
# proves it was relinked and renamed) together with the complete previous set.
failed_output="$(new_output partial-failure)"
full_previous_set "$failed_output"
failed_before="$(set_digests "$failed_output")"
failed_inode="$(inode_of "$failed_output/document.docx")"
failed_ctime="$(ctime_of "$failed_output/document.docx")"
if local_run "$failed_output" \
  --volume "$failed_output/document.pdf:/work/output/document.pdf:ro,Z" \
  "$image" --json convert /work/input/document.md --local --overwrite \
  --to docx,pdf -o /work/output >"$work/partial-failure.out" \
  2>"$work/partial-failure.err"; then
  fail "partial publication failure unexpectedly succeeded"
fi
grep -Fq '"code":"output_write_failed"' "$work/partial-failure.err" \
  || fail "partial publication failure was not reported"
test "$(set_digests "$failed_output")" = "$failed_before" \
  || fail "failed partial publication did not restore the previous set"
test "$(inode_of "$failed_output/document.docx")" = "$failed_inode" \
  || fail "failed partial publication did not restore the original DOCX inode"
test "$(ctime_of "$failed_output/document.docx")" != "$failed_ctime" \
  || fail "the DOCX was never replaced before the PDF failure"

# 2. Cancellation after a real first replacement: the test-only hook pauses
# right after the DOCX replacement, the host checks the new DOCX is published,
# sends SIGTERM to the container, and expects the previous set back.
cancel_output="$(new_output partial-cancel)"
cancel_sync="$(new_sync partial-cancel)"
full_previous_set "$cancel_output"
cancel_before="$(set_digests "$cancel_output")"
cancel_inode="$(inode_of "$cancel_output/document.docx")"
publication_run "$first_name" "$cancel_output" "$cancel_sync" \
  pause-after-first-replacement
wait_for_marker "$cancel_sync/replaced"
test "$(inode_of "$cancel_output/document.docx")" != "$cancel_inode" \
  || fail "the DOCX was not replaced before cancellation"
podman kill --signal TERM "$first_name" >/dev/null
podman unshare touch "$cancel_sync/continue"
test "$(podman wait "$first_name")" = 1 \
  || fail "cancelled partial publication did not exit with status 1"
podman logs "$first_name" 2>&1 | grep -Fq '"code":"conversion_cancelled"' \
  || fail "cancelled partial publication did not report cancellation"
test "$(set_digests "$cancel_output")" = "$cancel_before" \
  || fail "cancelled partial publication did not restore the previous set"
test "$(inode_of "$cancel_output/document.docx")" = "$cancel_inode" \
  || fail "cancelled partial publication did not restore the original DOCX"
podman rm --force "$first_name" >/dev/null

# 3. Competing publisher: the first run replaces the DOCX, fails on its
# read-only PDF, and pauses before restoring while holding the directory lock.
# The second run must report that it is waiting for that lock, and may publish
# only after the rollback finished: its complete set must be digest-consistent.
race_output="$(new_output competing)"
first_sync="$(new_sync competing-first)"
second_sync="$(new_sync competing-second)"
full_previous_set "$race_output"
race_inode="$(inode_of "$race_output/document.docx")"
publication_run "$first_name" "$race_output" "$first_sync" pause-before-restore \
  --volume "$race_output/document.pdf:/work/output/document.pdf:ro,Z"
wait_for_marker "$first_sync/restore-started"
test "$(inode_of "$race_output/document.docx")" != "$race_inode" \
  || fail "the first publisher did not replace the DOCX before rollback"
publication_run "$second_name" "$race_output" "$second_sync" report-lock-wait
wait_for_marker "$second_sync/lock-wait"
test "$(podman inspect "$second_name" --format '{{.State.Running}}')" = true \
  || fail "the competing publisher did not wait for the rollback"
podman unshare touch "$first_sync/continue"
test "$(podman wait "$first_name")" = 1 || fail "first publisher did not fail"
podman logs "$first_name" 2>&1 | grep -Fq '"code":"output_write_failed"' \
  || fail "first publisher did not report its write failure"
test "$(podman wait "$second_name")" = 0 \
  || fail "competing publisher failed: $(podman logs "$second_name" 2>&1)"
reclaim "$race_output"
uv run python - "$race_output" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

output = Path(sys.argv[1])
assert sorted(path.name for path in output.iterdir()) == [
    "document.docx",
    "document.pdf",
    "document.traceability.json",
]
manifest = json.loads((output / "document.traceability.json").read_bytes())
digests = {item["format"]: item["sha256"] for item in manifest["outputs"]}
for output_format in ("docx", "pdf"):
    content = (output / f"document.{output_format}").read_bytes()
    assert digests[output_format] == hashlib.sha256(content).hexdigest(), output_format
assert (output / "document.pdf").read_bytes().startswith(b"%PDF-")
PY
podman rm --force "$first_name" "$second_name" >/dev/null

# Batch results remain available when another input fails.
mkdir -p "$work/input/batch"
printf '# Good batch document\n' >"$work/input/batch/good.md"
printf '![Missing](missing.png)\n' >"$work/input/batch/missing.md"
printf '![Mounted](mounted/pixel.png)\n' >"$work/input/batch/mounted-asset.md"
ln -s good.md "$work/input/batch/link.md"
ln -s batch "$work/input/batch-alias"
mkdir -p "$work/input/batch/mounted" "$work/batch-mounted"
printf '# Separately mounted document\n' >"$work/batch-mounted/skip.md"
uv run python -c 'import sys; from PIL import Image; Image.new("RGB", (1, 1)).save(sys.argv[1])' \
  "$work/batch-mounted/pixel.png"
batch_output="$(new_output batch)"
batch_status=0
local_run "$batch_output" \
  --volume "$work/batch-mounted:/work/input/batch/mounted:ro,Z" \
  "$image" --json convert /work/input/batch-alias \
  --local --batch --concurrency 2 --require-pinned -o /work/output \
  >"$work/batch.out" 2>"$work/batch.err" || batch_status=$?
test "$batch_status" = 1 || fail "batch did not report mixed outcomes"
test ! -s "$work/batch.err" || fail "batch emitted an unexpected error"
reclaim "$batch_output"
uv run python - "$work/batch.out" "$batch_output" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_bytes())
assert (report["mode"], report["succeeded"], report["failed"]) == ("local", 1, 2)
items = {item["source"]: item for item in report["items"]}
assert items["missing.md"]["error"]["code"] == "validation"
assert items["mounted-asset.md"]["error"] == {
    "code": "validation",
    "message": "Referenced asset 'mounted/pixel.png' is on a separate filesystem.",
}
assert report["skipped_mounts"] == [{
    "path": "mounted",
    "message": "skipped: separate filesystem; run a batch with it as its own root",
}]
assert report["warnings"] == [{"path": "link.md", "message": "skipped: symbolic link"}]
assert not (Path(sys.argv[2]) / "skip.docx").exists()
with zipfile.ZipFile(Path(sys.argv[2]) / "good.docx") as document:
    assert b"Good batch document" in document.read("word/document.xml")
assert not (Path(sys.argv[2]) / "missing.docx").exists()
assert not (Path(sys.argv[2]) / "mounted-asset.docx").exists()
PY

printf '# Literal batch document\n' >"$work/input/batch/report[1].md"
printf '# Glob match\n' >"$work/input/batch/report1.md"
literal_output="$(new_output literal)"
local_run "$literal_output" "$image" --json convert '/work/input/batch/report[1].md' \
  --local --batch --require-pinned -o /work/output >"$work/literal.out"
reclaim "$literal_output"
uv run python - "$work/literal.out" "$literal_output" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_bytes())
assert [(item["source"], item["status"]) for item in report["items"]] == [
    ("report[1].md", "succeeded")
]
assert report["warnings"] == [{
    "path": "report[1].md",
    "message": "pattern matched an existing path literally; it was not expanded as a glob",
}]
with zipfile.ZipFile(Path(sys.argv[2]) / "report[1].docx") as document:
    assert b"Literal batch document" in document.read("word/document.xml")
PY

# Batch documents share assets anywhere inside the batch root, never outside it.
mkdir -p "$work/input/shared-batch/docs/a" "$work/input/shared-batch/docs/shared" \
  "$work/input/shared-batch/docs/links"
uv run python -c 'import sys; from PIL import Image; Image.new("RGB", (4, 4), "red").save(sys.argv[1])' \
  "$work/input/shared-batch/docs/shared/pixel.png"
cp "$work/input/shared-batch/docs/shared/pixel.png" "$work/input/shared-outside.png"
printf '# Shared asset\n\n![Pixel](../shared/pixel.png)\n' \
  >"$work/input/shared-batch/docs/a/report.md"
printf '![Outside](../shared-outside.png)\n' >"$work/input/shared-batch/escape.md"
ln -s ../../../shared-outside.png "$work/input/shared-batch/docs/links/pixel.png"
printf '![Link](../links/pixel.png)\n' >"$work/input/shared-batch/docs/a/link.md"
shared_output="$(new_output shared)"
shared_status=0
local_run "$shared_output" "$image" --json convert /work/input/shared-batch \
  --local --batch --require-pinned -o /work/output \
  >"$work/shared.out" 2>"$work/shared.err" || shared_status=$?
test "$shared_status" = 1 || fail "shared-asset batch did not report mixed outcomes"
test ! -s "$work/shared.err" || fail "shared-asset batch emitted an unexpected error"
reclaim "$shared_output"
uv run python - "$work/shared.out" "$shared_output" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_bytes())
assert (report["succeeded"], report["failed"]) == (1, 2), report
items = {item["source"]: item for item in report["items"]}
assert items["docs/a/report.md"]["status"] == "succeeded"
assert items["escape.md"]["error"] == {
    "code": "validation",
    "message": "Referenced asset '../shared-outside.png' is outside the batch root. "
    "Move it inside the batch root or select a batch root that contains it.",
}
assert items["docs/a/link.md"]["error"] == {
    "code": "validation",
    "message": "Referenced asset '../links/pixel.png' reaches a symbolic link, "
    "which batch conversion does not follow.",
}
with zipfile.ZipFile(Path(sys.argv[2]) / "report.docx") as document:
    assert b"Shared asset" in document.read("word/document.xml")
    assert any(name.startswith("word/media/") for name in document.namelist())
assert not (Path(sys.argv[2]) / "escape.docx").exists()
assert not (Path(sys.argv[2]) / "link.docx").exists()
PY

# HTTP batch discovery also skips a mounted subtree before contacting the service.
mkdir -p "$work/input/http-mount/mounted"
local_run "$batch_output" \
  --volume "$work/batch-mounted:/work/input/http-mount/mounted:ro,Z" \
  "$image" --json --timeout 5 convert /work/input/http-mount --batch \
  >"$work/http-mount.out"
uv run python - "$work/http-mount.out" <<'PY'
import json
import sys
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_bytes())
assert (report["mode"], report["succeeded"], report["failed"]) == ("http", 0, 0)
assert report["items"] == []
assert [item["path"] for item in report["skipped_mounts"]] == ["mounted"]
PY

# A separate output path can be a second mount of an input directory.
mkdir -p "$work/input/alias/team"
printf '%s\n' '---' 'bibliography: team/doc.traceability.json' '---' 'See [@sample].' \
  >"$work/input/alias/doc.md"
printf '%s\n' '[{"id":"sample","type":"book","title":"Sample"}]' \
  >"$work/input/alias/team/doc.traceability.json"
alias_status=0
local_run "$work/input/alias/team" "$image" --json convert "/work/input/alias/*.md" \
  --local --batch --overwrite -o /work/output \
  >"$work/alias.out" 2>"$work/alias.err" || alias_status=$?
test "$alias_status" = 2 || fail "batch did not reject an alias of an input directory"
test ! -s "$work/alias.out" || fail "aliased output emitted a result"
grep -Fq '"code":"output_input_conflict"' "$work/alias.err" \
  || fail "aliased output was not identified"
test "$(cat "$work/input/alias/team/doc.traceability.json")" = \
  '[{"id":"sample","type":"book","title":"Sample"}]' || fail "batch changed its bibliography"

# Watch must reject an escaping asset and recover after it becomes a real file.
mkdir -p "$work/input/watch"
base64 --decode "$repository/examples/quickstart-template.docx.base64" \
  >"$work/input/watch-reference.docx"
ln -s watch-reference.docx "$work/input/watch-reference-link.docx"
printf '# Initial text\n\n![Pixel](pixel.png)\n' >"$work/input/watch/document.md"
printf 'Outside the watched input tree\n' >"$work/input/external.png"
ln -s ../external.png "$work/input/watch/pixel.png"
watch_output="$(new_output watch)"
local_run "$watch_output" --name "$watch_name" "$image" --json convert /work/input/watch \
  --local --watch --require-pinned --template /work/input/watch-reference-link.docx -o /work/output \
  >"$work/watch.out" 2>"$work/watch.err" &
watch_pid=$!

wait_watch_results() {
  local expected="$1"
  for _ in $(seq 1 200); do
    if [[ "$(wc -l <"$work/watch.out")" -ge "$expected" ]]; then
      return
    fi
    kill -0 "$watch_pid" || fail "watch stopped before reporting"
    sleep 0.1
  done
  fail "watch did not emit $expected reports"
}

write_watch_image() {
  uv run python - "$work/input/watch/pixel.png" "$1" <<'PY'
import sys
from pathlib import Path

from PIL import Image

path = Path(sys.argv[1])
temporary = path.with_suffix(".tmp")
Image.new("RGB", (8, 8), sys.argv[2]).save(temporary, format="PNG")
temporary.replace(path)
PY
}

wait_watch_results 1
test -L "$work/input/watch/pixel.png" || fail "watch modified the input link"
write_watch_image red
wait_watch_results 2
podman unshare cat "$watch_output/document.traceability.json" >"$work/watch-first.json"
write_watch_image blue
wait_watch_results 3
podman unshare cat "$watch_output/document.traceability.json" >"$work/watch-second.json"
printf '# Edited text\n\n![Pixel](pixel.png)\n' >"$work/input/watch/document.md"
wait_watch_results 4
podman kill --signal TERM "$watch_name" >/dev/null
watch_status=0
wait "$watch_pid" || watch_status=$?
test "$watch_status" = 1 || fail "watch did not retain the earlier failure"
test ! -s "$work/watch.err" || fail "watch emitted an unexpected error"
reclaim "$watch_output"
uv run python - "$work" "$watch_output" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

work, output = map(Path, sys.argv[1:])
waves = [json.loads(line) for line in (work / "watch.out").read_text().splitlines()]
assert [(wave["succeeded"], wave["failed"]) for wave in waves] == [(0, 1), (1, 0), (1, 0), (1, 0)]
assert waves[0]["items"][0]["error"]["code"] == "validation"
first = json.loads((work / "watch-first.json").read_bytes())
second = json.loads((work / "watch-second.json").read_bytes())
assert first["source"]["sha256"] != second["source"]["sha256"]
with zipfile.ZipFile(output / "document.docx") as document:
    assert b"Edited text" in document.read("word/document.xml")
assert (work / "input/external.png").read_text() == "Outside the watched input tree\n"
PY

# Watch regenerates a document when a shared asset outside its directory changes.
mkdir -p "$work/input/shared-watch/docs" "$work/input/shared-watch/shared"
write_shared_image() {
  uv run python - "$work/input/shared-watch/shared/pixel.png" "$1" <<'PY'
import sys
from pathlib import Path

from PIL import Image

path = Path(sys.argv[1])
temporary = path.with_suffix(".tmp")
Image.new("RGB", (8, 8), sys.argv[2]).save(temporary, format="PNG")
temporary.replace(path)
PY
}
write_shared_image green
printf '# Shared watch\n\n![Pixel](../shared/pixel.png)\n' \
  >"$work/input/shared-watch/docs/document.md"
shared_watch_output="$(new_output shared-watch)"
local_run "$shared_watch_output" --name "$shared_watch_name" "$image" --json convert \
  /work/input/shared-watch --local --watch --require-pinned -o /work/output \
  >"$work/shared-watch.out" 2>"$work/shared-watch.err" &
watch_pid=$!
wait_shared_watch_results() {
  local expected="$1"
  for _ in $(seq 1 200); do
    if [[ "$(wc -l <"$work/shared-watch.out")" -ge "$expected" ]]; then
      return
    fi
    kill -0 "$watch_pid" || fail "shared-asset watch stopped before reporting"
    sleep 0.1
  done
  fail "shared-asset watch did not emit $expected reports"
}
wait_shared_watch_results 1
podman unshare cat "$shared_watch_output/document.traceability.json" \
  >"$work/shared-watch-first.json"
write_shared_image purple
wait_shared_watch_results 2
podman kill --signal TERM "$shared_watch_name" >/dev/null
watch_status=0
wait "$watch_pid" || watch_status=$?
test "$watch_status" = 0 || fail "shared-asset watch reported a failure"
test ! -s "$work/shared-watch.err" || fail "shared-asset watch emitted an unexpected error"
reclaim "$shared_watch_output"
uv run python - "$work" "$shared_watch_output" <<'PY'
import json
import sys
from pathlib import Path

work, output = map(Path, sys.argv[1:])
waves = [
    json.loads(line) for line in (work / "shared-watch.out").read_text().splitlines()
]
assert [(wave["succeeded"], wave["failed"]) for wave in waves] == [(1, 0), (1, 0)]
first = json.loads((work / "shared-watch-first.json").read_bytes())
second = json.loads((output / "document.traceability.json").read_bytes())
assert first["source"]["sha256"] != second["source"]["sha256"]
PY

echo "Final-image local conversion, batch, and watch E2E passed for $image."
