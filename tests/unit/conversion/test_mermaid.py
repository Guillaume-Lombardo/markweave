"""Unit tests for bounded local Mermaid preprocessing."""

from __future__ import annotations

import io
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, cast

import pytest
from PIL import Image

from markweave.conversion.archive import ApprovedResource
from markweave.conversion.citations import CitationInputs
from markweave.conversion.engine_launcher import isolated_engine_command
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.images import ImageLimits, NormalizedImage, normalize_image
from markweave.conversion.mermaid import (
    MermaidCliRenderer,
    MermaidConfig,
    MermaidLimits,
    MermaidPreprocessingConverter,
    contains_mermaid,
    render_mermaid,
)
from markweave.conversion.validation import ApprovedMarkdown
from markweave.jobs.policy import DiagramResourceBudget

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.unit

IMAGE_LIMITS = ImageLimits(100_000, 256, 256, 65_536, 1_000, 64)
LIMITS = MermaidLimits(4, 1_000, 3_000, 100_000, 300_000, 4, 4)
RAW_OUTPUT = b"untrusted-png-output"


def _png(width: int = 8, height: int = 6) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (width, height), "blue").save(output, format="PNG")
    return normalize_image(PurePosixPath("image.png"), output.getvalue(), IMAGE_LIMITS)


def _patch_normalization(mocker, png: bytes | None = None) -> bytes:
    normalized = png or _png()
    mocker.patch(
        "markweave.conversion.mermaid.normalize_conversion_image",
        return_value=NormalizedImage(normalized),
    )
    return normalized


def test_supported_fence_is_replaced_with_bounded_approved_png(mocker) -> None:
    png = _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    markdown = ApprovedMarkdown(
        "# Before\n\n```mermaid\nflowchart LR\nA-->B\n```\n\nAfter\n",
        citations=CitationInputs(b"[]", False, b"style"),
    )

    rendered = render_mermaid(markdown, renderer, LIMITS, IMAGE_LIMITS)

    assert "flowchart LR" not in rendered.text
    assert "# Before" in rendered.text
    assert "After" in rendered.text
    assert (
        "![Mermaid diagram 1](.md-converter-mermaid/0001.png){width=4px}"
    ) in rendered.text
    assert rendered.resources == (
        ApprovedResource(PurePosixPath(".md-converter-mermaid/0001.png"), png),
    )
    assert rendered.image_limits is IMAGE_LIMITS
    assert rendered.citations == markdown.citations
    renderer.render.assert_called_once_with("flowchart LR\nA-->B\n", 100_000)


def test_render_does_not_silently_normalize_already_approved_html(mocker) -> None:
    _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    markdown = ApprovedMarkdown("Line one<br>Line two\n\n```mermaid\nflowchart LR\n```")

    with pytest.raises(ConversionError, match="raw HTML"):
        render_mermaid(markdown, renderer, LIMITS, IMAGE_LIMITS)


def test_multiple_nested_fences_keep_container_prefixes_and_order(mocker) -> None:
    _patch_normalization(mocker, _png(2, 4))
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    markdown = ApprovedMarkdown(
        "> ```mermaid\n> flowchart LR\n> A-->B\n> ```\n\n"
        "- item\n\n  ~~~MERMAID\n  sequenceDiagram\n  A->>B: hello\n  ~~~\n",
        entrypoint=PurePosixPath("docs/readme.md"),
    )

    rendered = render_mermaid(markdown, renderer, LIMITS, IMAGE_LIMITS)

    assert "> ![Mermaid diagram 1]" in rendered.text
    assert "  ![Mermaid diagram 2]" in rendered.text
    assert [resource.path for resource in rendered.resources] == [
        PurePosixPath("docs/.md-converter-mermaid/0001.png"),
        PurePosixPath("docs/.md-converter-mermaid/0002.png"),
    ]
    assert renderer.render.call_count == 2


def test_preprocessor_applies_shared_diagram_budget_before_rendering(mocker) -> None:
    renderer = mocker.Mock()
    downstream = mocker.Mock()
    converter = MermaidPreprocessingConverter(
        downstream,
        renderer,
        LIMITS,
        IMAGE_LIMITS,
        DiagramResourceBudget(1),
    )

    with pytest.raises(ConversionError, match="configured Mermaid limits"):
        converter.convert(
            ApprovedMarkdown(
                "```mermaid\nflowchart LR\n```\n```mermaid\nflowchart RL\n```"
            ),
            b"reference",
        )

    renderer.render.assert_not_called()
    downstream.convert.assert_not_called()


