"""Optional runtime assembly: disabled, ready, and closed on unusable material."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pytest_mock import MockerFixture

from markweave.persistence.webhooks import SqlWebhookStore
from markweave.webhooks.dispatcher import WebhookDispatcher
from markweave.webhooks.runtime import build_webhook_runtime

pytestmark = pytest.mark.unit


def _ca_pem() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Webhook test CA")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM)


def _settings(directory: Path, **overrides: object) -> SimpleNamespace:
    key = directory / "webhook.key"
    key.write_text("ab" * 32, encoding="ascii")
    key.chmod(0o600)
    values: dict[str, object] = {
        "webhooks_enabled": True,
        "webhook_secret_key_path": key,
        "webhook_ca_bundle_path": None,
        "webhook_allowed_ports": (443,),
        "webhook_allowed_hosts": (),
        "webhook_private_networks": (),
        "webhook_http_networks": (),
        "webhook_max_endpoints_per_user": 10,
        "webhook_delivery_concurrency": 2,
        "webhook_poll_seconds": 1.0,
        "webhook_delivery_retention_seconds": 86_400,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _build(settings: SimpleNamespace):
    # The store only checks the dialect at construction; no database is opened.
    engine = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    return build_webhook_runtime(
        settings,  # ty: ignore[invalid-argument-type]
        engine,  # ty: ignore[invalid-argument-type]
        lambda: datetime.now(UTC),  # ty: ignore[invalid-argument-type]
    )


def test_disabled_feature_builds_nothing(tmp_path: Path) -> None:
    assert _build(_settings(tmp_path, webhooks_enabled=False)) == (None, None)


def test_enabled_feature_builds_a_store_and_a_stopped_dispatcher(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "ca.pem"
    bundle.write_bytes(_ca_pem())
    store, dispatcher = _build(_settings(tmp_path, webhook_ca_bundle_path=bundle))
    assert isinstance(store, SqlWebhookStore)
    assert isinstance(dispatcher, WebhookDispatcher)
    assert not dispatcher.running
    assert store.policy.address_policy.refuse_special_purpose


@pytest.mark.parametrize(("ports", "warned"), [((443,), True), ((443, 80), False)])
def test_http_networks_without_port_80_are_reported(
    tmp_path: Path, mocker: MockerFixture, ports: tuple[int, ...], warned: bool
) -> None:
    log = mocker.patch("markweave.webhooks.runtime.log_event")
    settings = _settings(
        tmp_path,
        webhook_allowed_ports=ports,
        webhook_private_networks=("10.20.0.0/16",),
        webhook_http_networks=("10.20.30.0/24",),
    )
    store, _ = _build(settings)
    assert store is not None
    assert (
        mocker.call("webhook_http_port_closed", level=logging.WARNING)
        in log.call_args_list
    ) is warned


@pytest.mark.parametrize("problem", ["missing-key", "weak-key", "bad-ca", "large-ca"])
def test_unusable_material_closes_the_feature_without_failing_startup(
    tmp_path: Path, mocker: MockerFixture, problem: str
) -> None:
    log = mocker.patch("markweave.webhooks.runtime.log_event")
    settings = _settings(tmp_path)
    bundle = tmp_path / "ca.pem"
    if problem == "missing-key":
        settings.webhook_secret_key_path = tmp_path / "absent.key"
    elif problem == "weak-key":
        settings.webhook_secret_key_path.chmod(0o666)
    elif problem == "bad-ca":
        bundle.write_bytes(b"not a certificate")
        settings.webhook_ca_bundle_path = bundle
    else:
        bundle.write_bytes(b"#" * (1024 * 1024 + 1))
        settings.webhook_ca_bundle_path = bundle
    assert _build(settings) == (None, None)
    log.assert_called_once_with("webhooks_unavailable", level=logging.WARNING)
