from math import isclose

from verifier import (
    InputLinkTraffic,
    PortConfig,
    QueueConfig,
    QueueState,
    StrictPriorityDNCValidator,
    TokenBucket,
    bytes_to_bits,
    kilobytes,
    mbps,
    milliseconds,
)
from verifier.engine.arrival_curves import (
    build_shaped_arrival_curve,
)


MAX_PACKET_BITS = bytes_to_bits(
    1_530
)


def make_one_queue_port(
    *,
    delay_s: float = milliseconds(1),
    buffer_bits: float = kilobytes(97),
) -> PortConfig:
    return PortConfig(
        link_rate_bps=mbps(1_000),
        processing_overhead_s=0.0,
        max_packet_bits=MAX_PACKET_BITS,
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=delay_s,
                buffer_bits=buffer_bits,
            ),
        ),
    )


def test_local_traffic_is_not_input_shaped() -> None:
    curve = build_shaped_arrival_curve(
        groups=(
            InputLinkTraffic(
                input_link_id="local-output",
                input_link_rate_bps=mbps(100),
                arrival=TokenBucket(
                    rate_bps=mbps(80),
                    burst_bits=kilobytes(20),
                ),
                is_local=True,
            ),
        ),
    )

    assert isclose(
        curve.value_at(0.0),
        kilobytes(20),
        rel_tol=1e-9,
    )


def test_transit_traffic_is_input_shaped() -> None:
    curve = build_shaped_arrival_curve(
        groups=(
            InputLinkTraffic(
                input_link_id="A-B",
                input_link_rate_bps=mbps(100),
                input_link_max_packet_bits=MAX_PACKET_BITS,
                arrival=TokenBucket(
                    rate_bps=mbps(80),
                    burst_bits=kilobytes(20),
                ),
                is_local=False,
            ),
        ),
    )

    assert isclose(
        curve.value_at(0.0),
        kilobytes(1.53),
        rel_tol=1e-9,
    )


def test_packetization_increases_packet_delay() -> None:
    validator = StrictPriorityDNCValidator(
        make_one_queue_port()
    )

    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local-output",
                    input_link_rate_bps=mbps(1_000),
                    arrival=TokenBucket(
                        rate_bps=0.0,
                        burst_bits=kilobytes(3),
                    ),
                    is_local=True,
                ),
            )
        )
    }

    bounds = validator.bounds_for_queue(
        states=states,
        target_priority=0,
    )

    # (3 KB + 1.53 KB) / 1 Gbps
    # = 36.24 microseconds
    assert isclose(
        bounds.delay_bound_s,
        0.00003624,
        rel_tol=1e-9,
    )

    # With zero sustained rate, no additional traffic arrives during
    # the packet-service latency, so the backlog remains the burst.
    assert isclose(
        bounds.backlog_bound_bits,
        kilobytes(3),
        rel_tol=1e-9,
    )


def test_packetization_increases_positive_rate_backlog() -> None:
    validator = StrictPriorityDNCValidator(
        make_one_queue_port()
    )
    rate_bps = mbps(100)
    burst_bits = kilobytes(3)
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local-output",
                    input_link_rate_bps=mbps(1_000),
                    arrival=TokenBucket(
                        rate_bps=rate_bps,
                        burst_bits=burst_bits,
                    ),
                    is_local=True,
                ),
            )
        )
    }

    bounds = validator.bounds_for_queue(
        states=states,
        target_priority=0,
    )

    assert isclose(
        bounds.backlog_bound_bits,
        burst_bits
        + rate_bps
        * MAX_PACKET_BITS
        / mbps(1_000),
        rel_tol=1e-9,
    )


def test_positive_rate_zero_burst_pays_packetization_delay() -> None:
    validator = StrictPriorityDNCValidator(
        make_one_queue_port()
    )

    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local-output",
                    input_link_rate_bps=mbps(1_000),
                    arrival=TokenBucket(
                        rate_bps=mbps(100),
                        burst_bits=0.0,
                    ),
                    is_local=True,
                ),
            )
        )
    }

    bounds = validator.bounds_for_queue(
        states=states,
        target_priority=0,
    )

    # The horizontal deviation is a supremum. Although both
    # curves equal zero at t=0, the limit as t approaches zero
    # from above still pays one 1530-byte packet transmission.
    assert isclose(
        bounds.delay_bound_s,
        MAX_PACKET_BITS / mbps(1_000),
        rel_tol=1e-9,
    )


def test_theory_profile_accepts_delay_equality() -> None:
    validator = StrictPriorityDNCValidator(
        make_one_queue_port(
            delay_s=0.00003624,
        )
    )

    result = validator.evaluate_candidate(
        current_states={
            0: QueueState.empty(),
        },
        candidate_priority=0,
        candidate=InputLinkTraffic(
            input_link_id="local-output",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=0.0,
                burst_bits=kilobytes(3),
            ),
            is_local=True,
        ),
    )

    assert result.feasible


def test_theory_profile_accepts_buffer_equality() -> None:
    validator = StrictPriorityDNCValidator(
        make_one_queue_port(
            buffer_bits=kilobytes(3),
        )
    )

    result = validator.evaluate_candidate(
        current_states={
            0: QueueState.empty(),
        },
        candidate_priority=0,
        candidate=InputLinkTraffic(
            input_link_id="local-output",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=0.0,
                burst_bits=kilobytes(3),
            ),
            is_local=True,
        ),
    )

    assert result.feasible
