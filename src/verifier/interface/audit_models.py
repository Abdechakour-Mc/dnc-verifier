from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .api_models import (
    FlowSpec,
    NetworkStateSnapshot,
    QueueFailureType,
    QueuePathSpec,
    QueueReport,
)


AuditStatus = Literal[
    "passed",
    "failed",
]

AuditFailureKind = Literal[
    "duplicate_flow_id",
    "invalid_path",
    "deadline_violation",
    "claimed_state_invalid",
    "state_mismatch",
    "queue_violation",
]


@dataclass(frozen=True, slots=True)
class CommittedFlowSpec:
    """
    One flow that an admission controller claims is committed.

    The replay auditor accepts only the decision-independent facts: the
    original flow contract and its selected queue-level path. It does not
    accept controller-produced delay bounds or reservation deltas.
    """

    flow: FlowSpec
    path: QueuePathSpec


@dataclass(frozen=True, slots=True)
class StateReplayAuditRequest:
    """
    Inputs to a complete flow-level state replay.

    ``claimed_state`` is optional. When supplied, it is canonicalized and
    compared with the aggregate state reconstructed from ``committed_flows``.
    """

    committed_flows: tuple[CommittedFlowSpec, ...]
    claimed_state: NetworkStateSnapshot | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReplayHopReport:
    """
    Independently reconstructed arrival envelope at one output queue.

    The delay-bound output-envelope contract is:

        b_next = b_current + r_f * D_q

    where ``D_q`` is the configured delay budget of the selected queue.
    The original source burst is therefore paid once, then carried forward;
    it is not added again at later hops.
    """

    hop_index: int
    link_id: str
    priority: int

    input_link_id: str
    input_link_rate_bps: float
    is_local: bool

    incoming_burst_bits: float
    outgoing_burst_bits: float
    assigned_delay_s: float
    cumulative_guaranteed_delay_s: float


@dataclass(frozen=True, slots=True)
class FlowReplayReport:
    flow_id: str
    deadline_s: float
    guaranteed_delay_s: float
    final_burst_bits: float
    deadline_met: bool
    hops: tuple[ReplayHopReport, ...]


@dataclass(frozen=True, slots=True)
class StateAuditFailure:
    kind: AuditFailureKind
    message: str

    flow_id: str | None = None
    hop_index: int | None = None
    link_id: str | None = None
    priority: int | None = None
    input_link_id: str | None = None
    queue_id: str | None = None
    failure_types: tuple[QueueFailureType, ...] = ()


@dataclass(frozen=True, slots=True)
class StateReplayAuditResponse:
    """
    Complete audit result.

    ``reconstructed_state`` contains every structurally replayable,
    uniquely identified committed flow. A deadline-violating flow remains in
    that state because it still consumes the claimed network resources.
    Duplicate identities and structurally invalid paths are excluded because
    their reservation meaning is ambiguous.
    """

    api_version: str
    engine_version: str
    semantic_profile: str
    topology_sha256: str

    status: AuditStatus
    request_id: str | None

    reconstructed_state: NetworkStateSnapshot
    canonical_claimed_state: NetworkStateSnapshot | None
    flow_reports: tuple[FlowReplayReport, ...]
    queue_reports: tuple[QueueReport, ...]
    failures: tuple[StateAuditFailure, ...]

    def __post_init__(self) -> None:
        if self.status == "passed" and self.failures:
            raise ValueError(
                "passed audit responses cannot contain failures"
            )

        if self.status == "failed" and not self.failures:
            raise ValueError(
                "failed audit responses require at least one failure"
            )

    @property
    def passed(self) -> bool:
        return self.status == "passed"

    @property
    def feasible(self) -> bool:
        """Compatibility spelling for callers treating the audit as a check."""

        return self.passed
