from __future__ import annotations

import os
import socket
import stat
import struct
from math import inf, nan
from pathlib import Path
from time import monotonic, sleep
from typing import Any, cast
from uuid import UUID

import pytest
from pytest_mock import MockerFixture

from markweave.broker import operation_deadline, unix_transport
from markweave.broker.dispatch import BrokerDispatcher
from markweave.broker.errors import BrokerError, BrokerErrorCategory
from markweave.broker.models import (
    AuthenticatedPrincipal,
    EvidenceDigest,
    ManagedUnitState,
    RuntimeChannelLimits,
    TerminationProof,
)
from markweave.broker.protocol import (
    AcknowledgeRequest,
    AcknowledgeResponse,
    BrokerOperation,
    BrokerRequest,
    CreateRequest,
    CreateResponse,
    ErrorResponse,
    ProofRequest,
    ProofResponse,
    ReadyRequest,
    ReadyResponse,
    StatusRequest,
    StatusResponse,
    TerminateRequest,
    TerminateResponse,
)
from markweave.broker.unix_transport import (
    UnixBrokerClient,
    UnixBrokerServer,
    UnixTransportLimits,
    _peer_credentials,
    _receive_exact,
    _remaining,
    _send_all,
    _validate_response_binding,
    _validate_workspace_response_binding,
)
from markweave.broker.workspace_protocol import (
    WorkspaceCollectRequest,
    WorkspaceErrorResponse,
    WorkspaceFailureResponse,
    WorkspaceOperation,
    WorkspacePendingResponse,
    WorkspaceStageReceipt,
    WorkspaceStageRequest,
    WorkspaceSuccessResponse,
)
from markweave.reversions.errors import ReverseErrorCategory
from markweave.reversions.models import (
    ReverseContentLimits,
    ReverseOutputMode,
)
from tests.unit.broker.late_watchdog import ControlledClock, late_watchdog

pytestmark = pytest.mark.unit

REQUEST_ID = UUID("00000000-0000-4000-8000-000000000001")
ATTEMPT_ID = UUID("00000000-0000-4000-8000-000000000002")
UNIT_ID = UUID("00000000-0000-4000-8000-000000000003")
PROOF_ID = UUID("00000000-0000-4000-8000-000000000004")
INCARNATION_ID = UUID("00000000-0000-4000-8000-000000000006")
PRINCIPAL = AuthenticatedPrincipal(UUID("00000000-0000-4000-8000-000000000005"))
DIGEST = EvidenceDigest("sha256:" + "a" * 64)
PROOF = TerminationProof(
    PROOF_ID,
    ATTEMPT_ID,
    UNIT_ID,
    PRINCIPAL,
    "policy-v1",
    DIGEST,
    DIGEST,
    DIGEST,
)
CONTENT_LIMITS = ReverseContentLimits(
    1000, 2000, 100, 10, 10, 100, 10, 5, 2, 100, 200, 500, 1000
)
CHANNEL_LIMITS = RuntimeChannelLimits(1000, 2000)


def _workspace_stage() -> WorkspaceStageRequest:
    return WorkspaceStageRequest(
        REQUEST_ID, 7, ATTEMPT_ID, UNIT_ID, 3, ".docx", CONTENT_LIMITS, b"source"
    )


def _workspace_receipt(request_id: UUID = REQUEST_ID) -> WorkspaceStageReceipt:
    return WorkspaceStageReceipt(request_id, 7, ATTEMPT_ID, UNIT_ID, 3, INCARNATION_ID)


def _workspace_collect() -> WorkspaceCollectRequest:
    return WorkspaceCollectRequest(
        PROOF_ID, 8, REQUEST_ID, 7, ATTEMPT_ID, UNIT_ID, 3, INCARNATION_ID
    )


def _private_parent(short_socket_directory: Path) -> Path:
    parent = short_socket_directory / "broker"
    parent.mkdir(mode=0o700)
    parent.chmod(0o700)
    return parent