def test_preprocessor_propagates_worker_deadline_to_renderer_and_engine(mocker) -> None:
    _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    downstream = mocker.Mock()
    downstream.convert.return_value = b"docx"
    converter = MermaidPreprocessingConverter(
        downstream,
        renderer,
        LIMITS,
        IMAGE_LIMITS,
    )

    result = converter.convert(
        ApprovedMarkdown("```mermaid\nflowchart LR\n```"),
        b"reference",
        deadline_monotonic=42.0,
    )

    assert result == b"docx"
    renderer.render.assert_called_once_with(
        "flowchart LR\n",
        LIMITS.max_output_bytes,
        deadline_monotonic=42.0,
        cancellation_requested=None,
    )
    downstream.convert.assert_called_once_with(
        mocker.ANY,
        b"reference",
        deadline_monotonic=42.0,
        cancellation_requested=None,
        warnings=None,
    )


def test_document_height_is_the_only_attribute_for_portrait_scaling(mocker) -> None:
    _patch_normalization(mocker, _png(4, 8))
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT

    rendered = render_mermaid(
        ApprovedMarkdown("```mermaid\nflowchart TD\nA-->B\n```"),
        renderer,
        LIMITS,
        IMAGE_LIMITS,
    )

    assert "{height=4px}" in rendered.text
    assert "width=" not in rendered.text


@pytest.mark.parametrize(
    "markdown",
    [
        "```python\nprint('mermaid')\n```",
        "` ```mermaid `",
        "```mermaid extra\nflowchart LR\n```",
        "---\nvalue: '```mermaid'\n---\n# Safe",
    ],
)
def test_non_supported_mermaid_spellings_are_unchanged(mocker, markdown: str) -> None:
    renderer = mocker.Mock()
    approved = ApprovedMarkdown(markdown)
    assert render_mermaid(approved, renderer, LIMITS) is approved
    assert contains_mermaid(markdown) is False
    renderer.render.assert_not_called()


def test_mermaid_presence_requires_explicit_image_limits(mocker) -> None:
    with pytest.raises(ConversionError) as captured:
        render_mermaid(
            ApprovedMarkdown("```mermaid\nflowchart LR\n```"),
            mocker.Mock(),
            LIMITS,
        )
    assert captured.value.code is ConversionErrorCode.MERMAID_UNAVAILABLE
    assert str(captured.value) == "Mermaid rendering is unavailable."


@pytest.mark.parametrize(
    "limits",
    [
        MermaidLimits(1, 8, 100, 100, 100, 10, 10),
        MermaidLimits(2, 100, 8, 100, 100, 10, 10),
    ],
)
def test_source_limits_fail_before_renderer(mocker, limits: MermaidLimits) -> None:
    renderer = mocker.Mock()
    markdown = ApprovedMarkdown(
        "```mermaid\nflowchart LR\n```\n```mermaid\nflowchart RL\n```"
    )
    with pytest.raises(ConversionError, match="configured Mermaid limits"):
        render_mermaid(markdown, renderer, limits, IMAGE_LIMITS)
    renderer.render.assert_not_called()


def test_empty_mermaid_fence_warns_and_skips_renderer(mocker) -> None:
    renderer = mocker.Mock()
    warnings: list[str] = []
    markdown = ApprovedMarkdown("```mermaid\n%% only a comment\n```")
    rendered = render_mermaid(markdown, renderer, LIMITS, warnings=warnings)
    assert not rendered.text.strip()
    assert not contains_mermaid(markdown.text)
    assert warnings == ["[mermaid_empty at 1:1] Skipped empty Mermaid diagram 1."]
    renderer.render.assert_not_called()


