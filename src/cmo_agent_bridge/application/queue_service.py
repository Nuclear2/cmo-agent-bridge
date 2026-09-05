"""Submission and observation API for the durable CMO operation queue."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Mapping
from typing import Callable, Protocol, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue

from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.operations.kinds import ExecutionTarget, OperationClass
from cmo_agent_bridge.operations.registry import OperationRegistry, ResolvedInvocation
from cmo_agent_bridge.protocol.canonical import canonical_body_bytes
from cmo_agent_bridge.protocol.models import RequestBody
from cmo_agent_bridge.protocol.runtime import RuntimeSnapshot, Sha256, revalidate_runtime_snapshot
from cmo_agent_bridge.state.host_resolution import parse_host_quarantine_resolution
from cmo_agent_bridge.state.models import HostRequestState
from cmo_agent_bridge.state.request_ledger import RequestLedger
from cmo_agent_bridge.state.session_store import SessionRecord

from .host_barrier_policy import (
    NONTERMINAL_HOST_REQUEST_STATES,
    host_request_blocks_mutations,
)
from .queue_models import (
    ActiveQueueQuarantineBarrier,
    CancelQueuedOperationResult,
    QueueClock,
    QueueQuarantineResolution,
    QueueStore,
    QueueSummary,
    QueueWaitResult,
    QueuedOperationList,
    QueuedOperationReceipt,
    QueuedOperationRecord,
    QueuedOperationState,
    QueuedOperationStatus,
    canonical_queue_json,
    validate_wait_timeout,
)


class SessionBindingPort(Protocol):
    def load(self, root_key: str) -> SessionRecord | None: ...


def _invalid(message: str, details: dict[str, JsonValue] | None = None) -> BridgeError:
    return BridgeError(ErrorCode.INVALID_ARGUMENT, message, details)


def _json_model(value: BaseModel) -> dict[str, JsonValue]:
    dumped = value.model_dump(mode="json", warnings="error")
    encoded = json.dumps(
        dumped, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    parsed = json.loads(encoded)
    if not isinstance(parsed, dict):
        raise TypeError("operation arguments must be an object")
    return cast(dict[str, JsonValue], parsed)


class _SystemClock:
    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class QueueService:
    """Validates and persists CMO mutations without waiting for game time.

    A previously established ``SessionStore`` binding is intentionally required:
    an order submitted while CMO is paused must not later execute against a
    different scenario just because it was resumed first.
    """

    def __init__(
        self,
        *,
        root_key: Sha256,
        registry: OperationRegistry,
        runtime_snapshot: RuntimeSnapshot,
        allow_mutations: bool,
        session_store: SessionBindingPort,
        queue_store: QueueStore,
        ledger: RequestLedger,
        clock: QueueClock | None = None,
        new_uuid: Callable[[], UUID] = uuid4,
        poll_interval_seconds: float = 0.1,
    ) -> None:
        if type(root_key) is not str:
            raise TypeError("queue root key must be an exact string")
        if type(registry) is not OperationRegistry:
            raise TypeError("operation registry must be exact")
        if type(allow_mutations) is not bool:
            raise TypeError("allow_mutations must be an exact bool")
        if type(ledger) is not RequestLedger:
            raise TypeError("queue request ledger must be exact")
        if not math.isfinite(poll_interval_seconds) or poll_interval_seconds <= 0:
            raise ValueError("queue poll interval must be finite and positive")
        self._root_key = root_key
        self._registry = registry
        self._runtime_snapshot = revalidate_runtime_snapshot(runtime_snapshot)
        self._allow_mutations = allow_mutations
        self._session_store = session_store
        self._queue_store = queue_store
        self._ledger = ledger
        self._clock = _SystemClock() if clock is None else clock
        self._new_uuid = new_uuid
        self._poll_interval_seconds = poll_interval_seconds

    def submit(self, *, operation: str, arguments: Mapping[str, object]) -> QueuedOperationReceipt:
        if not self._allow_mutations:
            raise BridgeError(
                ErrorCode.POLICY_DENIED,
                "CMO mutation queue is disabled by bridge configuration",
                {"setting": "allow_mutations"},
            )
        if type(operation) is not str or not operation:
            raise _invalid("operation must be a non-empty string")
        raw_arguments = cast(object, arguments)
        if not isinstance(raw_arguments, Mapping):
            raise _invalid("operation arguments must be an object", {"operation": operation})
        invocation = self._registry.resolve_invocation(operation, arguments)
        self._require_queueable(invocation)
        active_barriers = self.active_quarantine_barriers()
        if active_barriers:
            barrier_request_ids = tuple(item.request_id for item in active_barriers)
            raise BridgeError(
                ErrorCode.MUTATION_QUARANTINED,
                "mutation submission is blocked by unresolved effectful Host evidence",
                {
                    "operation": invocation.contract.name,
                    "quarantined_request_ids": [
                        str(request_id) for request_id in barrier_request_ids
                    ],
                    "barrier_request_ids": [str(request_id) for request_id in barrier_request_ids],
                    "active_barriers": [
                        item.model_dump(mode="json", warnings="error") for item in active_barriers
                    ],
                    "next_step": (
                        "Inspect cmo_queue_status.active_barriers. For a queue-backed "
                        "quarantined mutation, independently verify its CMO outcome and use "
                        "the supported resolve-quarantine workflow. For host-only or other "
                        "nonterminal effectful evidence, recover or investigate the producing "
                        "release; never delete or invent a mutation journal."
                    ),
                },
            )
        session = self._session_store.load(self._root_key)
        if session is None:
            raise BridgeError(
                ErrorCode.ACTIVATION_REQUIRED,
                "queue submission requires an established CMO session binding",
                {"operation": operation, "next_step": "cmo_bridge_status"},
            )
        try:
            snapshot = session.runtime_snapshot
            lineage_id = session.scenario_lineage_id
            activation_id = session.activation_id
            process_pid = session.process_pid
            process_create_time = session.process_create_time
        except AttributeError as error:
            raise TypeError("session store returned an invalid session binding") from error
        if snapshot != self._runtime_snapshot:
            raise BridgeError(
                ErrorCode.MANIFEST_MISMATCH,
                "established CMO session does not match the currently running bridge release",
                {"operation": operation, "next_step": "cmo_bridge_status"},
            )
        snapshot = self._runtime_snapshot
        body = RequestBody(
            protocol=snapshot.protocol,
            release_id=snapshot.release_id,
            runtime_version=snapshot.runtime_version,
            runtime_tag=snapshot.runtime_tag,
            runtime_asset_sha256=snapshot.runtime_asset_sha256,
            expected_lineage_id=lineage_id,
            expected_activation_id=activation_id,
            operation_manifest_sha256=snapshot.operation_manifest_sha256,
            operation=invocation.contract.name,
            arguments=_json_model(invocation.wire_arguments),
        )
        submitted_at_ms = self._clock.now_ms()
        record = QueuedOperationRecord(
            request_id=self._new_uuid(),
            root_key=self._root_key,
            queue_sequence=0,  # assigned atomically by the durable store
            operation=invocation.contract.name,
            arguments_json=canonical_queue_json(_json_model(invocation.public_arguments)),
            body_json=canonical_body_bytes(body),
            runtime_snapshot=snapshot,
            result_schema_id=invocation.result_schema.schema_id,
            recovery_schema_id=(
                None if invocation.recovery_schema is None else invocation.recovery_schema.schema_id
            ),
            expected_lineage_id=lineage_id,
            expected_activation_id=activation_id,
            expected_process_pid=process_pid,
            expected_process_create_time=process_create_time,
            state=QueuedOperationState.QUEUED,
            result_json=None,
            error_json=None,
            created_at_ms=submitted_at_ms,
            updated_at_ms=submitted_at_ms,
            terminal_at_ms=None,
        )
        persisted = self._queue_store.enqueue(record)
        return QueuedOperationReceipt(
            request_id=persisted.request_id,
            operation=persisted.operation,
            sequence=persisted.queue_sequence,
            state=persisted.state,
            submitted_at_ms=persisted.created_at_ms,
        )

    def get(self, *, request_id: UUID) -> QueuedOperationStatus:
        record = self._queue_store.get(request_id)
        if record is None or record.root_key != self._root_key:
            raise BridgeError(
                ErrorCode.NOT_FOUND,
                "queued operation was not found",
                {"request_id": str(request_id)},
            )
        return self._status(record)

    def list(
        self,
        *,
        limit: int | None = 50,
        states: frozenset[QueuedOperationState] | None = None,
        cursor: int | None = None,
    ) -> QueuedOperationList:
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 2**63 - 2):
            raise _invalid(
                "queue list limit must be a positive integer at most 9223372036854775806"
            )
        records = self._queue_store.list(
            root_key=self._root_key,
            states=states,
            before_sequence=cursor,
            limit=None if limit is None else limit + 1,
            descending=True,
        )
        has_more = limit is not None and len(records) > limit
        page = records[:limit] if limit is not None else records
        return QueuedOperationList(
            items=tuple(self._status(item) for item in page),
            next_cursor=page[-1].queue_sequence if has_more else None,
        )

    def list_nonterminal(self) -> QueuedOperationList:
        """Return only work that a simulation pulse could advance.

        Filtering in SQLite before public error/result projection prevents
        terminal history from breaking a pulse or making its preflight scale
        with the lifetime size of the queue.
        """
        records = self._queue_store.list(
            root_key=self._root_key,
            states=frozenset(
                {
                    QueuedOperationState.QUEUED,
                    QueuedOperationState.ACTIVE,
                }
            ),
        )
        return QueuedOperationList(
            items=tuple(QueuedOperationStatus.from_record(item) for item in records)
        )

    def summary(self) -> QueueSummary:
        counts, quarantined = self._queue_store.summary_snapshot(root_key=self._root_key)
        resolutions = tuple(self._quarantine_resolution(record) for record in quarantined)
        resolved = sum(item.state == "resolved" for item in resolutions)
        active_barriers = self.active_quarantine_barriers()
        return QueueSummary.from_counts(
            counts,
            unresolved_quarantined=max(counts.quarantined - resolved, 0),
            resolved_quarantined=resolved,
            barrier_active=bool(active_barriers),
            active_barriers=active_barriers,
        )

    def active_quarantine_barriers(self) -> tuple[ActiveQueueQuarantineBarrier, ...]:
        """Return active barriers without materialising terminal queue history."""

        candidates = self._ledger.list_requests(
            root_key=self._root_key,
            states=NONTERMINAL_HOST_REQUEST_STATES,
        )
        barriers: list[ActiveQueueQuarantineBarrier] = []
        for ledger_record in candidates:
            queued = self._queue_store.get(ledger_record.request_id)
            queue_state = (
                queued.state if queued is not None and queued.root_key == self._root_key else None
            )
            if not host_request_blocks_mutations(
                ledger_record,
                queue_state=queue_state,
            ):
                continue
            barriers.append(
                ActiveQueueQuarantineBarrier(
                    request_id=ledger_record.request_id,
                    operation=ledger_record.operation,
                    operation_class=ledger_record.operation_class,
                    host_request_state=ledger_record.state,
                    queue_state=queue_state,
                    source="queue_backed" if queue_state is not None else "host_only",
                    sequence=(
                        queued.queue_sequence
                        if queue_state is not None and queued is not None
                        else None
                    ),
                )
            )
        return tuple(
            sorted(
                barriers,
                key=lambda item: (
                    item.sequence is None,
                    0 if item.sequence is None else item.sequence,
                    str(item.request_id),
                ),
            )
        )

    def _unresolved_quarantine_request_ids(self) -> tuple[UUID, ...]:
        return tuple(item.request_id for item in self.active_quarantine_barriers())

    def _status(self, record: QueuedOperationRecord) -> QueuedOperationStatus:
        resolution = (
            self._quarantine_resolution(record)
            if record.state is QueuedOperationState.QUARANTINED
            else None
        )
        return QueuedOperationStatus.from_record(
            record,
            quarantine_resolution=resolution,
        )

    def _quarantine_resolution(
        self,
        record: QueuedOperationRecord,
    ) -> QueueQuarantineResolution:
        ledger_record = self._ledger.get_request(record.request_id)
        if ledger_record is not None and ledger_record.state is HostRequestState.RESOLVED:
            disposition = None
            resolved_at_ms = ledger_record.terminal_at_ms
            if ledger_record.resolution_json is not None:
                try:
                    marker = parse_host_quarantine_resolution(ledger_record.resolution_json)
                except ValueError:
                    marker = None
                if marker is not None and marker.request_id == record.request_id:
                    disposition = marker.disposition
                    resolved_at_ms = marker.resolved_at_ms
            return QueueQuarantineResolution(
                state="resolved",
                disposition=disposition,
                resolved_at_ms=resolved_at_ms,
                barrier_active=False,
            )

        if ledger_record is not None and ledger_record.state in {
            HostRequestState.COMPLETED,
            HostRequestState.REJECTED,
            HostRequestState.CANCELLED,
        }:
            return QueueQuarantineResolution(
                state="resolved",
                disposition=(
                    "applied"
                    if ledger_record.state is HostRequestState.COMPLETED
                    else "not_applied"
                ),
                resolved_at_ms=ledger_record.terminal_at_ms,
                barrier_active=False,
            )

        barrier_active = ledger_record is not None and host_request_blocks_mutations(
            ledger_record,
            queue_state=QueuedOperationState.QUARANTINED,
        )
        return QueueQuarantineResolution(
            state="unresolved",
            barrier_active=barrier_active,
        )

    async def wait(self, *, request_id: UUID, timeout_seconds: float) -> QueueWaitResult:
        timeout = validate_wait_timeout(timeout_seconds)
        deadline = time.monotonic() + timeout
        while True:
            status = self.get(request_id=request_id)
            if status.state in {
                QueuedOperationState.COMPLETED,
                QueuedOperationState.REJECTED,
                QueuedOperationState.QUARANTINED,
                QueuedOperationState.CANCELLED,
            }:
                return QueueWaitResult(operation=status, timed_out=False)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return QueueWaitResult(operation=status, timed_out=True)
            await asyncio.sleep(min(remaining, self._poll_interval_seconds))

    def cancel(self, *, request_id: UUID) -> CancelQueuedOperationResult:
        existing = self._queue_store.get(request_id)
        if existing is None or existing.root_key != self._root_key:
            raise BridgeError(
                ErrorCode.NOT_FOUND,
                "queued operation was not found",
                {"request_id": str(request_id)},
            )
        record = self._queue_store.cancel_queued(request_id, at_ms=self._clock.now_ms())
        if record is None:
            record = self._queue_store.get(request_id)
            if record is None or record.root_key != self._root_key:
                raise BridgeError(
                    ErrorCode.STATE_CONFLICT,
                    "queued operation changed while cancellation was attempted",
                    {"request_id": str(request_id)},
                )
        status = self._status(record)
        return CancelQueuedOperationResult(
            operation=status,
            cancelled=status.state is QueuedOperationState.CANCELLED,
        )

    @staticmethod
    def _require_queueable(invocation: ResolvedInvocation) -> None:
        contract = invocation.contract
        if (
            contract.target is not ExecutionTarget.CMO
            or invocation.effective_class is not OperationClass.MUTATION
        ):
            raise BridgeError(
                ErrorCode.POLICY_DENIED,
                "the durable queue accepts only concrete CMO mutation operations",
                {
                    "operation": contract.name,
                    "target": contract.target.value,
                    "operation_class": invocation.effective_class.value,
                },
            )