def _limits() -> UnixTransportLimits:
    return UnixTransportLimits(0.5, 0.5, 1, 1)


@pytest.mark.parametrize(
    "arguments",
    [
        (0, 1, 1, 1),
        (1, 0, 1, 1),
        (1, 1, 0, 1),
        (1, 1, 1, 0),
        (True, 1, 1, 1),
        (nan, 1, 1, 1),
        (1, inf, 1, 1),
    ],
)
def test_transport_limits_require_explicit_positive_values(arguments) -> None:
    with pytest.raises(ValueError, match="limits"):
        UnixTransportLimits(*arguments)


def test_path_must_be_absolute_real_owner_only_directory(
    short_socket_directory: Path,
) -> None:
    insecure = short_socket_directory / "insecure"
    insecure.mkdir(mode=0o755)
    insecure.chmod(0o755)

    with pytest.raises(ValueError, match="absolute"):
        UnixBrokerClient(
            Path("relative.sock"),
            expected_server_uid=os.geteuid(),
            expected_principal=PRINCIPAL,
            operation_timeout_seconds=1,
        )
    with pytest.raises(ValueError, match="owner-only"):
        UnixBrokerClient(
            insecure / "broker.sock",
            expected_server_uid=os.geteuid(),
            expected_principal=PRINCIPAL,
            operation_timeout_seconds=1,
        )


def test_path_rejects_symlinked_parent(short_socket_directory: Path) -> None:
    parent = _private_parent(short_socket_directory)
    alias = short_socket_directory / "alias"
    alias.symlink_to(parent, target_is_directory=True)

    with pytest.raises(ValueError, match="real"):
        UnixBrokerClient(
            alias / "broker.sock",
            expected_server_uid=os.geteuid(),
            expected_principal=PRINCIPAL,
            operation_timeout_seconds=1,
        )


def test_path_rejects_linux_sockaddr_overflow(short_socket_directory: Path) -> None:
    parent = _private_parent(short_socket_directory)

    with pytest.raises(ValueError, match="Linux limit"):
        UnixBrokerClient(
            parent / ("x" * 108),
            expected_server_uid=os.geteuid(),
            expected_principal=PRINCIPAL,
            operation_timeout_seconds=1,
        )


def test_server_refuses_to_replace_non_socket(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    path.touch(mode=0o600)
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )

    with pytest.raises(RuntimeError, match="occupied"):
        server.start()
    assert path.is_file()
    with pytest.raises(RuntimeError, match="permissions"):
        server._socket_stat()
    server._remove_path_if_identity(None)
    server._accept_loop()