@pytest.mark.parametrize(
    ("prefix", "sanitized", "category"),
    [
        ('%%{init: {"securityLevel": "loose"}}%%\n', "", "mermaid_directive"),
        ("%% { initialize: { theme: 'dark' } } %%\n", "", "mermaid_directive"),
        ("\u00a0---\n", "", None),
        ("\ufeff", "", None),
        (
            "\ufeff---\ntitle: Diagram\nconfig:\n  htmlLabels: true\n---\n",
            '---\ntitle: "Diagram"\n---\n',
            "mermaid_metadata",
        ),
        (
            "\ufeff ---\ntitle: Diagram\nconfig:\n  htmlLabels: true\n\ufeff ---\n",
            '---\ntitle: "Diagram"\n---\n',
            "mermaid_metadata",
        ),
        (
            "  ---\ntitle: |-\n  Diagram\n  ---\n",
            '---\ntitle: "Diagram"\n---\n',
            None,
        ),
        (
            "\u00a0---\u00a0\n\u00a0title: Diagram\n\u00a0config:\n\u00a0  securityLevel: loose\n\u00a0---\u00a0\n",
            '---\ntitle: "Diagram"\n---\n',
            "mermaid_metadata",
        ),
        (
            "---\ntitle: Diagram\nconfig:\n  securityLevel: loose\n---\n",
            '---\ntitle: "Diagram"\n---\n',
            "mermaid_metadata",
        ),
    ],
)
def test_configuration_is_stripped_before_renderer(mocker, prefix, sanitized, category):
    renderer = mocker.Mock()
    renderer.render.return_value = _png()
    warnings: list[str] = []
    render_mermaid(
        ApprovedMarkdown(f"```mermaid\n{prefix}flowchart LR\nA-->B\n```"),
        renderer,
        LIMITS,
        IMAGE_LIMITS,
        warnings=warnings,
    )
    renderer.render.assert_called_once_with(
        sanitized + "flowchart LR\nA-->B\n", LIMITS.max_output_bytes
    )
    if category is None:
        assert not warnings
    else:
        assert warnings[0].startswith(f"[{category} at 1:1]")


@pytest.mark.parametrize(
    ("source", "expected_position"),
    [
        ("%%{init:", "3:3"),
        ("---\nconfig: [", "4:1"),
        ("---\nconfig: [\n---", "6:1"),
        ("---\n---\n---\n---", "3:3"),
    ],
)
def test_malformed_mermaid_configuration_is_located(mocker, source, expected_position):
    renderer = mocker.Mock()
    with pytest.raises(
        ConversionError,
        match=rf"\[mermaid_syntax at {expected_position}\] Mermaid diagram 1",
    ):
        render_mermaid(
            ApprovedMarkdown(f"# Intro\n\n  ```mermaid\n  {source}\n  ```"),
            renderer,
            LIMITS,
            IMAGE_LIMITS,
        )
    renderer.render.assert_not_called()


def test_oversize_mermaid_obeys_resize_reject_and_hard_decode_policies(mocker):
    renderer = mocker.Mock()
    renderer.render.return_value = _png(80, 40)
    source = ApprovedMarkdown("```mermaid\nflowchart LR\n```")
    image_limits = replace(IMAGE_LIMITS, max_width_pixels=20, max_decode_pixels=4_000)
    warnings: list[str] = []
    rendered = render_mermaid(source, renderer, LIMITS, image_limits, warnings=warnings)
    with Image.open(io.BytesIO(rendered.resources[0].content)) as image:
        assert image.size == (20, 10)
    assert warnings == [
        "[mermaid_resize at 1:1] Resized Mermaid diagram 1 to 20 x 10 pixels to fit configured limits."
    ]
    policies: list[tuple[ImageLimits, Literal["resize", "reject"]]] = [
        (image_limits, "reject"),
        (replace(image_limits, max_decode_pixels=3_000), "resize"),
    ]
    for limits, policy in policies:
        with pytest.raises(ConversionError, match=r"\[invalid_mermaid_output at 1:1\]"):
            render_mermaid(source, renderer, LIMITS, limits, raster_policy=policy)


def test_renderer_failure_names_original_second_diagram_position(mocker):
    renderer = mocker.Mock()
    renderer.render.side_effect = ConversionError(
        ConversionErrorCode.MERMAID_FAILURE, "Rendering failed."
    )
    with pytest.raises(
        ConversionError, match=r"\[mermaid_failure at 7:3\] Mermaid diagram 2"
    ):
        render_mermaid(
            ApprovedMarkdown(
                "```mermaid\n```\n\n> ```mermaid\n> private\n> ```",
                source_lines=(2, 3, 5, 7, 8, 9),
            ),
            renderer,
            LIMITS,
            IMAGE_LIMITS,
        )


