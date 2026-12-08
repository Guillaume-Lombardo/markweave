"""Verify durable forward lease hand-back across a final-image SIGTERM."""

import argparse
import subprocess
from pathlib import Path
from time import monotonic, sleep

from tests.e2e.service_workflow import (
    ServiceClient,
    long_mermaid_source,
    submit_conversion,
    wait_for_job,
    wait_for_running_job,
)

_RECEIPT = """\
import sys
from sqlalchemy import select
from markweave.config import Settings, StorageProfile
from markweave.persistence.schema import ConversionJobRow as Job
from markweave.persistence.sql import managed_database_engine, standalone_database_url

settings = Settings.load()
url = (
    standalone_database_url(settings.standalone_data_directory)
    if settings.storage_profile is StorageProfile.STANDALONE
    else settings.distributed_database_url.get_secret_value()
)
with managed_database_engine(url) as engine, engine.connect() as database:
    receipt = database.execute(
        select(Job.attempt, Job.lease_releases, Job.lease_token, Job.step)
        .where(Job.id == sys.argv[1])
    ).one()
assert receipt == (2, 1, None, "complete"), receipt
"""


def _wait_for_engine(evidence: Path) -> None:
    deadline = monotonic() + 30
    while monotonic() < deadline:
        if (evidence / "active.pid").is_file():
            return
        sleep(0.1)
    raise RuntimeError(
        "The leased conversion did not enter the gated Mermaid invocation"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("interrupt", "verify"))
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--state-file", type=Path, required=True)
    parser.add_argument("--engine-evidence", type=Path)
    args = parser.parse_args()
    if args.phase == "interrupt" and args.engine_evidence is None:
        parser.error("--engine-evidence is required before interrupting the worker")
    client = ServiceClient(args.base_url)
    client.login("e2e-admin", "e2e-admin-password")

    if args.phase == "interrupt":
        _, location = submit_conversion(client, None, "docx", long_mermaid_source(1))
        running = wait_for_running_job(client, location)
        assert running["attempt"] == 1
        args.state_file.write_text(running["id"], encoding="ascii")
        _wait_for_engine(args.engine_evidence)
        subprocess.run(
            ["podman", "kill", "--signal", "TERM", args.container],
            check=True,
            timeout=15,
        )
        subprocess.run(["podman", "wait", args.container], check=True, timeout=15)
        assert (args.engine_evidence / "terminated").is_file()
    else:
        identifier = args.state_file.read_text(encoding="ascii")
        terminal = wait_for_job(client, f"/api/v1/conversions/{identifier}")
        assert terminal["state"] in {"succeeded", "expired"}, terminal["state"]
        # Cleanup keeps the terminal step and attempt counters after expiry.
        subprocess.run(
            ["podman", "exec", args.container, "python", "-c", _RECEIPT, identifier],
            check=True,
            timeout=30,
        )


if __name__ == "__main__":
    main()
