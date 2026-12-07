"""Run the composite action's local conversion step on a Linux runner."""

import glob
import json
import os
import shutil
import stat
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
GIT_MASK_DEPTH = 2
# Ask Podman to shadow the directory without copying its existing contents.
EMPTY_TMPFS = "ro,nosuid,nodev,noexec,size=64k,notmpcopyup"


def relative_path(value: str) -> Path:
    path = Path(value)
    if (
        not value
        or not value.isprintable()
        or path.is_absolute()
        or ".." in path.parts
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
    if not root.is_dir():
        raise ValueError("The source directory must be a real checkout directory.")
    relative_source = relative_path(source)
    selected = checked_path(root, relative_source)
    if selected.is_dir():
        return root, relative_source, True
    if selected.is_file():
        return root, relative_source, False
    if glob.has_magic(relative_source.as_posix()):
        return root, relative_source, True
    raise ValueError("The source must be a regular file, a directory, or a glob.")


def mount_path(path: Path) -> str:
    value = str(path)
    if any(character in value for character in ":\r\n"):
        raise ValueError("Container mount paths cannot contain colons or line breaks.")
    return value


def input_mounts(workspace: Path, root: Path) -> list[str]:
    """Expose the input tree with Git metadata covered by empty mounts."""
    if ".git" in root.relative_to(workspace).parts:
        # A directory selected inside Git metadata must itself appear empty.
        return ["--tmpfs", f"{INPUT}:{EMPTY_TMPFS}"]
    mounts = ["--volume", f"{mount_path(root)}:{INPUT}:ro,Z"]
    for path, directories, _ in os.walk(root, followlinks=False):
        relative = Path(path).relative_to(root)
        directories[:] = (
            []
            if len(relative.parts) == GIT_MASK_DEPTH
            else [name for name in directories if name != ".git"]
        )
        try:
            mode = (Path(path) / ".git").lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(mode):
            target = mount_path(INPUT / relative / ".git")
            mounts.extend(("--tmpfs", f"{target}:{EMPTY_TMPFS}"))
        elif stat.S_ISREG(mode):
            target = mount_path(INPUT / relative / ".git")
            mounts.extend(("--volume", f"/dev/null:{target}:ro"))
    return mounts


def podman_arguments(
    workspace: Path, root: Path, output: Path, image: str
) -> list[str]:
    if os.getuid() == 0:
        raise ValueError(
            "Run the Markweave action as a non-root user with rootless Podman."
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
        "--cpus=2",
        "--pids-limit=256",
        "--shm-size=256m",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",  # noqa: S108 - container-only tmpfs
        "--tmpfs",
        "/work:rw,nosuid,nodev,size=256m,mode=0770",
        "--env-file",
        str(ACTION_ROOT / "examples/local-conversion.env"),
        *input_mounts(workspace, root),
        "--volume",
        f"{mount_path(output)}:{OUTPUT}:Z",
        image,
    ]


def require_complete_batch(stdout: str) -> None:
    report = json.loads(stdout)
    items = report.get("items") if isinstance(report, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or report.get("warnings")
        # T120 reports the empty .git tmpfs mounts as skipped filesystems.
        or any(
            not isinstance(mount, dict)
            or Path(str(mount.get("path", ""))).name != ".git"
            for mount in report.get("skipped_mounts", ())
        )
        or any(
            not isinstance(item, dict) or item.get("status") != "succeeded"
            for item in items
        )
    ):
        raise ValueError("The batch did not convert every selected document.")


def check_artifact_filenames(output: Path) -> None:
    for path in output.rglob("*"):
        if ARTIFACT_PATH_FORBIDDEN.intersection(path.name):
            raise ValueError(
                "An output filename contains characters unsupported by GitHub artifacts."
            )


def run() -> None:
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
    root, source, batch = source_selection(
        workspace,
        os.environ["MARKWEAVE_ACTION_SOURCE_DIRECTORY"],
        os.environ["MARKWEAVE_ACTION_SOURCE"],
    )
    formats = os.environ["MARKWEAVE_ACTION_FORMATS"]
    if formats not in {"docx", "pdf", "docx,pdf", "pdf,docx"}:
        raise ValueError("Formats must be docx, pdf, or docx,pdf.")
    image = os.environ["MARKWEAVE_ACTION_IMAGE"]
    output = Path(tempfile.mkdtemp(prefix="markweave-", dir=os.environ["RUNNER_TEMP"]))
    try:
        command = podman_arguments(workspace, root, output, image)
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