def test_generated_resource_collision_fails_before_renderer(mocker) -> None:
    png = _png()
    markdown = ApprovedMarkdown(
        "```mermaid\nflowchart LR\n```",
        resources=(
            ApprovedResource(PurePosixPath(".MD-CONVERTER-MERMAID/0001.PNG"), png),
        ),
        image_limits=IMAGE_LIMITS,
    )
    renderer = mocker.Mock()
    with pytest.raises(ConversionError, match="package is invalid"):
        render_mermaid(markdown, renderer, LIMITS)
    renderer.render.assert_not_called()


@pytest.mark.parametrize(
    "resource_path",
    [
        PurePosixPath(".md-converter-mermaid/0002.png"),
        PurePosixPath(".md-converter-mermaid/0001.png/child.png"),
    ],
)
def test_all_generated_paths_and_prefixes_are_validated_before_renderer(
    mocker, resource_path: PurePosixPath
) -> None:
    markdown = ApprovedMarkdown(
        "```mermaid\nflowchart LR\n```\n```mermaid\nflowchart RL\n```",
        resources=(ApprovedResource(resource_path, _png()),),
        image_limits=IMAGE_LIMITS,
    )
    renderer = mocker.Mock()

    with pytest.raises(ConversionError, match="package is invalid"):
        render_mermaid(markdown, renderer, LIMITS)

    renderer.render.assert_not_called()


