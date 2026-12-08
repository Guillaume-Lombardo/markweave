"""Hold the real attempt runner behind a content-free integration barrier."""

from importlib import import_module
from pathlib import Path
from time import sleep

_RELEASE = Path("/work/test.release")


def publish_test_response(kind: str) -> None:
    """Publish a fixture response synchronously while the main runner is held."""

    worker = import_module("markweave.reversions.attempt_worker")
    limits = worker.channel_limits_from_environment()
    request = worker.wait_for_request(limits)
    if kind == "invalid":
        marker = Path("/work/test.invalid-state")
        marker.write_bytes(b"invalid completion marker\n")
        marker.replace("/work/response.state")
    elif kind in {"success", "missing-metadata"}:
        worker.write_response(worker.convert_request(request), limits)
        if kind == "missing-metadata":
            Path("/work/response.json").unlink()
    else:
        raise ValueError("Unexpected response fixture")


if __name__ == "__main__":
    while not _RELEASE.is_file():
        sleep(0.01)
    import_module("markweave.reversions.attempt_worker").main()