def test_stop_reports_handler_that_cannot_drain(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=UnixTransportLimits(0.5, 0.001, 1, 1),
    )
    server._listener = mocker.Mock(spec=socket.socket)
    thread = mocker.Mock()
    server._threads.add(thread)

    with pytest.raises(RuntimeError, match="did not drain"):
        server.stop()

    thread.join.assert_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("expected_client_uid", True),
        ("expected_client_uid", -1),
        ("expected_client_uid", os.geteuid() + 1),
        ("principal", object()),
        ("dispatcher", object()),
        ("limits", object()),
    ],
)
def test_server_rejects_invalid_identity_or_components(
    short_socket_directory: Path,
    mocker: MockerFixture,
    field: str,
    value: object,
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    arguments: dict[str, Any] = {
        "expected_client_uid": os.geteuid(),
        "principal": PRINCIPAL,
        "dispatcher": mocker.Mock(spec=BrokerDispatcher),
        "limits": _limits(),
    }
    arguments[field] = value

    with pytest.raises(ValueError):
        UnixBrokerServer(path, **arguments)


def test_server_reconciles_before_exposing_socket(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    dispatcher.start.side_effect = lambda: assert_bound_not_listening(path)
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )

    server.start()
    with pytest.raises(RuntimeError, match="already running"):
        server.start()
    server.stop()
    server.stop()

    dispatcher.start.assert_called_once_with()


def test_server_start_thread_failure_releases_socket_and_lifecycle_lock(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    thread_type = mocker.patch("markweave.broker.unix_transport.Thread")
    thread_type.return_value.start.side_effect = RuntimeError("thread unavailable")
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )

    with pytest.raises(RuntimeError, match="thread unavailable"):
        server.start()

    assert not path.exists()
    assert server._lock_fd is None


def test_accept_failure_marks_server_fatal(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    listener = mocker.Mock(spec=socket.socket)
    failure = OSError("accept unavailable")
    listener.accept.side_effect = failure
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )
    server._listener = listener

    server._accept_loop()

    assert server._fatal_error is failure
    assert server._stopping.is_set()
    listener.close.assert_called()


def assert_bound_not_listening(path: Path) -> None:
    assert stat.S_ISSOCK(path.lstat().st_mode)
    with (
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe,
        pytest.raises(ConnectionRefusedError),
    ):
        probe.connect(str(path))


def test_server_removes_only_its_bound_inode_on_stop(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )
    server.start()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.unlink()
    path.touch(mode=0o600)

    server.stop()

    assert path.is_file()


def test_server_cleans_owned_stale_socket(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    path.chmod(0o600)
    stale.close()
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )

    server.start()
    server.stop()

    assert not path.exists()


def test_server_refuses_insecure_stale_socket(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    path.chmod(0o666)
    stale.close()
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )

    with pytest.raises(RuntimeError, match="occupied"):
        server.start()
    path.unlink()


def test_server_refuses_active_socket(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    active = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    active.bind(str(path))
    path.chmod(0o600)
    active.listen(1)
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    server = UnixBrokerServer(
        path,
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )

    with pytest.raises(RuntimeError, match="active"):
        server.start()
    active.close()
    path.unlink()


@pytest.mark.requires_linux
def test_peer_credentials_fail_closed_when_kernel_lookup_fails(
    mocker: MockerFixture,
) -> None:
    connection = mocker.Mock(spec=socket.socket)
    connection.getsockopt.side_effect = OSError

    with pytest.raises(BrokerError) as captured:
        _peer_credentials(connection)
    assert captured.value.category is BrokerErrorCategory.AUTHENTICATION_FAILED


@pytest.mark.parametrize("credentials", [(0, 1, 1), (1, -1, 1), (1, 1, -1)])
@pytest.mark.requires_linux
def test_peer_credentials_reject_invalid_kernel_identity(
    mocker: MockerFixture, credentials: tuple[int, int, int]
) -> None:
    connection = mocker.Mock(spec=socket.socket)
    connection.getsockopt.return_value = struct.pack("3i", *credentials)

    with pytest.raises(BrokerError) as captured:
        _peer_credentials(connection)
    assert captured.value.category is BrokerErrorCategory.AUTHENTICATION_FAILED


def test_io_helpers_reject_expired_deadline_eof_and_zero_send(
    mocker: MockerFixture,
) -> None:
    connection = mocker.Mock(spec=socket.socket)
    connection.recv.return_value = b""

    with pytest.raises(TimeoutError):
        _remaining(monotonic() - 1)
    with pytest.raises(BrokerError) as captured:
        _receive_exact(connection, 1, monotonic() + 1)
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR
    connection.send.return_value = 0
    with pytest.raises(OSError, match="no progress"):
        _send_all(connection, b"x", monotonic() + 1)


def test_client_maps_connect_failure_to_stable_transport_error(
    short_socket_directory: Path,
) -> None:
    path = _private_parent(short_socket_directory) / "missing.sock"
    client = UnixBrokerClient(
        path,
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=0.1,
    )

    with pytest.raises(BrokerError) as captured:
        client.request(cast("BrokerRequest", object()))
    assert captured.value.category is BrokerErrorCategory.TRANSPORT_FAILURE


def test_client_rejects_non_socket_leaf(short_socket_directory: Path) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"
    path.touch(mode=0o600)
    client = UnixBrokerClient(
        path,
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=1,
    )

    with pytest.raises(BrokerError) as captured:
        client.request(ReadyRequest(REQUEST_ID, 1))
    assert captured.value.category is BrokerErrorCategory.TRANSPORT_FAILURE


@pytest.mark.parametrize(
    ("uid", "principal", "timeout"),
    [
        (True, PRINCIPAL, 1),
        (-1, PRINCIPAL, 1),
        (os.geteuid() + 1, PRINCIPAL, 1),
        (0, object(), 1),
        (0, PRINCIPAL, 0),
        (0, PRINCIPAL, nan),
    ],
)
def test_client_rejects_invalid_configuration(
    short_socket_directory: Path, uid: object, principal: object, timeout: object
) -> None:
    path = _private_parent(short_socket_directory) / "broker.sock"

    with pytest.raises(ValueError):
        UnixBrokerClient(
            path,
            expected_server_uid=uid,  # ty: ignore[invalid-argument-type]
            expected_principal=principal,  # ty: ignore[invalid-argument-type]
            operation_timeout_seconds=timeout,  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize(
    "response",
    [
        ReadyResponse(UUID("00000000-0000-4000-8000-000000000099"), True),
        ErrorResponse(
            REQUEST_ID, BrokerOperation.CREATE, BrokerErrorCategory.PROTOCOL_ERROR
        ),
    ],
)
def test_response_binding_rejects_replayed_or_wrong_operation(response) -> None:
    with pytest.raises(BrokerError) as captured:
        _validate_response_binding(ReadyRequest(REQUEST_ID, 1), response, PRINCIPAL)
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR


def test_response_binding_accepts_exact_success_and_error() -> None:
    request = ReadyRequest(REQUEST_ID, 1)

    _validate_response_binding(request, ReadyResponse(REQUEST_ID, True), PRINCIPAL)
    _validate_response_binding(
        request,
        ErrorResponse(
            REQUEST_ID, BrokerOperation.READY, BrokerErrorCategory.RUNTIME_FAILURE
        ),
        PRINCIPAL,
    )


@pytest.mark.parametrize(
    ("broker_request", "response"),
    [
        (
            CreateRequest(REQUEST_ID, 1, ATTEMPT_ID),
            CreateResponse(REQUEST_ID, ATTEMPT_ID, UNIT_ID, ManagedUnitState.CREATED),
        ),
        (
            StatusRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID),
            StatusResponse(REQUEST_ID, ATTEMPT_ID, UNIT_ID, ManagedUnitState.CREATED),
        ),
        (
            TerminateRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID),
            TerminateResponse(REQUEST_ID, PROOF),
        ),
        (
            ProofRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID),
            ProofResponse(REQUEST_ID, PROOF),
        ),
        (
            AcknowledgeRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID, PROOF_ID),
            AcknowledgeResponse(REQUEST_ID, ATTEMPT_ID, UNIT_ID, PROOF_ID, True),
        ),
    ],
)
def test_response_binding_accepts_every_exact_identity(
    broker_request: BrokerRequest, response
) -> None:
    _validate_response_binding(broker_request, response, PRINCIPAL)