@pytest.mark.parametrize("output", [b"", b"x" * 100_001])
def test_invalid_renderer_output_is_content_free(mocker, output: bytes) -> None:
    renderer = mocker.Mock()
    renderer.render.return_value = output
    source = "secret diagram"
    with pytest.raises(ConversionError) as captured:
        render_mermaid(
            ApprovedMarkdown(f"```mermaid\n{source}\n```"),
            renderer,
            LIMITS,
            IMAGE_LIMITS,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT
    assert source not in str(captured.value)


def test_normalization_failure_is_mapped_to_mermaid_output_error(mocker) -> None:
    mocker.patch(
        "markweave.conversion.mermaid.normalize_conversion_image",
        side_effect=ConversionError(ConversionErrorCode.VALIDATION, "image detail"),
    )
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    with pytest.raises(ConversionError) as captured:
        render_mermaid(
            ApprovedMarkdown("```mermaid\nflowchart LR\n```"),
            renderer,
            LIMITS,
            IMAGE_LIMITS,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT
    assert "image detail" not in str(captured.value)


def test_normalized_output_must_stay_within_per_diagram_limit(mocker) -> None:
    mocker.patch(
        "markweave.conversion.mermaid.normalize_conversion_image",
        return_value=NormalizedImage(b"x" * 101),
    )
    renderer = mocker.Mock()
    renderer.render.return_value = b"raw"
    limits = MermaidLimits(1, 100, 100, 100, 200, 10, 10)

    with pytest.raises(ConversionError) as captured:
        render_mermaid(
            ApprovedMarkdown("```mermaid\nflowchart LR\n```"),
            renderer,
            limits,
            IMAGE_LIMITS,
        )

    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT


def test_total_raw_output_limit_is_enforced(mocker) -> None:
    _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = b"123456"
    limits = MermaidLimits(2, 100, 200, 100_000, 10, 10, 10)
    with pytest.raises(ConversionError, match="configured Mermaid limits"):
        render_mermaid(
            ApprovedMarkdown(
                "```mermaid\nflowchart LR\n```\n```mermaid\nflowchart RL\n```"
            ),
            renderer,
            limits,
            IMAGE_LIMITS,
        )


def test_total_normalized_output_limit_is_enforced(mocker) -> None:
    png = _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = b"raw"
    limits = MermaidLimits(2, 100, 200, len(png), len(png), 10, 10)

    with pytest.raises(ConversionError, match="configured Mermaid limits"):
        render_mermaid(
            ApprovedMarkdown(
                "```mermaid\nflowchart LR\n```\n```mermaid\nflowchart RL\n```"
            ),
            renderer,
            limits,
            IMAGE_LIMITS,
        )


def test_preprocessing_converter_delegates_only_rendered_markdown(mocker) -> None:
    _patch_normalization(mocker)
    renderer = mocker.Mock()
    renderer.render.return_value = RAW_OUTPUT
    converter = mocker.Mock()
    converter.convert.return_value = b"docx"
    wrapper = MermaidPreprocessingConverter(converter, renderer, LIMITS, IMAGE_LIMITS)
    source = ApprovedMarkdown("```mermaid\nflowchart LR\n```")

    assert wrapper.convert(source, b"reference") == b"docx"
    delegated, reference = converter.convert.call_args.args
    assert "flowchart LR" not in delegated.text
    assert reference == b"reference"


@pytest.mark.parametrize(
    "values",
    [
        (0, 1, 1, 1, 1, 1, 1),
        (1, True, 1, 1, 1, 1, 1),
        (1, 1, -1, 1, 1, 1, 1),
        (1, 1, 1, 1, 1, 0, 1),
    ],
)
def test_mermaid_limits_require_positive_integers(
    values: tuple[int, int, int, int, int, int, int],
) -> None:
    with pytest.raises(ValueError, match="positive integers"):
        MermaidLimits(*values)


def _config(tmp_path: Path) -> MermaidConfig:
    return MermaidConfig("mmdc", "/usr/bin/chrome", 5.0, 0.5, 800, 600, tmp_path)


@pytest.mark.parametrize(
    "config",
    [
        ("", "chrome", 1.0, 1.0, 1, 1),
        ("mmdc", "", 1.0, 1.0, 1, 1),
        ("mmdc", "chrome", 0.0, 1.0, 1, 1),
        ("mmdc", "chrome", 1.0, float("inf"), 1, 1),
        ("mmdc", "chrome", 1.0, 1.0, True, 1),
        ("mmdc", "chrome", 1.0, 1.0, 1, 0),
    ],
)
def test_mermaid_config_rejects_invalid_values(
    config: tuple[str, str, float, float, int, int],
) -> None:
    with pytest.raises(ValueError):
        MermaidConfig(*config)


def test_mermaid_config_rejects_missing_workspace(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="workspace root"):
        MermaidConfig("mmdc", "chrome", 1.0, 1.0, 1, 1, tmp_path / "missing")


@pytest.mark.parametrize(
    ("width", "height", "size"),
    [(800, 600, "600"), (480, 960, "480"), (500, 500, "500")],
)
def test_cli_uses_fixed_arguments_environment_and_private_workspace(
    tmp_path: Path, mocker, width: int, height: int, size: str
) -> None:
    process = mocker.Mock()
    process.pid = 2345
    process.wait.return_value = 0
    workspaces: list[Path] = []

    def start(arguments, **options):
        workspace = options["cwd"]
        workspaces.append(workspace)
        assert arguments == isolated_engine_command(
            [
                "mmdc",
                "--quiet",
                "--puppeteerConfigFile",
                str(workspace / "puppeteer.json"),
                "--configFile",
                str(workspace / "mermaid.json"),
                "--input",
                str(workspace / "diagram.mmd"),
                "--output",
                str(workspace / "diagram.png"),
                "--outputFormat",
                "png",
                "--backgroundColor",
                "transparent",
                "--size",
                size,
                "--scale",
                "1",
            ]
        )
        assert "--no-sandbox" not in arguments
        assert options["shell"] is False
        assert options["start_new_session"] is True
        assert options["close_fds"] is True
        assert options["stdin"] is subprocess.DEVNULL
        assert options["stdout"] is subprocess.DEVNULL
        assert options["stderr"] is subprocess.DEVNULL
        environment = options["env"]
        assert environment["PATH"] == "/fixed/path"
        assert environment["PUPPETEER_SKIP_DOWNLOAD"] == "true"
        assert environment["PUPPETEER_EXECUTABLE_PATH"] == "/usr/bin/chrome"
        assert "SECRET" not in environment
        assert json.loads((workspace / "puppeteer.json").read_text()) == {
            "executablePath": "/usr/bin/chrome",
            "headless": "shell",
            "pipe": True,
        }
        assert json.loads((workspace / "mermaid.json").read_text()) == {
            "securityLevel": "strict",
            "secure": [
                "secure",
                "securityLevel",
                "startOnLoad",
                "maxTextSize",
                "suppressErrorRendering",
                "maxEdges",
                "theme",
                "fontFamily",
                "altFontFamily",
                "themeCSS",
                "themeVariables",
                "htmlLabels",
                "dompurifyConfig",
                "look",
                "layout",
                "elk",
            ],
            "theme": "default",
            "fontFamily": "Liberation Sans",
        }
        assert (workspace / "diagram.mmd").read_text() == "flowchart LR"
        (workspace / "diagram.png").write_bytes(RAW_OUTPUT)
        return process

    popen = mocker.patch(
        "markweave.conversion.mermaid.subprocess.Popen", side_effect=start
    )
    killpg = mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )
    renderer = MermaidCliRenderer(
        MermaidConfig("mmdc", "/usr/bin/chrome", 5.0, 0.5, width, height, tmp_path),
        {"PATH": "/fixed/path", "SECRET": "not-allowed"},
    )
    assert renderer.render("flowchart LR", 100_000) == RAW_OUTPUT
    assert popen.call_count == 1
    killpg.assert_called_once_with(2345, 15)
    assert len(workspaces) == 1
    assert not workspaces[0].exists()
    assert list(tmp_path.iterdir()) == []


def test_cli_maps_unavailable_and_nonzero_failures(tmp_path: Path, mocker) -> None:
    popen = mocker.patch("markweave.conversion.mermaid.subprocess.Popen")
    popen.side_effect = OSError
    with pytest.raises(ConversionError) as unavailable:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)
    assert unavailable.value.code is ConversionErrorCode.MERMAID_UNAVAILABLE
    assert "secret" not in str(unavailable.value)

    process = mocker.Mock()
    process.pid = 4321
    process.wait.return_value = 2
    popen.side_effect = None
    popen.return_value = process
    killpg = mocker.patch("markweave.conversion.mermaid.os.killpg")
    with pytest.raises(ConversionError) as failed:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)
    assert failed.value.code is ConversionErrorCode.MERMAID_FAILURE
    assert "secret" not in str(failed.value)
    assert [call.args for call in killpg.call_args_list] == [
        (4321, 15),
        (4321, 0),
        (4321, 9),
    ]


