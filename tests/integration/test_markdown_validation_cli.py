"""Exercise the installed validation CLI with Markdown files and no engines."""

import json

import pytest

from markweave.cli.main import main

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]


@pytest.fixture
def validate(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        code = main(("--json", "validate", *args))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return invoke


def test_validate_supported_markdown_without_reading_assets(tmp_path, validate):
    first = tmp_path / "--report.markdown"
    first.write_text(
        "---\ntitle: Report\n---\n\n# Heading {#heading}\n\n"
        "| A | B |\n|---|---|\n| a | b |\n\n"
        "![An image](assets/missing.png)\n\n[Mail](mailto:user@example.com)\n",
        encoding="utf-16",
    )
    second = tmp_path / "second.mkd"
    second.write_text(
        "# Report\n\nAn image ![diagram](https://example.com/image.png).\n"
    )
    code, stdout, stderr = validate("--", first.name, second.name)
    assert code == 0, stderr
    assert stderr == ""
    first_result, second_result = json.loads(stdout)["files"]
    assert first_result == {"path": first.name, "warnings": []}
    assert second_result["path"] == second.name
    assert "remote_image_omitted" in second_result["warnings"][0]
    assert set(tmp_path.iterdir()) == {first, second}


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("report.md", b"<script>alert(1)</script>\n", "validation"),
        ("report.md", b"---\ntitle: [bad\n---\n", "yaml_front_matter"),
        ("report.md", b"![Image](../outside.png)\n", "markdown_image"),
        ("report.md", b"![Image](archive.zip)\n", "markdown_image"),
        ("report.md", b"\xff", "markdown_encoding"),
        ("report.zip", b"# Report\n", "source_type_invalid"),
        ("report.md", b"", "source_empty"),
        ("report.md", b"a" * 1_000_001, "source_too_large"),
    ],
)
def test_reject_invalid_sources(tmp_path, validate, name, content, code):
    source = tmp_path / name
    source.write_bytes(content)
    status, stdout, stderr = validate("--", source.name)
    assert status == 1, stderr
    assert stdout == ""
    error = json.loads(stderr)["error"]
    assert error["code"] == code
    assert source.name in error["message"]


def test_strict_promotes_warnings_to_errors(tmp_path, validate):
    source = tmp_path / "report.md"
    source.write_text("![Image](https://example.com/img.png)\n")

    status, _, stderr = validate("--strict", "--", source.name)

    assert status == 1
    assert json.loads(stderr)["error"]["code"] == "remote_image_omitted"


def test_symlink_is_rejected(tmp_path, validate):
    source = tmp_path / "file.md"
    source.write_text("# Report\n")
    link = tmp_path / "link.md"
    link.symlink_to(source)

    status, _, stderr = validate("--", link.name)

    assert status == 1
    assert json.loads(stderr)["error"]["code"] == "source_unsafe"


def test_reports_all_invalid_files_in_input_order(tmp_path, validate, capsys):
    (tmp_path / "first.md").write_bytes(b"\xff")
    (tmp_path / "valid.md").write_text("# A valid document\n")
    (tmp_path / "second.md").write_text("![Image](../assets/image.png)\n")
    sources = ("first.md", "valid.md", "second.md")

    status, stdout, stderr = validate("--", *sources)

    assert status == 1
    assert not stdout
    first, second = json.loads(stderr)["errors"]
    assert first["code"] == "markdown_encoding"
    assert second["code"] == "markdown_image"
    assert "first.md" in first["message"]
    assert "second.md" in second["message"]

    assert main(("validate", "--", *sources)) == 1
    capture = capsys.readouterr()
    assert not capture.out
    assert capture.err.splitlines() == [
        f"error: {first['message']}",
        f"error: {second['message']}",
    ]
