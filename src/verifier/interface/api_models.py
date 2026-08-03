from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Literal


API_VERSION = "1.2"
ENGINE_VERSION = "0.4.2"

ValidationStatus = Literal[
    "accepted",
    "rejected",
    "invalid_request",
]

ValidationFailureKind = Literal[
    "invalid_request",
    "invalid_path",
    "queue_violation",
    "deadline_violation",
]

ReservationOperationKind = Literal[
    "add",
    "remove",
]

QueueFailureType = Literal[
    "rate_instability",
    "delay_violation",
    "buffer_violation",
]


def _require_non_empty(
    value: str,
    field_name: str,
) -> None:
    if not value:
        raise ValueError(
            f"{field_name} cannot be empty"
        )


def _require_finite_non_negative(
    value: float,
    field_name: str,
) -> None:
    if not isfinite(value) or value < 0:
        raise ValueError(
            f"{field_name} must be finite and non-negative"
        )


def _require_finite_positive(
    value: float,
    field_name: str,
) -> None:
    if not isfinite(value) or value <= 0:
        raise ValueError(
            f"{field_name} must be finite and positive"
        )


# ------------------------------------------------------------------
# Input models
# ------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class TokenBucketSpec:
    rate_bps: float
    burst_bits: float

    def __post_init__(self) -> None:
        _require_finite_non_negative(
            self.rate_bps,
            "rate_bps",
        )
        _require_finite_non_negative(
            self.burst_bits,
            "burst_bits",
        )


@dataclass(frozen=True, slots=True)
class QueueSpec:
    queue_id: str
    priority: int
    delay_budget_s: float
    buffer_bits: float

    def __post_init__(self) -> None:
        _require_non_empty(
            self.queue_id,
            "queue_id",
        )

        if self.priority < 0:
            raise ValueError(
                "priority must be non-negative"
            )

        _require_finite_positive(
            self.delay_budget_s,
            "delay_budget_s",
        )

        _require_finite_positive(
            self.buffer_bits,
            "buffer_bits",
        )


@dataclass(frozen=True, slots=True)
class LinkSpec:
    link_id: str
    source: str
    destination: str

    link_rate_bps: float
    processing_overhead_s: float
    max_packet_bits: float

    queues: tuple[QueueSpec, ...]

    def __post_init__(self) -> None:
        _require_non_empty(
            self.link_id,
            "link_id",
        )
        _require_non_empty(
            self.source,
            "source",
        )
        _require_non_empty(
            self.destination,
            "destination",
        )

        if self.source == self.destination:
            raise ValueError(
                "source and destination must be different"
            )

        _require_finite_positive(
            self.link_rate_bps,
            "link_rate_bps",
        )

        _require_finite_non_negative(
            self.processing_overhead_s,
            "processing_overhead_s",
        )

        _require_finite_positive(
            self.max_packet_bits,
            "max_packet_bits",
        )

        if not self.queues:
            raise ValueError(
                "a link must contain at least one queue"
            )

        priorities = sorted(
            queue.priority
            for queue in self.queues
        )

        expected_priorities = list(
            range(len(self.queues))
        )

        if priorities != expected_priorities:
            raise ValueError(
                "queue priorities must be contiguous: "
                f"{expected_priorities}"
            )

        queue_ids = [
            queue.queue_id
            for queue in self.queues
        ]

        if len(queue_ids) != len(set(queue_ids)):
            raise ValueError(
                "queue IDs must be unique within a link"
            )


@dataclass(frozen=True, slots=True)
class TopologySpec:
    """
    Fixed topology supplied once when constructing the service.
    """

    links: tuple[LinkSpec, ...]

    def __post_init__(self) -> None:
        if not self.links:
            raise ValueError(
                "topology must contain at least one link"
            )

        link_ids = [
            link.link_id
            for link in self.links
        ]

        if len(link_ids) != len(set(link_ids)):
            raise ValueError(
                "link IDs must be unique"
            )


@dataclass(frozen=True, slots=True)
class QueueTrafficAggregate:
    """
    Existing traffic reserved in one output queue and arriving
    through one input link.

    For local traffic, ``input_link_id`` must equal ``link_id`` and
    ``input_link_rate_bps`` must equal that output link's topology
    capacity. For transit traffic, ``input_link_id`` must identify
    a topology link entering the output link's source node, and its
    rate must match that link's topology capacity. The service
    verifies these redundant fields and derives the ingress maximum
    packet size from the topology instead of trusting caller-supplied
    shaping metadata.

    The future state manager may store individual flows internally,
    but it exports this aggregated form to the validator.
    """

    link_id: str
    priority: int

    input_link_id: str
    input_link_rate_bps: float

    arrival: TokenBucketSpec
    is_local: bool

    def __post_init__(self) -> None:
        _require_non_empty(
            self.link_id,
            "link_id",
        )

        if self.priority < 0:
            raise ValueError(
                "priority must be non-negative"
            )

        _require_non_empty(
            self.input_link_id,
            "input_link_id",
        )

        _require_finite_positive(
            self.input_link_rate_bps,
            "input_link_rate_bps",
        )