@pytest.mark.parametrize(
    ("broker_request", "response"),
    [
        (
            CreateRequest(REQUEST_ID, 1, ATTEMPT_ID),
            CreateResponse(REQUEST_ID, UNIT_ID, UNIT_ID, ManagedUnitState.CREATED),
        ),
        (
            StatusRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID),
            StatusResponse(REQUEST_ID, ATTEMPT_ID, PROOF_ID, ManagedUnitState.CREATED),
        ),
        (
            TerminateRequest(REQUEST_ID, 1, ATTEMPT_ID, PROOF_ID),
            TerminateResponse(REQUEST_ID, PROOF),
        ),
        (
            AcknowledgeRequest(REQUEST_ID, 1, ATTEMPT_ID, UNIT_ID, UUID(int=0)),
            AcknowledgeResponse(REQUEST_ID, ATTEMPT_ID, UNIT_ID, PROOF_ID, True),
        ),
        (
            ReadyRequest(REQUEST_ID, 1),
            CreateResponse(REQUEST_ID, ATTEMPT_ID, UNIT_ID, ManagedUnitState.CREATED),
        ),
    ],
)
def test_response_binding_rejects_every_identity_mismatch(
    broker_request: BrokerRequest, response
) -> None:
    with pytest.raises(BrokerError) as captured:
        _validate_response_binding(broker_request, response, PRINCIPAL)
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR


def test_workspace_response_binding_accepts_exact_response_variants() -> None:
    stage = _workspace_stage()
    receipt = _workspace_receipt()
    collect = _workspace_collect()

    _validate_workspace_response_binding(stage, receipt)
    _validate_workspace_response_binding(
        stage,
        WorkspaceErrorResponse(
            REQUEST_ID, WorkspaceOperation.STAGE, BrokerErrorCategory.RUNTIME_FAILURE
        ),
    )
    for response in (
        WorkspacePendingResponse(PROOF_ID, receipt),
        WorkspaceFailureResponse(PROOF_ID, receipt, ReverseErrorCategory.MALFORMED),
        WorkspaceSuccessResponse(
            PROOF_ID, receipt, ReverseOutputMode.MARKDOWN, b"result"
        ),
    ):
        _validate_workspace_response_binding(collect, response)


@pytest.mark.parametrize(
    ("workspace_request", "response"),
    [
        (_workspace_stage(), _workspace_receipt(PROOF_ID)),
        (
            _workspace_stage(),
            WorkspaceErrorResponse(
                REQUEST_ID,
                WorkspaceOperation.COLLECT,
                BrokerErrorCategory.RUNTIME_FAILURE,
            ),
        ),
        (
            _workspace_stage(),
            WorkspacePendingResponse(REQUEST_ID, _workspace_receipt()),
        ),
        (
            _workspace_collect(),
            WorkspacePendingResponse(
                PROOF_ID,
                WorkspaceStageReceipt(
                    REQUEST_ID, 8, ATTEMPT_ID, UNIT_ID, 3, INCARNATION_ID
                ),
            ),
        ),
    ],
)
def test_workspace_response_binding_rejects_substitution(
    workspace_request, response
) -> None:
    with pytest.raises(BrokerError) as captured:
        _validate_workspace_response_binding(workspace_request, response)
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR


def test_workspace_client_is_disabled_without_explicit_limits(
    short_socket_directory: Path,
) -> None:
    parent = _private_parent(short_socket_directory)
    client = UnixBrokerClient(
        parent / "broker.sock",
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=1,
    )

    with pytest.raises(BrokerError) as captured:
        client.stage_workspace(_workspace_stage())
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR

    enabled = UnixBrokerClient(
        parent / "other.sock",
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=1,
        workspace_limits=CHANNEL_LIMITS,
    )
    with pytest.raises(BrokerError) as enabled_error:
        enabled.stage_workspace(_workspace_stage())
    assert enabled_error.value.category is BrokerErrorCategory.TRANSPORT_FAILURE


