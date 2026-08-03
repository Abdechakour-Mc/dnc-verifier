from __future__ import annotations

from dataclasses import dataclass
from math import inf, isfinite
from typing import Literal, Mapping

# ------------------------------------------------------------------
# Unit conversions
# ------------------------------------------------------------------

def mbps(value: float) -> float:
    """Convert Mbps to bits per second."""
    return value * 1_000_000.0


def milliseconds(value: float) -> float:
    """Convert milliseconds to seconds."""
    return value / 1_000.0


def kilobytes(value: float) -> float:
    """Convert decimal KB to bits."""
    return value * 1_000.0 * 8.0


def bytes_to_bits(value: float) -> float:
    """Convert bytes to bits."""
    return value * 8.0


# ------------------------------------------------------------------
# Traffic models
# ------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class TokenBucket:
    """
    Token-bucket arrival curve:

        alpha(t) = burst_bits + rate_bps * t
    """

    rate_bps: float
    burst_bits: float

    def __post_init__(self) -> None:
        if not isfinite(self.rate_bps) or self.rate_bps < 0:
            raise ValueError(
                "rate_bps must be finite and non-negative"
            )

        if not isfinite(self.burst_bits) or self.burst_bits < 0:
            raise ValueError(
                "burst_bits must be finite and non-negative"
            )

    def __add__(self, other: "TokenBucket") -> "TokenBucket":
        return TokenBucket(
            rate_bps=self.rate_bps + other.rate_bps,
            burst_bits=self.burst_bits + other.burst_bits,
        )

    @staticmethod
    def zero() -> "TokenBucket":
        return TokenBucket(
            rate_bps=0.0,
            burst_bits=0.0,
        )


@dataclass(frozen=True, slots=True)
class InputLinkTraffic:
    """
    Traffic entering one output queue.

    is_local=True:
        The traffic begins at this node. Chameleon does not apply
        input-link shaping.

    is_local=False:
        The traffic arrived through another physical link and is
        shaped by that link's capacity and maximum packet size.

    ``input_link_max_packet_bits=None`` is supported only for direct
    engine callers that do not have topology metadata.  It disables
    input-link shaping for that group, which is conservative.  The
    topology-backed service and network validator always populate it.
    """

    input_link_id: str
    input_link_rate_bps: float
    arrival: TokenBucket
    is_local: bool = False
    input_link_max_packet_bits: float | None = None

    def __post_init__(self) -> None:
        if not self.input_link_id:
            raise ValueError("input_link_id cannot be empty")

        if (
            not isfinite(self.input_link_rate_bps)
            or self.input_link_rate_bps <= 0
        ):
            raise ValueError(
                "input_link_rate_bps must be finite and positive"
            )

        if (
            self.input_link_max_packet_bits is not None
            and (
                not isfinite(
                    self.input_link_max_packet_bits
                )
                or self.input_link_max_packet_bits <= 0
            )
        ):
            raise ValueError(
                "input_link_max_packet_bits must be finite and "
                "positive when provided"
            )


@dataclass(frozen=True, slots=True)
class QueueState:
    """
    Traffic currently reserved in one output queue.

    Traffic is kept grouped by the input link through which it
    arrived.
    """

    inputs: tuple[InputLinkTraffic, ...] = ()

    @staticmethod
    def empty() -> "QueueState":
        return QueueState(inputs=())

    @property
    def raw_arrival(self) -> TokenBucket:
        """
        Aggregate token bucket before applying input-link shaping.
        """

        total = TokenBucket.zero()

        for group in self.inputs:
            total = total + group.arrival

        return total


# ------------------------------------------------------------------
# Port and queue configuration
# ------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class QueueConfig:
    queue_id: str

    # Priority 0 is the highest priority.
    priority: int

    delay_budget_s: float
    buffer_bits: float

    def __post_init__(self) -> None:
        if not self.queue_id:
            raise ValueError("queue_id cannot be empty")

        if self.priority < 0:
            raise ValueError("priority must be >= 0")

        if (
            not isfinite(self.delay_budget_s)
            or self.delay_budget_s <= 0
        ):
            raise ValueError(
                "delay_budget_s must be finite and positive"
            )

        if (
            not isfinite(self.buffer_bits)
            or self.buffer_bits <= 0
        ):
            raise ValueError(
                "buffer_bits must be finite and positive"
            )


