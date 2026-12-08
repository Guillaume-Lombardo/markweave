"""Exercise forward upload limits against the deployed rootless images."""

import http.client
import io
import json
import os
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from queue import Empty, Queue
from threading import Thread
from time import monotonic, sleep
from typing import IO, Self
from urllib.parse import urlsplit

import pytest
from PIL import Image

from markweave.conversion.markdown_blockquote import DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS
from scripts.container.api_workflow_smoke import multipart
from tests.blockquote_corpus import (
    NESTED_QUOTATION,
    alternating_fence_quotes,
    quoted_document,
)
from tests.e2e.service_workflow import (
    ServiceClient,
    decode_object,
    error_payload,
    expect,
    submit_conversion,
    wait_for_job,
)
from tests.footnote_corpus import repeated_long_note
from tests.golden.readme_inputs import (
    assert_readme_docx,
    assert_readme_pdf,
    assert_readme_pptx,
    assert_readme_warnings,
    readme_package,
)

pytestmark = [pytest.mark.e2e, pytest.mark.requires_podman]

# Default blockquote limits refuse this generic shape in under one CPU second.
_DEFAULT_REFUSED_QUOTES = alternating_fence_quotes(100, 100_000)

_ARCHIVE_WARNINGS = [
    "[image_resize] Image 'assets/photo.png' resized from 2500\u00d71000 to 2000\u00d7800.",
    "archive_extra_members: Additional archive files were skipped.",
]


def _archive() -> bytes:
    image = io.BytesIO()
    Image.new("RGB", (2_500, 1_000), "blue").save(image, format="PNG")
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("document.md", "![Photo](assets/photo.png)\n")
        archive.writestr("assets/photo.png", image.getvalue())
        archive.writestr("notes.md", b"x" * 700_000)
        archive.writestr("appendix.md", b"y" * 400_000)
    return source.getvalue()


def test_confirmed_archive_and_resized_docx() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    actor = client.login("e2e-admin", "e2e-admin-password")
    archive = _archive()

    def submit(source: bytes, *, confirmed: bool):
        fields = [("output", "docx")]
        if confirmed:
            fields.append(("allow_large_archive", "true"))
        body, content_type = multipart(fields, [("source", "sizing.zip", source)])
        return client.request(
            "POST",
            "/api/v1/conversions",
            body=body,
            content_type=content_type,
            mutate=True,
        )

    rejected = submit(archive, confirmed=False)
    expect(rejected, 413, "unconfirmed large archive")
    error = error_payload(rejected)
    assert error["code"] == "ARCHIVE_SIZE_CONFIRMATION_REQUIRED"
    assert error["dimension"] == "upload"
    assert error["actual_bytes"] == len(archive)

    above_hard = submit(b"x" * 4_000_001, confirmed=True)
    expect(above_hard, 413, "hard upload ceiling")
    assert error_payload(above_hard)["code"] == "CONVERSION_SIZE_LIMIT_EXCEEDED"

    accepted = submit(archive, confirmed=True)
    expect(accepted, 202, "confirmed large archive")
    job = decode_object(accepted, "read confirmed conversion")
    location = accepted.headers["location"]
    finished = wait_for_job(client, location)
    assert finished["state"] == "succeeded", finished.get("error_code")
    assert finished["warnings"] == _ARCHIVE_WARNINGS
    download = client.request("GET", location + "/result")
    expect(download, 200, "download resized DOCX")
    with zipfile.ZipFile(io.BytesIO(download.body)) as docx:
        (image_name,) = (
            name for name in docx.namelist() if name.startswith("word/media/")
        )
        with Image.open(io.BytesIO(docx.read(image_name))) as embedded:
            assert embedded.format == "PNG"
            assert embedded.size == (2_000, 800)

    audit = client.request("GET", "/api/v1/audit")
    expect(audit, 200, "read large archive audit")
    assert any(
        entry["operation"] == "large_archive_override"
        and entry["target_id"] == job["id"]
        and entry["actor_id"] == actor["user"]["id"]
        and any(size["actual_bytes"] == len(archive) for size in entry["sizes"])
        for entry in json.loads(audit.body)
    )


def _assert_upload_timeout(connection: http.client.HTTPConnection) -> None:
    assert connection.sock is not None
    with connection.sock.dup() as transport, connection.getresponse() as timed_out:
        assert timed_out.status == 408
        assert timed_out.getheader("Connection") == "close"
        assert json.loads(timed_out.read())["error"]["code"] == (
            "CONVERSION_UPLOAD_TIMED_OUT"
        )
        transport.settimeout(3)
        assert transport.recv(1) == b""


