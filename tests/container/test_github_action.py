"""Check action wiring and input confinement before the final-image smoke test."""

import ast
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.container import github_action
from scripts.release.public_alignment import parse_compose_identity

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


def test_action_runner_uses_supported_system_python_syntax():
    script = Path(github_action.__file__).read_text()
    ast.parse(script, feature_version=(3, 12))


def test_action_uploads_only_its_generated_directory_from_the_adopted_image():
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    convert, upload = action["runs"]["steps"]
    compose = parse_compose_identity((ROOT / "compose.yaml").read_text())
    assert convert["env"]["MARKWEAVE_ACTION_IMAGE"].endswith(
        f":{compose.version}@{compose.digest}"
    )
    assert "inputs." not in convert["run"]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert len(upload["uses"].split("@", 1)[1]) == 40
    assert upload["with"]["path"] == "${{ steps.convert.outputs.directory }}/"
    assert upload["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize(
    ("source", "batch"), [("my report.md", False), (".", True), ("**/*.md", True)]
)
def test_select_source(tmp_path, source, batch):
    docs = tmp_path / "the docs"
    docs.mkdir()
    (docs / "my report.md").touch()

    assert github_action.source_selection(tmp_path, "the docs", source) == (
        docs,
        Path(source),
        batch,
    )


@pytest.mark.parametrize("source", ["../*.md", "/etc/*.md", "dir/../x.md", "a\nb.md"])
def test_reject_escaping_inputs(tmp_path, source):
    (tmp_path / "docs").mkdir()
    with pytest.raises(ValueError, match="stay in the document tree"):
        github_action.source_selection(tmp_path, "docs", source)


def test_root_can_be_selected_and_git_paths_are_not_rejected_by_name(tmp_path):
    metadata = tmp_path / ".git"
    metadata.mkdir()
    (metadata / "report.md").touch()

    assert github_action.source_selection(tmp_path, ".", ".git/report.md") == (
        tmp_path,
        Path(".git/report.md"),
        False,
    )
    assert github_action.input_mounts(
        metadata, github_action.input_masks(tmp_path, metadata)
    ) == [
        "--tmpfs",
        f"/work/input:{github_action.EMPTY_TMPFS}",
    ]


def test_input_mounts_mask_root_and_nested_git_metadata(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "module").mkdir()
    (tmp_path / "module/.git").write_text("gitdir: /example")
    (tmp_path / "tree/nested/.git").mkdir(parents=True)
    (tmp_path / "tree/nested/deeper/.git").mkdir(parents=True)
    (tmp_path / "linked").symlink_to(tmp_path / "tree", target_is_directory=True)

    mounts = github_action.input_mounts(
        tmp_path, github_action.input_masks(tmp_path, tmp_path)
    )

    assert mounts[:2] == ["--volume", f"{tmp_path}:/work/input:ro,Z"]
    assert set(zip(mounts[2::2], mounts[3::2], strict=True)) == {
        ("--tmpfs", f"/work/input/.git:{github_action.EMPTY_TMPFS}"),
        ("--volume", "/dev/null:/work/input/module/.git:ro"),
        ("--tmpfs", f"/work/input/tree/nested/.git:{github_action.EMPTY_TMPFS}"),
        ("--tmpfs", f"/work/input/tree/nested/deeper/.git:{github_action.EMPTY_TMPFS}"),
    }


def test_git_pointer_at_checkout_root_is_masked(tmp_path):
    (tmp_path / ".git").write_text("gitdir: /example")

    assert github_action.input_mounts(
        tmp_path, github_action.input_masks(tmp_path, tmp_path)
    )[2:] == [
        "--volume",
        "/dev/null:/work/input/.git:ro",
    ]


@pytest.mark.parametrize("kind", ["symlink", "pointer"])
def test_internal_git_target_is_masked(tmp_path, kind):
    (tmp_path / "module").mkdir()
    (tmp_path / "metadata/cache").mkdir(parents=True)
    metadata = tmp_path / "module/.git"
    if kind == "symlink":
        metadata.symlink_to("../metadata/cache", target_is_directory=True)
    else:
        metadata.write_text("gitdir: ../metadata/cache\n")

    masks = github_action.input_masks(tmp_path, tmp_path)

    expected = {Path("metadata/cache"): True}
    if kind == "pointer":
        expected[Path("module/.git")] = False
    assert masks == expected


def test_git_target_already_under_a_mask_is_not_mounted_twice(tmp_path):
    (tmp_path / ".git/modules/project").mkdir(parents=True)
    (tmp_path / "module").mkdir()
    (tmp_path / "module/.git").write_text("gitdir: ../.git/modules/project\n")

    assert github_action.input_masks(tmp_path, tmp_path) == {
        Path(".git"): True,
        Path("module/.git"): False,
    }