def test_cli_timeout_terminates_then_kills_process_group(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock()
    process.pid = 1234
    process.wait.side_effect = [
        subprocess.TimeoutExpired("mmdc", 5),
        subprocess.TimeoutExpired("mmdc", 0.5),
        0,
    ]
    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", return_value=process)
    killpg = mocker.patch("markweave.conversion.mermaid.os.killpg")

    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)

    assert captured.value.code is ConversionErrorCode.MERMAID_TIMEOUT
    assert [call.args for call in killpg.call_args_list] == [(1234, 15), (1234, 9)]
    assert process.wait.call_count == 3


def test_active_cancellation_terminates_mermaid_process_group(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock(pid=1234)
    process.wait.side_effect = [subprocess.TimeoutExpired("mmdc", 0.1), 0]
    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", return_value=process)
    killpg = mocker.patch("markweave.conversion.mermaid.os.killpg")
    cancelled = mocker.Mock(side_effect=(False, True))

    with pytest.raises(ConversionError, match="interrupted") as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render(
            "secret", 100_000, cancellation_requested=cancelled
        )

    assert captured.value.code is ConversionErrorCode.MERMAID_FAILURE
    assert [call.args for call in killpg.call_args_list] == [
        (1234, 15),
        (1234, 15),
        (1234, 0),
        (1234, 9),
    ]
    assert process.wait.call_count == 2


@pytest.mark.parametrize("probe_failure", [False, True])
def test_cancellable_cli_wait_handles_expired_deadline_and_probe_failure(
    tmp_path: Path, mocker, probe_failure: bool
) -> None:
    process = mocker.Mock(pid=1234)
    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", return_value=process)
    mocker.patch("markweave.conversion.mermaid.time.monotonic", return_value=10.0)
    killpg = mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )
    probe = (
        mocker.Mock(side_effect=RuntimeError("probe failed"))
        if probe_failure
        else mocker.Mock(return_value=False)
    )

    expected = RuntimeError if probe_failure else ConversionError
    with pytest.raises(expected):
        MermaidCliRenderer(_config(tmp_path), {}).render(
            "secret",
            100_000,
            deadline_monotonic=9.0,
            cancellation_requested=probe,
        )
    killpg.assert_called_once_with(1234, 15)