def _finish_upload(connection: http.client.HTTPConnection, body: bytes) -> None:
    connection.send(body)
    with connection.getresponse() as admitted:
        assert admitted.status == 202
        admitted.read()


def test_forward_upload_saturation_rejects_before_reading_and_allows_retry() -> None:
    base_url = os.environ["MARKWEAVE_E2E_CONVERSION_URL"]
    origin = urlsplit(base_url)
    assert origin.scheme == "http"
    host = origin.hostname
    assert host is not None
    client = ServiceClient(base_url)
    login = client.request(
        "POST",
        "/api/v1/login",
        body=b'{"username":"e2e-admin","password":"e2e-admin-password"}',
        content_type="application/json",
    )
    expect(login, 200, "sign in for concurrent forward uploads")
    cookie = next(
        raw.split(";", 1)[0]
        for raw in login.set_cookies
        if raw.startswith("md_converter_session=")
    )
    csrf = decode_object(login, "read upload session")["csrf_token"]
    body, content_type = multipart(
        [("output", "docx")], [("source", "capacity.md", b"# Upload capacity")]
    )
    path = "/api/v1/conversions"
    before = decode_object(client.request("GET", path), "list jobs before upload")
    before_audit = client.request("GET", "/api/v1/audit")
    expect(before_audit, 200, "read audit before upload")

    def start_upload(connections: ExitStack) -> http.client.HTTPConnection:
        connection = http.client.HTTPConnection(host, origin.port, timeout=20)
        connections.callback(connection.close)
        connection.putrequest("POST", path)
        connection.putheader("Cookie", cookie)
        connection.putheader("X-CSRF-Token", csrf)
        connection.putheader("Content-Type", content_type)
        connection.putheader("Content-Length", str(len(body)))
        connection.putheader("Expect", "100-continue")
        connection.endheaders()
        return connection

    def hold_all_slots(connections: ExitStack) -> list[http.client.HTTPConnection]:
        pending = [start_upload(connections) for _ in range(4)]
        for connection in pending:
            assert connection.sock is not None
            # Uvicorn acknowledges only when the application first reads the body.
            with connection.sock.makefile("rb") as stream:
                assert stream.readline().split()[:2] == [b"HTTP/1.1", b"100"]
                assert stream.readline() == b"\r\n"
        return pending

    with ExitStack() as connections:
        pending = hold_all_slots(connections)
        # Send no body. If the application asks for it, getresponse will time out.
        with start_upload(connections).getresponse() as rejected:
            assert rejected.status == 503
            assert rejected.getheader("Retry-After") == "1"
            assert json.loads(rejected.read())["error"]["code"] == (
                "CONVERSION_UPLOAD_CAPACITY_EXCEEDED"
            )
        assert (
            decode_object(client.request("GET", path), "list jobs at capacity")["total"]
            == before["total"]
        )
        assert client.request("GET", "/api/v1/audit").body == before_audit.body

        _finish_upload(pending[0], body)
        retried = client.request(
            "POST",
            path,
            body=body,
            content_type=content_type,
            headers={"X-CSRF-Token": csrf},
        )
        expect(retried, 202, "retry forward upload after a slot is released")
        finished = wait_for_job(client, retried.headers["location"])
        assert finished["state"] == "succeeded"

        for connection in pending[1:]:
            _assert_upload_timeout(connection)
        assert (
            decode_object(client.request("GET", path), "list jobs after body timeout")[
                "total"
            ]
            == before["total"] + 2
        )
        # Reacquire every slot to detect leaks among the expired uploads.
        fresh = hold_all_slots(connections)
        _finish_upload(fresh[0], body)


def test_final_image_converts_macos_readme_without_external_images() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")
    _, location = submit_conversion(
        client, None, "both", readme_package(), filename="readme.zip"
    )
    finished = wait_for_job(client, location)
    assert finished["state"] == "succeeded", finished.get("error_message")
    assert_readme_warnings(finished["warnings"])
    download = client.request("GET", location + "/result")
    expect(download, 200, "download README artifacts")
    with zipfile.ZipFile(io.BytesIO(download.body)) as result:
        assert_readme_docx(result.read("document.docx"))
        assert_readme_pdf(result.read("document.pdf"))
    _, location = submit_conversion(
        client, None, "pptx", readme_package(), filename="readme.zip"
    )
    finished = wait_for_job(client, location)
    assert finished["state"] == "succeeded", finished.get("error_message")
    assert_readme_warnings(finished["warnings"])
    download = client.request("GET", location + "/result")
    expect(download, 200, "download README presentation")
    assert_readme_pptx(download.body)
    for filename in ("readme.markdown", "readme.mkd"):
        _, location = submit_conversion(
            client, None, "docx", "# UTF-16 résumé".encode("utf-16"), filename=filename
        )
        assert wait_for_job(client, location)["state"] == "succeeded"