@dataclass(frozen=True, slots=True)
class PortConfig:
    """
    Configuration of one physical output port.
    """

    link_rate_bps: float
    processing_overhead_s: float
    max_packet_bits: float
    queues: tuple[QueueConfig, ...]

    def __post_init__(self) -> None:
        if (
            not isfinite(self.link_rate_bps)
            or self.link_rate_bps <= 0
        ):
            raise ValueError(
                "link_rate_bps must be finite and positive"
            )

        if (
            not isfinite(self.processing_overhead_s)
            or self.processing_overhead_s < 0
        ):
            raise ValueError(
                "processing_overhead_s must be finite and non-negative"
            )

        if (
            not isfinite(self.max_packet_bits)
            or self.max_packet_bits <= 0
        ):
            raise ValueError(
                "max_packet_bits must be finite and positive"
            )

        if not self.queues:
            raise ValueError(
                "at least one queue is required"
            )

        priorities = sorted(
            queue.priority
            for queue in self.queues
        )

        expected = list(range(len(self.queues)))

        if priorities != expected:
            raise ValueError(
                f"priorities must be contiguous: {expected}"
            )

        queue_ids = [
            queue.queue_id
            for queue in self.queues
        ]

        if len(queue_ids) != len(set(queue_ids)):
            raise ValueError(
                "queue IDs must be unique"
            )

    @property
    def queue_by_priority(self) -> dict[int, QueueConfig]:
        return {
            queue.priority: queue
            for queue in self.queues
        }


# ------------------------------------------------------------------
# Results
# ------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class QueueBounds:
    stable: bool

    delay_bound_s: float = inf
    backlog_bound_bits: float = inf

    long_term_arrival_rate_bps: float = 0.0
    long_term_service_rate_bps: float = 0.0


FailureType = Literal[
    "rate_instability",
    "delay_violation",
    "buffer_violation",
]


@dataclass(frozen=True, slots=True)
class QueueValidation:
    queue: QueueConfig
    bounds: QueueBounds

    delay_ok: bool
    buffer_ok: bool

    @property
    def feasible(self) -> bool:
        return (
            self.bounds.stable
            and self.delay_ok
            and self.buffer_ok
        )

    @property
    def rate_margin_bps(self) -> float:
        """
        Positive means service capacity remains.

        Negative means the queue reserves more long-term traffic
        than its remaining service.
        """

        return (
            self.bounds.long_term_service_rate_bps
            - self.bounds.long_term_arrival_rate_bps
        )

    @property
    def rate_excess_bps(self) -> float:
        """
        Amount by which the arrival rate exceeds service.
        """

        return max(
            0.0,
            -self.rate_margin_bps,
        )

    @property
    def delay_excess_s(self) -> float:
        """
        Amount by which the DNC delay exceeds D_q.
        """

        if not self.bounds.stable:
            return 0.0

        return max(
            0.0,
            self.bounds.delay_bound_s
            - self.queue.delay_budget_s,
        )

    @property
    def buffer_excess_bits(self) -> float:
        """
        Amount by which the DNC backlog exceeds B_q_max.
        """

        if not self.bounds.stable:
            return 0.0

        return max(
            0.0,
            self.bounds.backlog_bound_bits
            - self.queue.buffer_bits,
        )

    @property
    def failure_types(
        self,
    ) -> tuple[FailureType, ...]:
        """
        Return structured failure reasons.

        Rate instability is reported by itself because finite delay
        and backlog guarantees do not exist for an unstable queue.
        """

        if not self.bounds.stable:
            return ("rate_instability",)

        failures: list[FailureType] = []

        if not self.delay_ok:
            failures.append(
                "delay_violation"
            )

        if not self.buffer_ok:
            failures.append(
                "buffer_violation"
            )

        return tuple(failures)

    @property
    def primary_failure(
        self,
    ) -> FailureType | None:
        if not self.failure_types:
            return None

        return self.failure_types[0]


@dataclass(frozen=True, slots=True)
class PortValidationResult:
    feasible: bool

    queue_results: Mapping[int, QueueValidation]
    candidate_priority: int

    @property
    def failed_priorities(self) -> tuple[int, ...]:
        return tuple(
            priority
            for priority in sorted(self.queue_results)
            if not self.queue_results[priority].feasible
        )

    @property
    def first_failed_priority(
        self,
    ) -> int | None:
        if not self.failed_priorities:
            return None

        return self.failed_priorities[0]

    @property
    def first_failure(
        self,
    ) -> QueueValidation | None:
        priority = self.first_failed_priority

        if priority is None:
            return None

        return self.queue_results[priority]