@pytest.mark.parametrize(
    "stage",
    [
        WorkspaceStageRequest(
            REQUEST_ID,
            7,
            ATTEMPT_ID,
            UNIT_ID,
            3,
            ".docx",
            CONTENT_LIMITS,
            b"x" * 1001,
        ),
        WorkspaceStageRequest(
            REQUEST_ID,
            7,
            ATTEMPT_ID,
            UNIT_ID,
            3,
            ".docx",
            ReverseContentLimits(
                500, 2000, 100, 10, 10, 100, 10, 5, 2, 100, 200, 500, 1000
            ),
            b"x" * 501,
        ),
        WorkspaceStageRequest(
            REQUEST_ID,
            7,
            ATTEMPT_ID,
            UNIT_ID,
            3,
            ".docx",
            ReverseContentLimits(
                2000, 2000, 100, 10, 10, 100, 10, 5, 2, 100, 200, 500, 1000
            ),
            b"x",
        ),
        WorkspaceStageRequest(
            REQUEST_ID,
            7,
            ATTEMPT_ID,
            UNIT_ID,
            3,
            ".docx",
            ReverseContentLimits(
                1000, 3000, 100, 10, 10, 100, 10, 5, 2, 100, 200, 500, 1000
            ),
            b"x",
        ),
        WorkspaceStageRequest(
            REQUEST_ID,
            7,
            ATTEMPT_ID,
            UNIT_ID,
            3,
            ".docx",
            cast("ReverseContentLimits", object()),
            b"x",
        ),
    ],
)
def test_workspace_client_rejects_channel_substitution_before_encode_or_socket(
    short_socket_directory: Path,
    mocker: MockerFixture,
    stage: WorkspaceStageRequest,
) -> None:
    parent = _private_parent(short_socket_directory)
    client = UnixBrokerClient(
        parent / "broker.sock",
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=1,
        workspace_limits=CHANNEL_LIMITS,
    )
    encode = mocker.patch("markweave.broker.unix_transport.encode_workspace_request")
    socket_factory = mocker.patch("markweave.broker.unix_transport.socket.socket")

    with pytest.raises(BrokerError) as captured:
        client.stage_workspace(stage)

    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR
    encode.assert_not_called()
    socket_factory.assert_not_called()


def test_workspace_client_deadline_includes_encoding_before_socket_allocation(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    parent = _private_parent(short_socket_directory)
    client = UnixBrokerClient(
        parent / "broker.sock",
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=0.01,
        workspace_limits=CHANNEL_LIMITS,
    )

    def slow_encode(_request) -> bytes:
        sleep(0.05)
        return b"unused"

    encode = mocker.patch(
        "markweave.broker.unix_transport.encode_workspace_request",
        side_effect=slow_encode,
    )
    socket_factory = mocker.patch("markweave.broker.unix_transport.socket.socket")

    with pytest.raises(BrokerError) as captured:
        client.stage_workspace(_workspace_stage())

    assert captured.value.category is BrokerErrorCategory.TRANSPORT_FAILURE
    encode.assert_called_once_with(_workspace_stage())
    socket_factory.assert_not_called()


def test_public_stop_signal_is_content_free_and_wakes_waiters(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )

    assert not server.stopping
    assert not server.failed
    assert not server.wait_stopping(0)

    server.request_stop()

    assert server.stopping
    assert server.wait_stopping(0)
    assert not server.failed


def test_public_fatal_signal_exposes_no_internal_cause(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )

    server._record_fatal(ValueError("private document detail"))

    assert server.failed
    assert server.stopping
    assert server.wait_stopping(0)


@pytest.mark.parametrize("timeout", [-1, float("inf"), True, "1"])
def test_public_stop_wait_rejects_invalid_timeout(
    short_socket_directory: Path, mocker: MockerFixture, timeout: object
) -> None:
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )

    with pytest.raises(ValueError, match="wait timeout"):
        server.wait_stopping(cast("float", timeout))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_input_bytes", None),
        ("max_input_bytes", True),
        ("max_pptx_archive_entries", True),
        ("max_pptx_archive_entries", "100"),
        ("max_pptx_archive_entries", 0),
        ("max_pptx_xml_depth", 65),
    ],
)
def test_workspace_client_revalidates_required_and_optional_limits_before_transport(
    short_socket_directory: Path, mocker: MockerFixture, field: str, value: object
) -> None:
    parent = _private_parent(short_socket_directory)
    client = UnixBrokerClient(
        parent / "broker.sock",
        expected_server_uid=os.geteuid(),
        expected_principal=PRINCIPAL,
        operation_timeout_seconds=1,
        workspace_limits=CHANNEL_LIMITS,
    )
    declared = ReverseContentLimits(
        1000, 2000, 100, 10, 10, 100, 10, 5, 2, 100, 200, 500, 1000
    )
    object.__setattr__(declared, field, value)
    request = WorkspaceStageRequest(
        REQUEST_ID, 7, ATTEMPT_ID, UNIT_ID, 3, ".docx", declared, b"source"
    )
    encode = mocker.patch("markweave.broker.unix_transport.encode_workspace_request")
    socket_factory = mocker.patch("markweave.broker.unix_transport.socket.socket")
    with pytest.raises(BrokerError) as captured:
        client.stage_workspace(request)
    assert captured.value.category is BrokerErrorCategory.PROTOCOL_ERROR
    encode.assert_not_called()
    socket_factory.assert_not_called()