def test_final_image_scans_compressed_macos_extras() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")
    # Standard scanner test marker. Compress it to require a member-level scan.
    marker = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.md", b"# Clean document")
        archive.writestr("__MACOSX/._README.md", marker)
    assert marker not in payload.getvalue()
    body, media_type = multipart(
        [("output", "docx")], [("source", "readme.zip", payload.getvalue())]
    )
    response = client.request(
        "POST", "/api/v1/conversions", body=body, content_type=media_type, mutate=True
    )
    expect(response, 422, "scan ignored desktop entry")
    assert error_payload(response)["code"] == "UPLOAD_MALWARE_DETECTED"


def test_final_image_refuses_protocol_relative_links() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")
    _, location = submit_conversion(
        client, None, "docx", b"[Guide](//files.example.test/docs)"
    )
    finished = wait_for_job(client, location)
    assert finished["state"] == "failed"
    assert finished["error_code"] == "validation"
    expect(client.request("GET", location + "/result"), 409, "refuse unsafe URI result")


def _assert_cli_blockquote_limits() -> None:
    # Run the installed CLI in the existing rootless image. The first conversion
    # drops the container's blockquote settings to use the parser defaults.
    script = """
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

defaults = {
    name: value
    for name, value in os.environ.items()
    if not name.startswith("MARKWEAVE_CONVERSION_BLOCKQUOTE_")
}
raised = defaults | {
    "MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS": "1024",
    "MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS": "20",
}
with tempfile.TemporaryDirectory(prefix="blockquote-", dir="/work") as directory:
    root = Path(directory)
    source = root / "example.md"
    source.write_text(sys.stdin.read(), encoding="utf-8")
    command = ["markweave", "convert", str(source), "--local", "--to", "docx",
               "-o", directory]
    started = monotonic()
    refused = subprocess.run(command, env=defaults, capture_output=True, text=True,
                             check=False, timeout=30)
    elapsed = monotonic() - started
    assert refused.returncode != 0, refused.stdout
    assert "markdown_blockquote_complexity" in refused.stdout + refused.stderr, (
        refused.stdout + refused.stderr
    )
    assert elapsed < 10, elapsed
    assert not (root / "example.docx").exists()

    subprocess.run(command, env=raised, check=True, timeout=60)
    with ZipFile(root / "example.docx") as docx:
        assert b">x</w:t>" in docx.read("word/document.xml")
"""
    completed = subprocess.run(
        [
            "podman",
            "exec",
            "--interactive",
            os.environ["MARKWEAVE_E2E_CONVERSION_CONTAINER"],
            "/opt/md-converter/venv/bin/python",
            "-c",
            script,
        ],
        input=_DEFAULT_REFUSED_QUOTES,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr


def test_final_image_applies_blockquote_limits_to_previews_and_jobs() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")

    # Standalone uses defaults. Distributed uses a reduced limit to exercise
    # both API and worker diagnostics.
    visits = int(
        os.environ.get("MARKWEAVE_E2E_BLOCKQUOTE_LINE_VISITS")
        or DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS
    )
    text = NESTED_QUOTATION.encode("utf-8")
    body, media_type = multipart([], [("source", "example.md", text)])
    started = monotonic()
    response = client.request(
        "POST",
        "/api/v1/presentation-plan",
        body=body,
        content_type=media_type,
        mutate=True,
    )
    assert monotonic() - started < 10
    if visits < DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS:
        expect(response, 422, "bound blockquote presentation preview")
        error = error_payload(response)
        assert error["code"] == "CONVERSION_VALIDATION"
        assert error["message"].startswith("[markdown_blockquote_complexity at ")
        assert "Private quotation" not in error["message"]

        _, location = submit_conversion(client, None, "docx", text)
        failed = wait_for_job(client, location, timeout_seconds=15)
        assert failed["state"] == "failed", failed
        assert failed["error_code"] == "validation"
        assert failed["error_detail"] == "markdown_blockquote_complexity"
        assert "Private quotation" not in failed["error_message"]

        _assert_cli_blockquote_limits()
        text = b"> An ordinary quotation.\n"
    else:
        expect(response, 200, "plan nested quotation")
        plan = decode_object(response, "read the quotation presentation plan")
        assert plan["titles"] == ["Example"]

        body, media_type = multipart(
            [], [("source", "quotes.md", _DEFAULT_REFUSED_QUOTES.encode("utf-8"))]
        )
        started = monotonic()
        refused = client.request(
            "POST",
            "/api/v1/presentation-plan",
            body=body,
            content_type=media_type,
            mutate=True,
        )
        assert monotonic() - started < 10
        expect(refused, 422, "bound default blockquote presentation preview")
        error = error_payload(refused)
        assert error["code"] == "CONVERSION_VALIDATION"
        assert error["message"].startswith("[markdown_blockquote_complexity at ")

    _, location = submit_conversion(client, None, "docx", text)
    converted = wait_for_job(client, location, timeout_seconds=30)
    assert converted["state"] == "succeeded", converted.get("error_message")
    expect(client.request("GET", location + "/result"), 200, "download quoted DOCX")


def test_final_image_accepts_a_large_quote_rich_document() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")

    source = quoted_document("mixed", 1_000_000)
    body, media_type = multipart([], [("source", "handover.md", source)])
    preview = client.request(
        "POST",
        "/api/v1/presentation-plan",
        body=body,
        content_type=media_type,
        mutate=True,
    )
    expect(preview, 200, "plan a large quote-rich document")
    assert decode_object(preview, "read the quote-rich presentation plan")[
        "titles"
    ] == [
        "Handover",
    ]

    _, location = submit_conversion(client, None, "docx", source)
    converted = wait_for_job(client, location, timeout_seconds=90)
    assert converted["state"] == "succeeded", converted.get("error_message")
    result = client.request("GET", location + "/result")
    expect(result, 200, "download the quote-rich DOCX")
    with zipfile.ZipFile(io.BytesIO(result.body)) as docx:
        document = docx.read("word/document.xml")
        assert b"Release handover" in document
        assert b"Uses a cached connection" in document


def test_final_image_neutralizes_nested_footnotes_and_bounds_pandoc_memory() -> None:
    client = ServiceClient(os.environ["MARKWEAVE_E2E_CONVERSION_URL"])
    client.login("e2e-admin", "e2e-admin-password")

    # Without neutralization, Pandoc grows without bound on this cycle.
    cycle = b"Body text[^1].\n\n[^1]: Private note[^1].\n"
    _, location = submit_conversion(client, None, "docx", cycle)
    converted = wait_for_job(client, location, timeout_seconds=60)
    assert converted["state"] == "succeeded", converted.get("error_message")
    assert converted["warnings"] == [
        "[footnote_nested at 3:19] A footnote reference inside a footnote was kept "
        "as text."
    ]
    result = client.request("GET", location + "/result")
    expect(result, 200, "download the nested-footnote DOCX")
    with zipfile.ZipFile(io.BytesIO(result.body)) as docx:
        assert b"Private note[^1]." in docx.read("word/footnotes.xml")

    # Too many copies of one long note fail validation before Pandoc runs.
    note = b"Private note text. " * 500
    bomb = b"Body" + b"[^1]" * 20_000 + b"\n\n[^1]: " + note + b"\n"
    _, location = submit_conversion(client, None, "docx", bomb)
    refused = wait_for_job(client, location, timeout_seconds=30)
    assert refused["state"] == "failed", refused
    assert refused["error_code"] == "validation"
    assert refused["error_message"].startswith("[footnote_expansion] ")
    assert "Private" not in refused["error_message"]

    # These copies fit the expansion budget, but the DOCX writer needs about
    # 1.1 GiB of Pandoc heap, above the shipped writer cap (384 MiB at the
    # 768 MiB E2E worker budget, the 640 MiB ceiling at larger budgets). The job
    # fails once with a content-free detail instead of exhausting the worker's
    # memory and being replayed.
    heavy = repeated_long_note().encode("utf-8")
    _, location = submit_conversion(client, None, "docx", heavy)
    started = monotonic()
    failed = wait_for_job(client, location, timeout_seconds=120)
    assert failed["state"] == "failed", failed
    assert failed["error_code"] == "pandoc_failure"
    assert failed["error_detail"] == "memory_limit"
    assert failed["attempt"] == 1
    assert "word" not in failed["error_message"].lower()
    assert monotonic() - started < 120
    expect(client.request("GET", location + "/result"), 409, "refuse failed result")
    again = decode_object(client.request("GET", location), "poll the failed job")
    assert again["state"] == "failed"
    assert again["attempt"] == 1


def test_final_image_previews_4_mb_without_delaying_other_requests() -> None:
    base_url = os.environ["MARKWEAVE_E2E_CONVERSION_URL"]
    previewer = ServiceClient(base_url)
    previewer.login("e2e-admin", "e2e-admin-password")
    prober = ServiceClient(base_url)
    prober.login("e2e-admin", "e2e-admin-password")
    source = quoted_document("mixed", 4_000_000)
    body, media_type = multipart(
        [("allow_large_archive", "true")], [("source", "handover.md", source)]
    )
    small_body, small_media_type = multipart([], [("source", "slides.md", b"# One\n")])

    latencies = []
    stopped_latency = None
    second_preview = None
    # The hold polls inside the container from before the upload starts, so it
    # stops the preview process as soon as it exists. A stopped child cannot
    # finish, so the first preview stays in flight until the 429 is checked.
    # The hold resumes the child itself once released, so every path below
    # releases it before the pool waits for the first preview.
    with _PreviewProcessHold() as hold, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            # A 4 MB preview can exceed the default 30-second read timeout.
            preview = pool.submit(
                previewer.request,
                "POST",
                "/api/v1/presentation-plan",
                body=body,
                content_type=media_type,
                mutate=True,
                timeout=180,
            )
            while not preview.done():
                if second_preview is None and hold.stopped_pid() is not None:
                    try:
                        # The child is confirmed stopped, so this read
                        # certainly overlaps the first preview.
                        stopped_latency = _timed_session_read(prober)
                        second_preview = previewer.request(
                            "POST",
                            "/api/v1/presentation-plan",
                            body=small_body,
                            content_type=small_media_type,
                            mutate=True,
                        )
                    finally:
                        hold.release()
                latencies.append(_timed_session_read(prober))
                sleep(0.2)
        finally:
            hold.release()
        planned = preview.result()

    # Parsing ran in a separate process inside the container. A stopped child
    # holds its preview open, so the loop above cannot miss it.
    assert second_preview is not None, (
        f"the preview finished before a preview process was stopped: {hold.errors}"
    )
    expect(planned, 200, "plan a 4 MB document")
    assert decode_object(planned, "read the 4 MB presentation plan")["titles"] == [
        "Handover"
    ]
    expect(second_preview, 429, "refuse a second preview from the same user")
    assert second_preview.headers["retry-after"] == "1"
    assert (
        decode_object(second_preview, "read the refused preview")["error"]["code"]
        == "PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED"
    )
    # One 4 MB preview alone delays no request by much; this bound guards the
    # documented limit while the preview is in flight and while it runs.
    assert stopped_latency is not None
    assert stopped_latency < 2.0, stopped_latency
    assert max(latencies, default=0.0) < 2.0, latencies
    expect(
        previewer.request(
            "POST",
            "/api/v1/presentation-plan",
            body=small_body,
            content_type=small_media_type,
            mutate=True,
        ),
        200,
        "preview again once the first preview finished",
    )


def _timed_session_read(client: ServiceClient) -> float:
    started = monotonic()
    expect(client.request("GET", "/api/v1/session"), 200, "read session")
    return monotonic() - started


# Runs inside the API container as the API user, so it may signal the preview.
# It prints its own PID, then polls until a preview process exists, stops it,
# waits until the kernel reports it stopped (state T), and prints that PID. It
# exits when its standard input closes, when it is terminated, or after `HOLD`
# seconds, and on every exit it resumes the PID it recorded before stopping it.
# It exits with an error if no preview process appears within `WATCH` seconds.
_PREVIEW_PROCESS_HOLD = """
import os, select, signal, sys, time

MODULE = b"markweave.presentations.preview_process"
WATCH, HOLD = (float(value) for value in sys.argv[1:3])
held = None

def resume():
    if held is not None:
        try:
            os.kill(held, signal.SIGCONT)
        except ProcessLookupError:
            pass

def terminate(*_):
    resume()
    os._exit(1)

def released(timeout):
    # Any input or the end of input releases the hold.
    return bool(select.select([sys.stdin], [], [], timeout)[0])

def state(pid):
    with open(f"/proc/{pid}/stat", "rb") as stat:
        return stat.read().rsplit(b")", 1)[1].split()[0]

def preview_process():
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as command:
                if MODULE in command.read().split(b"\\0"):
                    return int(pid)
        except OSError:
            continue
    return None

for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(number, terminate)
try:
    print(os.getpid(), flush=True)
    deadline = time.monotonic() + WATCH
    while held is None:
        if time.monotonic() > deadline:
            raise SystemExit("no preview process appeared")
        if released(0.005):
            raise SystemExit("released before a preview process appeared")
        pid = preview_process()
        if pid is None:
            continue
        held = pid
        try:
            os.kill(pid, signal.SIGSTOP)
            stop_deadline = time.monotonic() + 10
            while state(pid) != b"T":
                if time.monotonic() > stop_deadline:
                    raise SystemExit(f"preview process {pid} did not stop")
                time.sleep(0.01)
        except (OSError, IndexError):
            # It ended, or its state was unreadable: resume it in case it is
            # still there, and look for the next one.
            resume()
            held = None
    print(held, flush=True)
    released(HOLD)
finally:
    resume()
"""


class _PreviewProcessHold:
    """Stop the next preview process inside the container until released."""

    _READY_SECONDS = 30
    _WATCH_SECONDS = 180
    _HOLD_SECONDS = 120
    _EXIT_SECONDS = 10
    _DRAIN_SECONDS = 2

    def __init__(self) -> None:
        self.errors = ""
        self._container = os.environ["MARKWEAVE_E2E_CONVERSION_CONTAINER"]
        self._pid: str | None = None
        self._lines: Queue[str | None] = Queue()
        self._error_lines: Queue[str | None] = Queue()
        self._process = subprocess.Popen(
            [
                "podman",
                "exec",
                "--interactive",
                self._container,
                "python",
                "-c",
                _PREVIEW_PROCESS_HOLD,
                str(self._WATCH_SECONDS),
                str(self._HOLD_SECONDS),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._watcher_pid: str | None = None
        for stream, lines in (
            (self._process.stdout, self._lines),
            (self._process.stderr, self._error_lines),
        ):
            Thread(target=_queue_lines, args=(stream, lines), daemon=True).start()

    def __enter__(self) -> Self:
        try:
            self._watcher_pid = self._lines.get(timeout=self._READY_SECONDS)
        except Empty:
            self._watcher_pid = None
        if self._watcher_pid is None or not self._watcher_pid.isdigit():
            self.release()
            raise AssertionError(
                "the preview process hold did not start: "
                f"{self._watcher_pid!r} {self.errors}"
            )
        return self

    def __exit__(self, *_: object) -> None:
        self.release()

    def stopped_pid(self) -> str | None:
        """Return the PID of the stopped preview process once there is one."""
        if self._pid is None:
            try:
                line = self._lines.get_nowait()
            except Empty:
                return None
            if line is not None:
                assert line.isdigit(), f"the preview process hold returned {line!r}"
                self._pid = line
        return self._pid

    def release(self) -> None:
        """Resume the stopped process, if any, and end the hold within bounds."""
        if self._process.returncode is not None:
            return
        assert self._process.stdin is not None
        try:
            self._process.stdin.close()
            self._process.wait(timeout=self._EXIT_SECONDS)
        except subprocess.TimeoutExpired:
            # Terminating the hold inside the container resumes its child.
            if self._watcher_pid is not None and self._watcher_pid.isdigit():
                subprocess.run(
                    [
                        "podman",
                        "exec",
                        self._container,
                        "python",
                        "-c",
                        "import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGTERM)",
                        self._watcher_pid,
                    ],
                    check=False,
                    capture_output=True,
                    timeout=30,
                )
            self._process.kill()
            self._process.wait(timeout=self._EXIT_SECONDS)
        self.errors = _drain(self._error_lines, self._DRAIN_SECONDS)


def _queue_lines(stream: IO[str] | None, lines: Queue[str | None]) -> None:
    assert stream is not None
    for line in stream:
        lines.put(line.strip())
    lines.put(None)


def _drain(lines: Queue[str | None], seconds: float) -> str:
    """Collect the lines a reader thread queued, waiting at most `seconds`."""
    collected = []
    deadline = monotonic() + seconds
    while (remaining := deadline - monotonic()) > 0:
        try:
            line = lines.get(timeout=remaining)
        except Empty:
            break
        if line is None:
            break
        collected.append(line)
    return "\n".join(collected)