@pytest.mark.parametrize("target", ["../outside", "missing"])
def test_outside_and_unresolved_git_targets_are_left_alone(tmp_path, target):
    root = tmp_path / "source"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    (root / ".git").symlink_to(target, target_is_directory=True)
    (root / "nested").mkdir()
    (root / "nested/.git").write_text(f"gitdir: {root / target}\n")

    assert github_action.input_masks(root, root) == {Path("nested/.git"): False}


def test_only_workspace_root_auth_files_are_masked(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/gha-creds-nested.json").touch()
    (tmp_path / "gha-creds-test.json").touch()
    (tmp_path / "credentials.json").touch()

    masks = github_action.input_masks(tmp_path, tmp_path)

    assert github_action.input_mounts(tmp_path, masks)[2:] == [
        "--volume",
        "/dev/null:/work/input/gha-creds-test.json:ro",
    ]
    assert github_action.input_masks(tmp_path, tmp_path / "docs") == {}


@pytest.mark.parametrize("name", ["unmountable:here", "line\nbreak"])
def test_masks_nearest_ancestor_of_unmountable_git_path(tmp_path, name):
    (tmp_path / "safe" / name / ".git").mkdir(parents=True)

    assert github_action.input_masks(tmp_path, tmp_path) == {Path("safe"): True}


def test_warns_when_no_mountable_ancestor_exists_below_root(tmp_path, capsys):
    (tmp_path / "unmountable:here/.git").mkdir(parents=True)

    assert github_action.input_masks(tmp_path, tmp_path) == {}
    assert "no mountable path below the document root" in capsys.readouterr().err


def test_reject_symlinks_in_literal_and_glob_paths(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    link = docs / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    (docs / "*").symlink_to(tmp_path, target_is_directory=True)

    for source in ("link", "link/*.md", "*/*.md"):
        with pytest.raises(ValueError, match="Symbolic links"):
            github_action.source_selection(tmp_path, "docs", source)


@pytest.mark.parametrize("image_present", [True, False])
def test_pin_without_batch_support_fails_before_conversion(
    tmp_path, monkeypatch, mocker, image_present
):
    (tmp_path / "docs").mkdir()
    output = tmp_path / "github-output"
    for key, value in {
        "GITHUB_WORKSPACE": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "MARKWEAVE_ACTION_SOURCE_DIRECTORY": "docs",
        "MARKWEAVE_ACTION_SOURCE": "**/*.md",
        "MARKWEAVE_ACTION_FORMATS": "docx",
        "MARKWEAVE_ACTION_IMAGE": "test-image",
    }.items():
        monkeypatch.setenv(key, value)
    mocker.patch.object(github_action.os, "getuid", return_value=1000)

    def run_image_command(command, *, check):
        if check:
            assert command == ["podman", "--remote=false", "pull", "test-image"]
            (tmp_path / "docs/.git").mkdir()
        return subprocess.CompletedProcess(
            command, int(not check and not image_present)
        )

    run = mocker.patch.object(
        github_action.subprocess, "run", side_effect=run_image_command
    )
    help_text = mocker.patch.object(
        github_action.subprocess, "check_output", return_value="--local"
    )

    with pytest.raises(ValueError, match="Batch requires a newer published image"):
        github_action.run()

    run.assert_any_call(
        ["podman", "--remote=false", "image", "exists", "test-image"], check=False
    )
    assert run.call_count == (1 if image_present else 2)
    for argument in (
        "--remote=false",
        "--network=none",
        "--pull=never",
        "--read-only",
        "--cap-drop=all",
        "--cpus=2",
    ):
        assert argument in help_text.call_args.args[0]
    if not image_present:
        assert (
            f"/work/input/.git:{github_action.EMPTY_TMPFS}"
            in help_text.call_args.args[0]
        )
    assert not output.exists()
    assert not list(tmp_path.glob("markweave-*"))


@pytest.mark.parametrize(
    "report",
    [
        {"items": []},
        {"items": [{"status": "succeeded"}, {"status": "skipped"}]},
        {"items": [{"status": "succeeded"}], "warnings": [{"path": "link.md"}]},
        {"items": [{"status": "succeeded"}], "skipped_mounts": [{"path": "mounted"}]},
    ],
)
def test_incomplete_batch_is_rejected(report):
    with pytest.raises(ValueError, match="did not convert every selected document"):
        github_action.require_complete_batch(json.dumps(report), set())


def test_batch_accepts_deliberately_empty_git_mounts():
    github_action.require_complete_batch(
        json.dumps(
            {
                "items": [{"status": "succeeded"}],
                "skipped_mounts": [
                    {"path": ".git"},
                    {"path": "nested/.git"},
                    {"path": "masked-target"},
                ],
            }
        ),
        {Path(".git"), Path("nested/.git"), Path("masked-target")},
    )


@pytest.mark.parametrize("name", ['Report "final".docx', "appendix\\part.docx"])
def test_output_filename_must_be_uploadable(tmp_path, name):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / name).touch()
    with pytest.raises(ValueError, match="unsupported by GitHub artifacts"):
        github_action.check_artifact_filenames(tmp_path)