def test_worker_deadline_caps_mermaid_engine_timeout(tmp_path: Path, mocker) -> None:
    process = mocker.Mock(pid=1234)
    process.wait.return_value = 0

    def start(_arguments, **options):
        (options["cwd"] / "diagram.png").write_bytes(RAW_OUTPUT)
        return process

    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", side_effect=start)
    mocker.patch("markweave.conversion.mermaid.time.monotonic", return_value=20.0)
    mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )

    assert (
        MermaidCliRenderer(_config(tmp_path), {}).render(
            "flowchart LR",
            100_000,
            deadline_monotonic=21.5,
        )
        == RAW_OUTPUT
    )
    process.wait.assert_called_once_with(timeout=1.5)


def _produce_no_output(_working_directory: Path) -> None:
    return None


def _produce_symlink_output(working_directory: Path) -> None:
    (working_directory / "diagram.png").symlink_to("/dev/null")


@pytest.mark.parametrize(
    ("pid", "produce_output"),
    [(3456, _produce_no_output), (4567, _produce_symlink_output)],
    ids=["missing", "symlink"],
)
def test_cli_missing_or_symlink_output_is_invalid(
    tmp_path: Path, mocker, pid: int, produce_output: Callable[[Path], None]
) -> None:
    process = mocker.Mock()
    process.pid = pid
    process.wait.return_value = 0
    mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )

    def launch(_arguments, **options):
        produce_output(options["cwd"])
        return process

    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", side_effect=launch)
    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)
    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT


def test_cli_fifo_output_is_rejected_without_blocking(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.pid = 4789
    process.wait.return_value = 0
    mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )

    def fifo(_arguments, **options):
        os.mkfifo(options["cwd"] / "diagram.png")
        return process

    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", side_effect=fifo)
    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)
    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT


def test_cli_output_read_is_bounded(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.pid = 5678
    process.wait.return_value = 0
    mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )

    def oversized(_arguments, **options):
        (options["cwd"] / "diagram.png").write_bytes(b"123456")
        return process

    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", side_effect=oversized)
    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 5)
    assert captured.value.code is ConversionErrorCode.INVALID_MERMAID_OUTPUT


def test_cli_requires_positive_output_limit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="output limit"):
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 0)


def test_cli_process_disappearance_during_timeout_is_safe(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock()
    process.pid = 1234
    process.wait.side_effect = subprocess.TimeoutExpired("mmdc", 5)
    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", return_value=process)
    mocker.patch(
        "markweave.conversion.mermaid.os.killpg", side_effect=ProcessLookupError
    )
    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)
    assert captured.value.code is ConversionErrorCode.MERMAID_TIMEOUT


def test_cli_final_wait_after_sigkill_is_bounded(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.pid = 6789
    process.wait.side_effect = [
        subprocess.TimeoutExpired("mmdc", 5),
        subprocess.TimeoutExpired("mmdc", 0.5),
        subprocess.TimeoutExpired("mmdc", 0.5),
    ]
    mocker.patch("markweave.conversion.mermaid.subprocess.Popen", return_value=process)
    killpg = mocker.patch("markweave.conversion.mermaid.os.killpg")

    with pytest.raises(ConversionError) as captured:
        MermaidCliRenderer(_config(tmp_path), {}).render("secret", 100_000)

    assert captured.value.code is ConversionErrorCode.MERMAID_TIMEOUT
    assert [call.args for call in killpg.call_args_list] == [(6789, 15), (6789, 9)]
    assert process.wait.call_count == 3


def test_config_runtime_type_checks_do_not_accept_float_as_integer() -> None:
    with pytest.raises(ValueError, match="viewport"):
        MermaidConfig("mmdc", "chrome", 1, 1, cast("int", 1.0), 1)
