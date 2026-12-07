"""Exercise the action runner and validation command against the final image."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.container import github_action


def convert_to_artifact_directory(runner_temp: Path, output: Path, source: str) -> None:
    os.environ["MARKWEAVE_ACTION_SOURCE"] = source

    subprocess.run(["/usr/bin/python3", str(Path(github_action.__file__))], check=True)

    artifact = Path(output.read_text().removeprefix("directory=").strip())
    assert artifact.parent == runner_temp
    expected_stems = (
        {"report"} if source.endswith("/report.md") else {"report", "appendix"}
    )
    assert {
        path.name for path in artifact.iterdir() if not path.name.startswith(".")
    } == {
        f"{stem}.{suffix}"
        for stem in expected_stems
        for suffix in ("docx", "pdf", "traceability.json")
    }
    with ZipFile(artifact / "report.docx") as archive:
        assert b"A CI report" in archive.read("word/document.xml")
    assert (artifact / "report.pdf").read_bytes().startswith(b"%PDF-")


def check_pptx(docs: Path, runner_temp: Path, output: Path) -> None:
    """Build editable presentations, then fail closed on rejected input (D22)."""
    os.environ["MARKWEAVE_ACTION_FORMATS"] = "pptx"
    (docs / "slides").mkdir()
    (docs / "slides/deck.md").write_text(
        "## First slide\n\nVisible text\n\n::: notes\nSpeaker note\n:::\n"
    )
    (docs / "slides/second.md").write_text("# Second deck\n\n- Bullet\n")
    os.environ["MARKWEAVE_ACTION_SOURCE"] = "slides"
    subprocess.run(["/usr/bin/python3", str(Path(github_action.__file__))], check=True)
    artifact = Path(output.read_text().removeprefix("directory=").strip())
    assert artifact.parent == runner_temp
    assert {
        path.name for path in artifact.iterdir() if not path.name.startswith(".")
    } == {
        f"{stem}.{suffix}"
        for stem in ("deck", "second")
        for suffix in ("pptx", "traceability.json")
    }
    with ZipFile(artifact / "deck.pptx") as archive:
        assert b"Visible text" in archive.read("ppt/slides/slide1.xml")
        assert b"Speaker note" in archive.read("ppt/notesSlides/notesSlide1.xml")
    manifest = json.loads((artifact / "deck.traceability.json").read_bytes())
    assert [item["format"] for item in manifest["outputs"]] == ["pptx"]
    assert manifest["engines_pinned"] is True
    output.unlink()

    (docs / "slides/rejected.md").write_text("# Deck\n\n<script>x</script>\n")
    with TemporaryDirectory(dir=runner_temp.parent) as failure_dir:
        os.environ["RUNNER_TEMP"] = failure_dir
        try:
            github_action.run()
        except subprocess.CalledProcessError as error:
            assert error.returncode == 1
        else:
            raise AssertionError("A rejected presentation unexpectedly succeeded.")
        assert not output.exists()
        assert not list(Path(failure_dir).iterdir())
    os.environ["RUNNER_TEMP"] = str(runner_temp)
    os.environ["MARKWEAVE_ACTION_FORMATS"] = "docx,pdf"


def check_batch_failure(docs: Path, runner_temp: Path, output: Path) -> None:
    (docs / "nested/bad.md").write_text("![Missing](missing.png)\n")
    os.environ["MARKWEAVE_ACTION_SOURCE"] = "nested/*.md"

    try:
        github_action.run()
    except subprocess.CalledProcessError as error:
        assert error.returncode == 1
    else:
        raise AssertionError("Invalid batch unexpectedly succeeded.")

    assert not output.exists()
    assert not list(runner_temp.iterdir())


def check_batch_with_skipped_file(docs: Path, runner_temp: Path, output: Path) -> None:
    (docs / "nested/bad.md").unlink()
    (docs / "nested/link.md").symlink_to("report.md")
    os.environ["MARKWEAVE_ACTION_SOURCE"] = "nested/*.md"

    try:
        github_action.run()
    except ValueError as error:
        assert "did not convert every selected document" in str(error)
    else:
        raise AssertionError("Batch with a skipped file unexpectedly succeeded.")

    assert not output.exists()
    assert not list(runner_temp.iterdir())


def check_validation(docs: Path, runner_temp: Path, image: str) -> None:
    (docs / "good.md").write_text("# A CI report\n\n![Image](missing.png)\n")
    (docs / "bad.md").write_text("<script>active content</script>\n")
    masks = github_action.input_masks(docs.parent, docs)
    command = github_action.podman_arguments(docs, runner_temp, image, masks)
    for name in ("good.md", "bad.md"):
        result = subprocess.run(
            [*command, "--json", "validate", "--", str(github_action.INPUT / name)],
            check=False,
            capture_output=True,
            text=True,
        )
        if name == "good.md":
            assert result.returncode == 0, result.stderr
            assert len(json.loads(result.stdout)["files"]) == 1
        else:
            assert result.returncode == 1, result
            assert "html_active_markup" in json.loads(result.stderr)["error"]["message"]
    assert not list(runner_temp.iterdir())


def check_git_masks(workspace: Path, runner_temp: Path, image: str) -> None:
    directories = (
        ".git",
        "tree/nested/deeper/.git",
        "pointer-data",
        "link-data",
        "file-link-data",
        "docs/nested/name:with-colon/.git",
        "docs/nested/line\nbreak/.git",
        'docs/nested/comma,quote"/.git',
    )
    for metadata in directories:
        directory = workspace / metadata
        directory.mkdir(parents=True)
        (directory / "config").write_text("test repository metadata\n")
    (workspace / "docs/nested/.git").write_text("gitdir: ../../pointer-data\n")
    (workspace / "linked-checkout").mkdir()
    (workspace / "linked-checkout/.git").symlink_to(
        "../link-data", target_is_directory=True
    )
    (workspace / "linked-pointer").mkdir()
    (workspace / "git-pointers").mkdir()
    (workspace / "git-pointers/pointer").write_text("gitdir: ../file-link-data\n")
    (workspace / "linked-pointer/.git").symlink_to("../git-pointers/pointer")
    special_pointer = workspace / 'docs/nested/pointer,"line\nbreak/.git'
    special_pointer.parent.mkdir()
    special_pointer.write_text("gitdir: /example\n")
    (workspace / "gha-creds-test.json").write_text("test credential marker\n")
    masks = github_action.input_masks(workspace, workspace)
    command = github_action.podman_arguments(workspace, runner_temp, image, masks)
    subprocess.run(
        [
            *command[:-1],
            "--entrypoint",
            "/bin/sh",
            image,
            "-ec",
            f"""
            for path in {shlex.join((*directories, "linked-checkout/.git"))}; do
              test -d "/work/input/$path"
              test ! -e "/work/input/$path/config"
              test ! -w "/work/input/$path"
            done
            test -c /work/input/docs/nested/.git
            test ! -s /work/input/docs/nested/.git
            test -c {shlex.quote(str(github_action.INPUT / special_pointer.relative_to(workspace)))}
            test -c /work/input/linked-pointer/.git
            test ! -s /work/input/linked-pointer/.git
            test -c /work/input/gha-creds-test.json
            test ! -s /work/input/gha-creds-test.json
            test -f /work/input/docs/nested/report.md
            """,
        ],
        check=True,
    )


def verify(image: str) -> None:
    with TemporaryDirectory(prefix="markweave-action-e2e-") as temporary:
        workspace = Path(temporary)
        docs = workspace / "docs"
        runner_temp = workspace / "runner"
        runner_temp.mkdir()
        (docs / "nested").mkdir(parents=True)
        (docs / "nested/report.md").write_text("# A CI report\n")
        (docs / "nested/appendix.md").write_text("# Appendix\n")
        (docs / "other").mkdir()
        (docs / "other/excluded.md").write_text("# Outside the selection\n")
        (docs / "nested/linked-directory").symlink_to(
            "../other", target_is_directory=True
        )
        output = workspace / "github-output"
        os.environ.update(
            GITHUB_WORKSPACE=str(workspace),
            RUNNER_TEMP=str(runner_temp),
            GITHUB_OUTPUT=str(output),
            MARKWEAVE_ACTION_SOURCE_DIRECTORY=".",
            MARKWEAVE_ACTION_FORMATS="docx,pdf",
            MARKWEAVE_ACTION_IMAGE=image,
        )
        check_git_masks(workspace, runner_temp, image)
        convert_to_artifact_directory(runner_temp, output, "docs/nested/report.md")
        output.unlink()
        os.environ["MARKWEAVE_ACTION_SOURCE_DIRECTORY"] = "docs"
        (docs / "nested/embedded/.git").mkdir(parents=True)
        (docs / "nested/embedded/.git/excluded.md").write_text("# Git metadata\n")
        (docs / "nested/git-target").mkdir()
        (docs / "nested/git-target/excluded.md").write_text("# Git metadata target\n")
        (docs / "nested/worktree").mkdir()
        (docs / "nested/worktree/.git").write_text("gitdir: ../git-target\n")
        convert_to_artifact_directory(runner_temp, output, "nested/*.md")
        output.unlink()
        convert_to_artifact_directory(runner_temp, output, "nested")
        output.unlink()
        check_pptx(docs, runner_temp, output)
        with TemporaryDirectory(dir=workspace) as failure_dir:
            os.environ["RUNNER_TEMP"] = failure_dir
            check_batch_failure(docs, Path(failure_dir), output)
            check_batch_with_skipped_file(docs, Path(failure_dir), output)
            check_validation(docs, Path(failure_dir), image)


if __name__ == "__main__":
    verify(sys.argv[1])
