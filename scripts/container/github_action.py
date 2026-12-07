"""Run the composite action's local conversion step on a Linux runner."""

import glob
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from fnmatch import fnmatchcase
from itertools import takewhile
from pathlib import Path

ACTION_ROOT = Path(__file__).resolve().parents[2]
INPUT = Path("/work/input")
OUTPUT = "/work/output"
PODMAN = ("podman", "--remote=false")
ARTIFACT_PATH_FORBIDDEN = frozenset('"\\:<>|*?\r\n')
CLEANUP_ERRORS = (OSError, ValueError, subprocess.CalledProcessError)
MOUNT_PATH_DELIMITERS = ":\r\n"
GIT_POINTER_MAX_BYTES = 4096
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
    if any(character in value for character in MOUNT_PATH_DELIMITERS):
        raise ValueError("Container mount paths cannot contain colons or line breaks.")
    return value


def git_target(metadata: Path, mode: int) -> Path | None:
    """Resolve a Git metadata symlink or pointer without reading its target."""
    try:
        if stat.S_ISLNK(mode):
            return metadata.resolve(strict=True)
        if stat.S_ISREG(mode):
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(metadata, flags), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None
                line = stream.readline(GIT_POINTER_MAX_BYTES + 1)
            if line.startswith(b"gitdir:") and len(line) <= GIT_POINTER_MAX_BYTES:
                destination = line.removeprefix(b"gitdir:").strip()
                if destination:
                    return (metadata.parent / os.fsdecode(destination)).resolve(
                        strict=True
                    )
    except (OSError, RuntimeError, ValueError) as _error:
        return None
    return None


def add_mask(masks: dict[Path, bool], path: Path, *, directory: bool) -> None:
    """Use a mountable parent when Podman's mount syntax cannot represent a name."""
    while any(character in str(path) for character in MOUNT_PATH_DELIMITERS):
        path = path.parent
        directory = True
    if path.parts:
        masks[path] = directory or masks.get(path, False)
    else:
        print(
            "Warning: no mountable path below the document root for an input mask.",
            file=sys.stderr,
        )


def input_masks(workspace: Path, root: Path) -> dict[Path, bool]:
    """Find Git metadata and checkout-root credential files to shadow."""
    if ".git" in root.relative_to(workspace).parts:
        # A directory selected inside Git metadata must itself appear empty.
        return {Path(): True}
    masks: dict[Path, bool] = {}
    for path, directories, files in os.walk(root, followlinks=False):
        current = Path(path)
        if current == workspace:
            for name in files:
                if fnmatchcase(name, "gha-creds-*.json"):
                    credential = current / name
                    if not credential.is_symlink() and credential.is_file():
                        add_mask(masks, Path(name), directory=False)
        if ".git" in directories:
            directories.remove(".git")
        elif ".git" not in files:
            continue
        metadata = current / ".git"
        try:
            mode = metadata.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
            add_mask(masks, metadata.relative_to(root), directory=stat.S_ISDIR(mode))
        target = git_target(metadata, mode)
        if (
            target is not None
            and target != root
            and target.is_relative_to(root)
            and (target.is_dir() or target.is_file())
        ):
            add_mask(masks, target.relative_to(root), directory=target.is_dir())
    return {
        path: directory
        for path, directory in masks.items()
        if not any(masks.get(parent) for parent in path.parents)
    }


def input_mounts(root: Path, masks: dict[Path, bool]) -> list[str]:
    """Expose the input tree with approved paths covered by empty mounts."""
    mounts = [] if Path() in masks else ["--volume", f"{mount_path(root)}:{INPUT}:ro,Z"]
    for path, directory in sorted(masks.items()):
        target = mount_path(INPUT / path)
        if directory:
            mounts.extend(("--tmpfs", f"{target}:{EMPTY_TMPFS}"))
        else:
            mounts.extend(("--volume", f"/dev/null:{target}:ro"))
    return mounts


def podman_arguments(
    root: Path, output: Path, image: str, masks: dict[Path, bool]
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
        *input_mounts(root, masks),
        "--volume",
        f"{mount_path(output)}:{OUTPUT}:Z",
        image,
    ]


def require_complete_batch(stdout: str, masked_paths: set[Path]) -> None:
    report = json.loads(stdout)
    items = report.get("items") if isinstance(report, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or report.get("warnings")
        # T120 reports deliberately shadowed paths as skipped filesystems.
        or any(
            not isinstance(mount, dict)
            or Path(str(mount.get("path", ""))) not in masked_paths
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
    formats = os.environ["MARKWEAVE_ACTION_FORMATS"]
    if formats not in {"docx", "pdf", "docx,pdf", "pdf,docx"}:
        raise ValueError("Formats must be docx, pdf, or docx,pdf.")
    image = os.environ["MARKWEAVE_ACTION_IMAGE"]
    output = Path(tempfile.mkdtemp(prefix="markweave-", dir=os.environ["RUNNER_TEMP"]))
    try:
        if subprocess.run([*PODMAN, "image", "exists", image], check=False).returncode:  # noqa: S603
            subprocess.run([*PODMAN, "pull", image], check=True)  # noqa: S603
        workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
        root, source, batch = source_selection(
            workspace,
            os.environ["MARKWEAVE_ACTION_SOURCE_DIRECTORY"],
            os.environ["MARKWEAVE_ACTION_SOURCE"],
        )
        masks = input_masks(workspace, root)
        command = podman_arguments(root, output, image, masks)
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
            base = (
                source
                if (root / source).is_dir()
                else Path(
                    *takewhile(lambda part: not glob.has_magic(part), source.parts)
                )
            )
            require_complete_batch(
                conversion.stdout,
                {path.relative_to(base) for path in masks if path.is_relative_to(base)},
            )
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
