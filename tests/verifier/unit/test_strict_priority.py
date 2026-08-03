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


def make_three_queue_port() -> PortConfig:
    return PortConfig(
        link_rate_bps=mbps(1_000),
        processing_overhead_s=0.0,
        max_packet_bits=bytes_to_bits(1_530),
        queues=(
            QueueConfig(
                queue_id="high",
                priority=0,
                delay_budget_s=milliseconds(1.0),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="medium",
                priority=1,
                delay_budget_s=milliseconds(5.0),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="low",
                priority=2,
                delay_budget_s=milliseconds(24.0),
                buffer_bits=kilobytes(97),
            ),
        ),
    )


def empty_states() -> dict[int, QueueState]:
    return {
        0: QueueState.empty(),
        1: QueueState.empty(),
        2: QueueState.empty(),
    }


def test_small_medium_flow_is_accepted() -> None:
    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
    )

    result = validator.evaluate_candidate(
        current_states=empty_states(),
        candidate_priority=1,
        candidate=InputLinkTraffic(
            input_link_id="local-A-B",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=mbps(100),
                burst_bits=kilobytes(3),
            ),
            is_local=True,
        ),
    )

    assert result.feasible

    medium = result.queue_results[1]

    # 12.24 us non-preemptive blocking
    # 12.24 us packetization shift
    # 24.00 us burst transmission
    # --------------------------------
    # 48.48 us total
    assert isclose(
        medium.bounds.delay_bound_s,
        0.00004848,
        rel_tol=1e-8,
    )

    assert isclose(
        medium.bounds.backlog_bound_bits,
        kilobytes(3.306),
        rel_tol=1e-8,
    )


def make_many_input_flows(
    count: int,
) -> QueueState:
    return QueueState(
        inputs=tuple(
            InputLinkTraffic(
                input_link_id=f"input-{index}",
                input_link_rate_bps=mbps(1_000),
                input_link_max_packet_bits=(
                    bytes_to_bits(1_530)
                ),
                arrival=TokenBucket(
                    rate_bps=mbps(1),
                    burst_bits=kilobytes(5),
                ),
            )
            for index in range(count)
        )
    )


def test_20_input_flows_overflow_after_packetization() -> None:
    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
    )

    states = empty_states()

    states[2] = make_many_input_flows(
        count=20
    )

    bounds = validator.bounds_for_queue(
        states=states,
        target_priority=2,
    )

    assert bounds.stable

    assert isclose(
        bounds.backlog_bound_bits,
        kilobytes(98.125995995996),
        rel_tol=1e-8,
    )
    assert (
        bounds.backlog_bound_bits
        > kilobytes(97)
    )


def test_21_input_flows_overflow_97_kb() -> None:
    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
    )

    states = empty_states()

    states[2] = make_many_input_flows(
        count=21
    )

    bounds = validator.bounds_for_queue(
        states=states,
        target_priority=2,
    )

    assert bounds.stable

    assert isclose(
        bounds.backlog_bound_bits,
        kilobytes(103.12946946946948),
        rel_tol=1e-8,
    )

    assert (
        bounds.backlog_bound_bits
        > kilobytes(97)
    )


def test_high_priority_flow_can_break_low_queue() -> None:
    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
    )

    states = empty_states()

    states[2] = QueueState(
        inputs=(
            InputLinkTraffic(
                input_link_id="low-input",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucket(
                    rate_bps=mbps(350),
                    burst_bits=kilobytes(3),
                ),
            ),
        )
    )

    result = validator.evaluate_candidate(
        current_states=states,
        candidate_priority=0,
        candidate=InputLinkTraffic(
            input_link_id="high-input",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=mbps(700),
                burst_bits=kilobytes(3),
            ),
        ),
    )

    assert result.queue_results[0].feasible

    assert not (
        result.queue_results[2]
        .bounds.stable
    )

    assert not result.feasible


def test_empty_low_queue_reports_residual_rate_headroom() -> None:
    states = empty_states()
    states[0] = QueueState(
        inputs=(
            InputLinkTraffic(
                input_link_id="high-input",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucket(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=True,
            ),
        )
    )

    bounds = StrictPriorityDNCValidator(
        make_three_queue_port()
    ).bounds_for_queue(
        states,
        2,
    )

    assert bounds.stable
    assert bounds.delay_bound_s == 0.0
    assert bounds.backlog_bound_bits == 0.0
    assert (
        bounds.long_term_service_rate_bps
        == mbps(900)
    )
