"""Run the composite action's local conversion step on a Linux runner."""

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ACTION_ROOT = Path(__file__).resolve().parents[2]
INPUT = Path("/work/input")
OUTPUT = "/work/output"
PODMAN = ("podman", "--remote=false")
ARTIFACT_PATH_FORBIDDEN = frozenset('"\\:<>|*?\r\n')
CLEANUP_ERRORS = (OSError, ValueError, subprocess.CalledProcessError)


def relative_path(value: str) -> Path:
    path = Path(value)
    if (
        not value
        or not value.isprintable()
        or path.is_absolute()
        or any(part in {"..", ".git"} for part in path.parts)
        or "\\" in value
        or ":" in value
    ):
        raise ValueError("Source paths must be relative and stay in the document tree.")
    return path


def checked_path(root: Path, relative: Path) -> Path:
    """Reject symlinks, including literal path components with glob characters."""
    for part in relative.parts:
        root /= part
        if root.is_symlink():
            raise ValueError("Symbolic links cannot be used in source paths.")
    return root


def source_selection(
    workspace: Path, directory: str, source: str
) -> tuple[Path, Path, bool]:
    relative_root = relative_path(directory)
    root = checked_path(workspace, relative_root)
    if not relative_root.parts or not root.is_dir():
        raise ValueError("The source directory must be a real checkout subdirectory.")
    relative_source = relative_path(source)
    selected = checked_path(root, relative_source)
    if selected.is_dir():
        return root, relative_source, True
    if selected.is_file():
        return root, relative_source, False
    if glob.has_magic(relative_source.as_posix()):
        return root, relative_source, True
    raise ValueError("The source must be a regular file, a directory, or a glob.")


def podman_arguments(root: Path, output: Path, image: str) -> list[str]:
    if os.getuid() == 0:
        raise ValueError(
            "Run the Markweave action as a non-root user with rootless Podman."
        )
    for path in (root, output):
        if any(character in str(path) for character in ":\r\n"):
            raise ValueError(
                "Container mount paths cannot contain colons or line breaks."
            )
    return [
        *PODMAN,
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--userns=keep-id",
        "--user",
        f"{os.getuid()}:0",
        "--read-only",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        f"--security-opt=seccomp={ACTION_ROOT / 'toolchain/document-engines/chrome-seccomp.json'}",
        "--memory=1g",
        "--pids-limit=256",
        "--shm-size=256m",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",  # noqa: S108 - container-only tmpfs
        "--tmpfs",
        "/work:rw,nosuid,nodev,size=256m,mode=0770",
        "--env-file",
        str(ACTION_ROOT / "examples/local-conversion.env"),
        "--volume",
        f"{root}:{INPUT}:ro,Z",
        "--volume",
        f"{output}:{OUTPUT}:Z",
        image,
    ]


def require_complete_batch(stdout: str) -> None:
    report = json.loads(stdout)
    items = report.get("items") if isinstance(report, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or report.get("warnings")
        or report.get("skipped_mounts")
        or any(
            not isinstance(item, dict) or item.get("status") != "succeeded"
            for item in items
        )
    ):
        raise ValueError("The batch did not convert every selected document.")


def check_artifact_filenames(output: Path) -> None:
    for path in output.iterdir():
        if ARTIFACT_PATH_FORBIDDEN.intersection(path.name):
            raise ValueError(
                "An output filename contains characters unsupported by GitHub artifacts."
            )


def run() -> None:
    root, source, batch = source_selection(
        Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True),
        os.environ["MARKWEAVE_ACTION_SOURCE_DIRECTORY"],
        os.environ["MARKWEAVE_ACTION_SOURCE"],
    )
    formats = os.environ["MARKWEAVE_ACTION_FORMATS"]
    if formats not in {"docx", "pdf", "docx,pdf", "pdf,docx"}:
        raise ValueError("Formats must be docx, pdf, or docx,pdf.")
    image = os.environ["MARKWEAVE_ACTION_IMAGE"]
    output = Path(tempfile.mkdtemp(prefix="markweave-", dir=os.environ["RUNNER_TEMP"]))
    try:
        command = podman_arguments(root, output, image)
        if subprocess.run([*PODMAN, "image", "exists", image], check=False).returncode:  # noqa: S603
            subprocess.run([*PODMAN, "pull", image], check=True)  # noqa: S603
        options = ["--local", "--to", formats, "--require-pinned", "-o", OUTPUT]
        if batch:
            help_text = subprocess.check_output(  # noqa: S603
                [*command, "convert", "--help"], text=True
            )
            if "--batch" not in help_text:
                raise ValueError(
                    "The pinned image supports single files. Batch requires a newer published image."
                )
            options.append("--batch")
        conversion = subprocess.run(  # noqa: S603
            [
                *command,
                "--json",
                "--non-interactive",
                "convert",
                str(INPUT / source),
                *options,
            ],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        sys.stdout.write(conversion.stdout)
        conversion.check_returncode()
        if batch:
            require_complete_batch(conversion.stdout)
        check_artifact_filenames(output)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            stream.write(f"directory={output}\n")
    except CLEANUP_ERRORS:
        shutil.rmtree(output)
        raise


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    except subprocess.CalledProcessError as error:
        sys.exit(f"Markweave's Podman command exited with status {error.returncode}.")
