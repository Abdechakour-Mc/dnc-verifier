from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Literal, Mapping

from .models import (
    PortConfig,
    PortValidationResult,
    QueueState,
    TokenBucket,
)


@dataclass(frozen=True, slots=True)
class DirectedLink:
    """
    One directed physical network link.

    Example:

        link_id="A-B"
        source="A"
        destination="B"
    """

    link_id: str
    source: str
    destination: str
    port_config: PortConfig

    def __post_init__(self) -> None:
        if not self.link_id:
            raise ValueError("link_id cannot be empty")

        if not self.source:
            raise ValueError("source cannot be empty")

        if not self.destination:
            raise ValueError("destination cannot be empty")

        if self.source == self.destination:
            raise ValueError(
                "a directed link cannot connect a node to itself"
            )


@dataclass(frozen=True, slots=True)
class NetworkConfig:
    """
    Fixed physical network topology.
    """

    links: tuple[DirectedLink, ...]

    def __post_init__(self) -> None:
        if not self.links:
            raise ValueError("network must contain at least one link")

        link_ids = [link.link_id for link in self.links]

        if len(link_ids) != len(set(link_ids)):
            raise ValueError("link IDs must be unique")

    @property
    def link_by_id(self) -> dict[str, DirectedLink]:
        return {
            link.link_id: link
            for link in self.links
        }


@dataclass(frozen=True, slots=True)
class QueueHop:
    """
    One queue selected on one physical link.

    For example:

        QueueHop(link_id="A-B", priority=1)

    means that the flow uses priority queue 1 on link A -> B.
    """

    link_id: str
    priority: int

    def __post_init__(self) -> None:
        if not self.link_id:
            raise ValueError("link_id cannot be empty")

        if self.priority < 0:
            raise ValueError("priority must be non-negative")


@dataclass(frozen=True, slots=True)
class QueuePath:
    """
    Complete unsplittable queue-level path.
    """

    hops: tuple[QueueHop, ...]

    def __post_init__(self) -> None:
        if not self.hops:
            raise ValueError("path must contain at least one hop")


@dataclass(frozen=True, slots=True)
class FlowRequest:
    """
    A flow waiting for admission.

    Traffic at the first path hop is local traffic. At later hops,
    it is transit traffic arriving through the previous link.
    """

    flow_id: str
    source: str
    destination: str

    arrival: TokenBucket
    deadline_s: float

    def __post_init__(self) -> None:
        if not self.flow_id:
            raise ValueError("flow_id cannot be empty")

        if not self.source:
            raise ValueError("source cannot be empty")

        if not self.destination:
            raise ValueError("destination cannot be empty")

        if self.source == self.destination:
            raise ValueError(
                "source and destination must be different"
            )

        if (
            not isfinite(self.deadline_s)
            or self.deadline_s <= 0
        ):
            raise ValueError(
                "deadline_s must be finite and positive"
            )
            

@dataclass(frozen=True, slots=True)
class NetworkState:
    """
    Current reservations for every queue on every directed link.

    Structure:

        ports[link_id][priority] = QueueState
    """

    ports: Mapping[str, Mapping[int, QueueState]]

    @staticmethod
    def empty(
        config: NetworkConfig,
    ) -> "NetworkState":
        ports: dict[
            str,
            dict[int, QueueState],
        ] = {}

        for link in config.links:
            ports[link.link_id] = {
                priority: QueueState.empty()
                for priority
                in link.port_config.queue_by_priority
            }

        return NetworkState(ports=ports)


@dataclass(frozen=True, slots=True)
class HopValidation:
    """
    DNC result for one hop of the candidate path.
    """

    hop_index: int
    hop: QueueHop

    input_link_id: str
    input_link_rate_bps: float

    incoming_burst_bits: float
    outgoing_burst_bits: float

    assigned_delay_s: float
    cumulative_guaranteed_delay_s: float

    port_result: PortValidationResult


FailureKind = Literal[
    "invalid_path",
    "queue_violation",
    "deadline_violation",
]


@dataclass(frozen=True, slots=True)
class NetworkFailure:
    kind: FailureKind
    message: str

    hop_index: int | None = None
    link_id: str | None = None
    failed_priorities: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class NetworkValidationResult:
    feasible: bool

    flow: FlowRequest
    path: QueuePath

    hop_results: tuple[HopValidation, ...]

    guaranteed_delay_s: float
    final_burst_bits: float

    failure: NetworkFailure | None

    # Only provided when the entire path is feasible.
    new_state: NetworkState | None


@dataclass(frozen=True, slots=True)
class NetworkPrefixContinuation:
    """
    Immutable continuation for append-only path validation.

    The dictionary layers are copied on extension while QueueState values
    remain immutable, so one continuation can safely feed many siblings.
    """

    flow: FlowRequest
    path: QueuePath | None
    proposed_ports: Mapping[str, Mapping[int, QueueState]]
    hop_results: tuple[HopValidation, ...]
    incoming_burst_bits: float
    guaranteed_delay_s: float
    previous_link: DirectedLink | None
    current_node: str
    visited_nodes: frozenset[str]