@dataclass(frozen=True, slots=True)
class NetworkStateSnapshot:
    """
    Immutable input snapshot.

    An empty tuple represents an empty network.
    """

    queue_traffic: tuple[
        QueueTrafficAggregate,
        ...
    ] = ()


@dataclass(frozen=True, slots=True)
class FlowSpec:
    flow_id: str
    source: str
    destination: str

    arrival: TokenBucketSpec
    deadline_s: float

    def __post_init__(self) -> None:
        _require_non_empty(
            self.flow_id,
            "flow_id",
        )
        _require_non_empty(
            self.source,
            "source",
        )
        _require_non_empty(
            self.destination,
            "destination",
        )

        if self.source == self.destination:
            raise ValueError(
                "source and destination must be different"
            )

        _require_finite_positive(
            self.deadline_s,
            "deadline_s",
        )


@dataclass(frozen=True, slots=True)
class QueueHopSpec:
    link_id: str
    priority: int

    def __post_init__(self) -> None:
        _require_non_empty(
            self.link_id,
            "link_id",
        )

        if self.priority < 0:
            raise ValueError(
                "priority must be non-negative"
            )


@dataclass(frozen=True, slots=True)
class QueuePathSpec:
    hops: tuple[QueueHopSpec, ...]

    def __post_init__(self) -> None:
        if not self.hops:
            raise ValueError(
                "path must contain at least one hop"
            )


@dataclass(frozen=True, slots=True)
class ValidationRequest:
    """
    One validation decision.

    The topology is not included because one service instance
    reuses the same topology for many requests.
    """

    state: NetworkStateSnapshot
    flow: FlowSpec
    path: QueuePathSpec

    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ValidationEnvelope:
    """
    Portable stateless envelope used at the JSON/CLI boundary.
    """

    api_version: str
    semantic_profile: str
    topology: TopologySpec
    request: ValidationRequest


# ------------------------------------------------------------------
# Output models
# ------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class QueueReport:
    link_id: str
    priority: int
    queue_id: str

    stable: bool

    arrival_rate_bps: float
    service_rate_bps: float
    rate_excess_bps: float

    delay_bound_s: float | None
    delay_budget_s: float
    delay_excess_s: float

    backlog_bound_bits: float | None
    buffer_bits: float
    buffer_excess_bits: float

    failure_types: tuple[
        QueueFailureType,
        ...
    ]


@dataclass(frozen=True, slots=True)
class HopReport:
    hop_index: int
    link_id: str
    selected_priority: int

    input_link_id: str
    input_link_rate_bps: float

    incoming_burst_bits: float
    outgoing_burst_bits: float

    assigned_delay_s: float
    cumulative_guaranteed_delay_s: float

    queue_reports: tuple[
        QueueReport,
        ...
    ]


@dataclass(frozen=True, slots=True)
class ValidationFailure:
    kind: ValidationFailureKind
    message: str

    hop_index: int | None = None
    link_id: str | None = None
    priority: int | None = None
    queue_id: str | None = None

    failure_types: tuple[
        QueueFailureType,
        ...
    ] = ()

    rate_excess_bps: float = 0.0
    delay_excess_s: float = 0.0
    buffer_excess_bits: float = 0.0


@dataclass(frozen=True, slots=True)
class ReservationOperation:
    """
    One atomic state operation.

    The validator currently emits only "add" operations.

    "remove" is included now so the future state manager can
    compose rerouting transactions without changing the API.
    """

    operation: ReservationOperationKind

    flow_id: str
    link_id: str
    priority: int

    input_link_id: str
    input_link_rate_bps: float

    arrival: TokenBucketSpec
    is_local: bool

    def __post_init__(self) -> None:
        if self.operation not in (
            "add",
            "remove",
        ):
            raise ValueError(
                "operation must be 'add' or 'remove'"
            )

        _require_non_empty(
            self.flow_id,
            "flow_id",
        )
        _require_non_empty(
            self.link_id,
            "link_id",
        )

        if self.priority < 0:
            raise ValueError(
                "priority must be non-negative"
            )

        _require_non_empty(
            self.input_link_id,
            "input_link_id",
        )

        _require_finite_positive(
            self.input_link_rate_bps,
            "input_link_rate_bps",
        )


@dataclass(frozen=True, slots=True)
class StateDelta:
    operations: tuple[
        ReservationOperation,
        ...
    ]


@dataclass(frozen=True, slots=True)
class ValidationResponse:
    """A decision certificate bound to one semantic profile and topology."""

    api_version: str
    engine_version: str
    semantic_profile: str | None
    topology_sha256: str | None

    status: ValidationStatus
    request_id: str | None

    guaranteed_delay_s: float | None
    final_burst_bits: float | None

    hop_reports: tuple[
        HopReport,
        ...
    ]

    failure: ValidationFailure | None
    state_delta: StateDelta | None

    def __post_init__(self) -> None:
        if self.status == "accepted":
            if (
                self.failure is not None
                or self.state_delta is None
            ):
                raise ValueError(
                    "accepted responses require "
                    "state_delta and no failure"
                )
        else:
            if (
                self.failure is None
                or self.state_delta is not None
            ):
                raise ValueError(
                    "non-accepted responses require "
                    "failure and no state_delta"
                )

    @property
    def feasible(self) -> bool:
        return self.status == "accepted"
