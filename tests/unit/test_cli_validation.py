"""Verify the validation command's blockquote budget boundaries."""

import json

import pytest

from markweave.cli.commands import validation as command
from markweave.cli.main import main
from markweave.conversion import markdown_blockquote, validation

pytestmark = pytest.mark.unit


def test_validate_shares_a_configured_budget_across_files_and_parses(
    mocker, monkeypatch
) -> None:
    monkeypatch.setenv("MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS", "512.0")
    monkeypatch.setenv("MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS", "5e0")
    mocker.patch.object(command, "_read_file", return_value=b"> A quotation.\n")
    parse = validation._MARKDOWN.parse
    budgets = []

    def observe_budget(*args, **kwargs):
        budget = markdown_blockquote._blockquote_time_budget.get()
        assert budget is not None
        assert budget.remaining == pytest.approx(5)
        assert markdown_blockquote.blockquote_max_line_visits.get() == 512
        budgets.append(budget)
        return parse(*args, **kwargs)

    mocker.patch.object(validation._MARKDOWN, "parse", side_effect=observe_budget)

    assert main(("validate", "first.md", "second.md")) == 0
    assert len(budgets) >= 2
    assert all(budget is budgets[0] for budget in budgets)
    assert markdown_blockquote._blockquote_time_budget.get() is None

    assert main(("validate", "third.md")) == 0
    assert budgets[-1] is not budgets[0]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS", "private-test-value"),
        ("MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS", "\uff15\uff11\uff12"),
        ("MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS", "private-test-value"),
        ("MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS", "nan"),
        ("MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS", "0"),
        ("MD_CONVERTER_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS", "512"),
    ],
)
def test_validate_rejects_invalid_blockquote_configuration(
    mocker, monkeypatch, capsys, name, value
) -> None:
    monkeypatch.setenv(name, value)
    read_file = mocker.patch.object(command, "_read_file")

    assert main(("--json", "validate", "example.md")) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "configuration_invalid"
    assert name in error["message"]
    assert value not in error["message"]
    read_file.assert_not_called()


def test_validate_rejects_conflicting_case_variants(monkeypatch, capsys) -> None:
    name = "MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS"
    monkeypatch.setenv(name, "5")
    monkeypatch.setenv(name.lower(), "6")

    assert main(("--json", "validate", "example.md")) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "configuration_invalid"
    assert name in error["message"]
