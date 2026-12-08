"""The E2E scanner rejects only the explicit opt-in test marker, within bounds."""

import importlib
import signal
import struct
import threading
from typing import Any

import pytest

SCANNER = importlib.import_module("scripts.container.fake-clamav")


class MemorySocket:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.response = b""

    def recv(self, size: int) -> bytes:
        chunk, self.payload = self.payload[:size], self.payload[size:]
        return chunk

    def sendall(self, payload: bytes) -> None:
        self.response += payload


@pytest.mark.unit
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("split", [1, 17, 67])
def test_scanner_marker_across_stream_chunks_is_opt_in(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, split: int
) -> None:
    monkeypatch.setenv("MARKWEAVE_TEST_CLAMAV_REJECT_EICAR", str(enabled).lower())
    source = SCANNER.EICAR_TEST_MARKER
    chunks = (source[:split], source[split:])
    request: Any = MemorySocket(
        b"zINSTREAM\0"
        + b"".join(struct.pack("!I", len(chunk)) + chunk for chunk in chunks)
        + b"\0\0\0\0"
    )
    SCANNER.Handler(request, ("127.0.0.1", 1), None)
    expected = b"stream: Eicar-Test-Signature FOUND\0" if enabled else b"stream: OK\0"
    assert request.response == expected


class OffsetSocket(MemorySocket):
    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.offset = 0

    def recv(self, size: int) -> bytes:
        chunk = self.payload[self.offset : self.offset + size]
        self.offset += len(chunk)
        return chunk


@pytest.mark.unit
def test_scanner_accepts_the_largest_admitted_e2e_upload() -> None:
    # E2E admits a confirmed upload of four times the 1 MB standard limit,
    # plus multipart overhead, and previews must reach the API's scanner.
    chunk = b"x" * 65_536
    chunk_count = 4_100_000 // len(chunk) + 1
    request: Any = OffsetSocket(
        b"zINSTREAM\0"
        + (struct.pack("!I", len(chunk)) + chunk) * chunk_count
        + b"\0\0\0\0"
    )
    SCANNER.Handler(request, ("127.0.0.1", 1), None)
    assert request.response == b"stream: OK\0"


@pytest.mark.unit
def test_scanner_still_bounds_payload_before_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MARKWEAVE_TEST_CLAMAV_REJECT_EICAR", "true")
    request: Any = MemorySocket(
        b"zINSTREAM\0" + struct.pack("!I", SCANNER.MAX_STREAM_BYTES + 1)
    )
    SCANNER.Handler(request, ("127.0.0.1", 1), None)
    assert request.response == b""


@pytest.mark.unit
def test_scanner_stops_serving_on_sigterm(mocker: Any) -> None:
    registered = mocker.patch.object(SCANNER.signal, "signal")
    stopped = threading.Event()
    server = mocker.Mock(shutdown=mocker.Mock(side_effect=stopped.set))

    SCANNER.stop_on_sigterm(server)

    (signum, handler), _ = registered.call_args
    assert signum == signal.SIGTERM
    handler(signal.SIGTERM, None)
    assert stopped.wait(timeout=2)
    server.shutdown.assert_called_once_with()