def _record_slot_release_and_close(
    server: UnixBrokerServer, connection: Any, mocker: MockerFixture
) -> list[str]:
    events: list[str] = []
    original_release = server._handlers.release

    def release(n: int = 1) -> None:
        events.append("release")
        original_release(n)

    mocker.patch.object(server._handlers, "release", side_effect=release)
    connection.close.side_effect = lambda: events.append("close")
    return events


@pytest.mark.parametrize("outcome", ["returned", "failed"])
def test_handler_frees_its_slot_before_the_close_that_completes_the_exchange(
    short_socket_directory: Path, mocker: MockerFixture, outcome: str
) -> None:
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )
    connection = mocker.Mock(spec=socket.socket)
    events = _record_slot_release_and_close(server, connection, mocker)
    handle = mocker.patch.object(server, "_handle")
    if outcome == "failed":
        handle.side_effect = RuntimeError("handler failed")
    assert server._handlers.acquire(blocking=False)

    server._handle_and_release(connection)

    assert events == ["release", "close"]
    assert server._handlers.acquire(blocking=False)
    assert server.failed is (outcome == "failed")


def test_handler_thread_start_failure_frees_its_slot_before_closing(
    short_socket_directory: Path, mocker: MockerFixture
) -> None:
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=mocker.Mock(spec=BrokerDispatcher),
        limits=_limits(),
    )
    connection = mocker.Mock(spec=socket.socket)
    listener = mocker.Mock(spec=socket.socket)
    listener.accept.return_value = (connection, None)
    server._listener = listener
    events = _record_slot_release_and_close(server, connection, mocker)
    failure = RuntimeError("thread unavailable")
    thread_type = mocker.patch("markweave.broker.unix_transport.Thread")
    thread_type.return_value.start.side_effect = failure

    server._accept_loop()

    assert events == ["release", "close"]
    assert server._handlers.acquire(blocking=False)
    assert server._fatal_error is failure
    assert not server._threads
    assert not server._connections


@pytest.mark.parametrize("late_dispatch", [False, True])
def test_late_watchdog_judges_when_the_dispatch_ended(
    short_socket_directory: Path, mocker: MockerFixture, late_dispatch: bool
) -> None:
    dispatcher = mocker.Mock(spec=BrokerDispatcher)
    server = UnixBrokerServer(
        _private_parent(short_socket_directory) / "broker.sock",
        expected_client_uid=os.geteuid(),
        principal=PRINCIPAL,
        dispatcher=dispatcher,
        limits=_limits(),
    )
    deadline = monotonic() + 30
    clock = ControlledClock(deadline - 10)
    mocker.patch.object(operation_deadline, "monotonic", clock)
    mocker.patch.object(unix_transport, "Thread", late_watchdog(clock, deadline + 1))
    response = ReadyResponse(REQUEST_ID, True)

    def dispatch(*_arguments: object) -> ReadyResponse:
        if late_dispatch:
            clock.now = deadline + 0.5
        return response

    dispatcher.dispatch.side_effect = dispatch

    returned = server._dispatch_before_deadline(ReadyRequest(REQUEST_ID, 1), deadline)

    assert server.failed is late_dispatch
    assert returned is (None if late_dispatch else response)
