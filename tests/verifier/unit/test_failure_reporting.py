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


def make_three_queue_port(
    *,
    high_delay_ms: float = 0.5,
) -> PortConfig:
    return PortConfig(
        link_rate_bps=mbps(1_000),
        processing_overhead_s=0.0,
        max_packet_bits=bytes_to_bits(1_530),
        queues=(
            QueueConfig(
                queue_id="high",
                priority=0,
                delay_budget_s=milliseconds(
                    high_delay_ms
                ),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="medium",
                priority=1,
                delay_budget_s=milliseconds(5),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="low",
                priority=2,
                delay_budget_s=milliseconds(24),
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


def test_reports_delay_violation() -> None:
    validator = StrictPriorityDNCValidator(
        make_three_queue_port(
            high_delay_ms=0.01,
        )
    )

    result = validator.evaluate_candidate(
        current_states=empty_states(),
        candidate_priority=0,
        candidate=InputLinkTraffic(
            input_link_id="host-A",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=mbps(100),
                burst_bits=kilobytes(3),
            ),
            is_local=True,
        ),
    )

    failure = result.first_failure

    assert not result.feasible
    assert failure is not None

    assert failure.queue.priority == 0

    assert (
        failure.primary_failure
        == "delay_violation"
    )

    assert failure.delay_excess_s > 0

    assert (
        failure.buffer_excess_bits
        == 0
    )


def test_reports_buffer_violation() -> None:
    states = empty_states()

    states[2] = QueueState(
        inputs=tuple(
            InputLinkTraffic(
                input_link_id=f"input-{index}",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucket(
                    rate_bps=mbps(1),
                    burst_bits=kilobytes(5),
                ),
            )
            for index in range(20)
        )
    )

    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
    )

    result = validator.evaluate_candidate(
        current_states=states,
        candidate_priority=2,
        candidate=InputLinkTraffic(
            input_link_id="input-20",
            input_link_rate_bps=mbps(1_000),
            arrival=TokenBucket(
                rate_bps=mbps(1),
                burst_bits=kilobytes(5),
            ),
        ),
    )

    failure = result.first_failure

    assert not result.feasible
    assert failure is not None

    assert failure.queue.priority == 2

    assert (
        failure.primary_failure
        == "buffer_violation"
    )

    assert failure.buffer_excess_bits > 0

    assert (
        failure.delay_excess_s
        == 0
    )


def test_reports_lower_priority_rate_instability() -> None:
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

    validator = StrictPriorityDNCValidator(
        make_three_queue_port()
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

    failure = result.first_failure

    assert not result.feasible
    assert failure is not None

    assert failure.queue.priority == 2

    assert (
        failure.primary_failure
        == "rate_instability"
    )

    assert isclose(
        failure.rate_excess_bps,
        mbps(50),
        rel_tol=1e-9,
    )
