"""Runtime assembly for template activation validation."""

from __future__ import annotations

import os
from collections.abc import Callable

from markweave.config import Settings
from markweave.conversion.local_settings import LocalConversionSettings
from markweave.templates.engines import (
    TemplateActivationContext,
    TemplateEngineConfig,
    validate_csl_for_activation,
    validate_template_for_activation,
)
from markweave.templates.validation import (
    APPROVED_FONT_POLICY,
    TemplateFontDeclaration,
    TemplateLimits,
    ValidatedTemplate,
)


def template_limits(settings: Settings | LocalConversionSettings) -> TemplateLimits:
    """Project the configured template bounds shared by service and local mode."""
    return TemplateLimits(
        settings.template_max_archive_bytes,
        settings.template_max_entries,
        settings.template_max_member_bytes,
        settings.template_max_total_bytes,
        settings.template_max_compression_ratio,
        settings.template_max_xml_elements,
        settings.template_max_xml_depth,
        settings.template_max_xml_attributes,
        settings.template_max_declared_fonts,
        settings.template_max_font_name_characters,
    )


def _activation_context(settings: Settings) -> TemplateActivationContext:
    return TemplateActivationContext(
        limits=template_limits(settings),
        policy=APPROVED_FONT_POLICY,
        engines=TemplateEngineConfig(
            pandoc_executable=settings.template_pandoc_executable,
            libreoffice_executable=settings.template_libreoffice_executable,
            timeout_seconds=settings.template_engine_timeout_seconds,
            termination_grace_seconds=settings.template_engine_termination_grace_seconds,
            workspace_root=settings.template_engine_workspace_root,
        ),
        host_environment=os.environ,
    )


def build_template_validator(
    settings: Settings,
) -> Callable[[bytes, TemplateFontDeclaration], ValidatedTemplate]:
    """Build static, Pandoc, and LibreOffice validation with caller-set bounds."""
    context = _activation_context(settings)

    def validate(
        content: bytes, declaration: TemplateFontDeclaration
    ) -> ValidatedTemplate:
        return validate_template_for_activation(content, declaration, context)

    return validate


def build_csl_validator(settings: Settings) -> Callable[[bytes], ValidatedTemplate]:
    """Build static CSL and isolated citeproc validation."""
    context = _activation_context(settings)

    def validate(content: bytes) -> ValidatedTemplate:
        return validate_csl_for_activation(content, context)

    return validate
