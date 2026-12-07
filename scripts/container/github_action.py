"""Run the composite action's local conversion step on a Linux runner."""

import csv
import glob
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from fnmatch import fnmatchcase
from io import StringIO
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
ACTION_FORMATS = frozenset({"docx", "pdf", "pptx"})
LOCAL_FORMATS_HELP = "Comma-separated local outputs:"
# Ask Podman to shadow the directory without copying its existing contents.
EMPTY_TMPFS = ("ro", "nosuid", "nodev", "noexec", "tmpfs-size=64k", "notmpcopyup")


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


def git_target(
    metadata: Path, mode: int, *, relative_to: Path | None = None
) -> Path | None:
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
                    return (
                        (relative_to or metadata.parent) / os.fsdecode(destination)
                    ).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as _error:
        return None
    return None


def git_targets(metadata: Path, mode: int, root: Path) -> Iterator[Path]:
    target = git_target(metadata, mode)
    if target is None or target == root or not target.is_relative_to(root):
        return
    yield target
    if stat.S_ISLNK(mode) and target.is_file():
        # Git resolves relative gitdir paths against the original .git entry.
        linked = git_target(target, stat.S_IFREG, relative_to=metadata.parent)
        if linked is not None and linked != root and linked.is_relative_to(root):
            yield linked


def is_utf8_path(path: Path) -> bool:
    try:
        str(path).encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def add_mask(
    masks: dict[Path, bool],
    path: Path,
    *,
    directory: bool,
    source: Path,
    indirect: bool = False,
) -> None:
    """Fall back for paths Podman cannot preserve, without shadowing the selection."""
    original = path
    # Podman's CSV parser also normalizes CRLF inside a quoted destination.
    while not is_utf8_path(path) or "\r\n" in str(path):
        path = path.parent
        directory = True
    if path != original:
        if source.is_relative_to(path) or path.is_relative_to(source):
            print(
                f"Warning: left {str(original)!r} unmasked because its mountable "
                f"parent {str(path)!r} overlaps the selected source.",
                file=sys.stderr,
            )
            return
        if path not in masks:
            print(
                f"Warning: masked {str(path)!r} as the nearest mountable parent "
                f"of {str(original)!r}.",
                file=sys.stderr,
            )
    elif indirect and ".git" not in path.parts and path not in masks:
        print(f"Warning: hidden Git metadata target {str(path)!r}.", file=sys.stderr)
    masks[path] = directory or masks.get(path, False)


def input_masks(workspace: Path, root: Path, source: Path = Path()) -> dict[Path, bool]:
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
                        add_mask(masks, Path(name), directory=False, source=source)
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
            add_mask(
                masks,
                metadata.relative_to(root),
                directory=stat.S_ISDIR(mode),
                source=source,
            )
        for target in git_targets(metadata, mode, root):
            if target.is_dir() or target.is_file():
                add_mask(
                    masks,
                    target.relative_to(root),
                    directory=target.is_dir(),
                    source=source,
                    indirect=True,
                )
    return {
        path: directory
        for path, directory in masks.items()
        if not any(masks.get(parent) for parent in path.parents)
    }


def input_mounts(root: Path, masks: dict[Path, bool]) -> list[str]:
    """Expose the input tree with approved paths covered by empty mounts."""
    mounts = [] if Path() in masks else ["--volume", f"{mount_path(root)}:{INPUT}:ro,Z"]
    for path, directory in sorted(masks.items()):
        options = (
            ("type=tmpfs", *EMPTY_TMPFS)
            if directory
            else ("type=bind", "src=/dev/null", "ro")
        )
        specification = StringIO()
        csv.writer(specification).writerow((*options, f"destination={INPUT / path}"))
        mounts.extend(("--mount", specification.getvalue().removesuffix("\r\n")))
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


def output_formats(value: str) -> str:
    """Accept each supported format once, in any order."""
    selected = value.split(",")
    if len(set(selected)) != len(selected) or not set(selected) <= ACTION_FORMATS:
        raise ValueError(
            "Formats must be a comma-separated list of docx, pdf, and pptx, "
            "each at most once."
        )
    return value


def local_formats(help_text: str) -> str:
    """Return the image's documented local ``--to`` formats, if any."""
    normalized = " ".join(help_text.split())
    _, marker, formats = normalized.partition(LOCAL_FORMATS_HELP)
    return formats.partition("(default")[0] if marker else ""


def check_image_capabilities(help_text: str, *, batch: bool, pptx: bool) -> None:
    if batch and "--batch" not in help_text:
        raise ValueError(
            "The pinned image supports single files. Batch requires a newer published image."
        )
    formats = {value.strip() for value in local_formats(help_text).split(",")}
    if pptx and "pptx" not in formats:
        raise ValueError(
            "The pinned image does not convert PPTX locally. PPTX requires a newer "
            "published image."
        )


def check_artifact_filenames(output: Path) -> None:
    for path in output.rglob("*"):
        if ARTIFACT_PATH_FORBIDDEN.intersection(path.name):
            raise ValueError(
                "An output filename contains characters unsupported by GitHub artifacts."
            )


def run() -> None:
    formats = output_formats(os.environ["MARKWEAVE_ACTION_FORMATS"])
    pptx = "pptx" in formats.split(",")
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
        base = (
            Path(*takewhile(lambda part: not glob.has_magic(part), source.parts))
            if batch and not (root / source).is_dir()
            else source
        )
        masks = input_masks(workspace, root, base)
        command = podman_arguments(root, output, image, masks)
        options = ["--local", "--to", formats, "--require-pinned", "-o", OUTPUT]
        if batch or pptx:
            help_text = subprocess.check_output(  # noqa: S603
                [*command, "convert", "--help"], text=True
            )
            check_image_capabilities(help_text, batch=batch, pptx=pptx)
        if batch:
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
