from __future__ import annotations

from math import isclose
from random import Random

from verifier import (
    InputLinkTraffic,
    PortConfig,
    QueueConfig,
    QueueState,
    StrictPriorityDNCValidator,
    TokenBucket,
)
from verifier.interface.curves import (
    vertical_shift_down,
)


def _traffic(
    *,
    rate_bps: float,
    burst_bits: float,
) -> InputLinkTraffic:
    return InputLinkTraffic(
        input_link_id="local",
        input_link_rate_bps=10_000_000_000.0,
        arrival=TokenBucket(
            rate_bps=rate_bps,
            burst_bits=burst_bits,
        ),
        is_local=True,
    )


def test_single_queue_matches_rate_latency_closed_form_vectors() -> None:
    """
    Independently check alpha=b+rt against beta=R[t-T]+.

    For r <= R:

        delay = T + b/R
        backlog = b + rT

    The theory profile's packet-service correction contributes L/R to T.
    """

    random = Random(20_260_726)
    for vector in range(100):
        rate = random.uniform(
            10_000_000.0,
            10_000_000_000.0,
        )
        packet_bits = random.uniform(
            512.0,
            72_000.0,
        )
        processing_s = random.uniform(
            0.0,
            0.0001,
        )
        arrival_rate = rate * random.random()
        if vector == 0:
            # Exercise the mathematically finite zero-margin case.
            arrival_rate = rate
        burst = random.uniform(
            1.0,
            1_000_000.0,
        )
        config = PortConfig(
            link_rate_bps=rate,
            processing_overhead_s=processing_s,
            max_packet_bits=packet_bits,
            queues=(
                QueueConfig(
                    "q0",
                    0,
                    10.0,
                    1e20,
                ),
            ),
        )
        bounds = StrictPriorityDNCValidator(
            config,
            "theory_tight",
        ).bounds_for_queue(
            {
                0: QueueState(
                    inputs=(
                        _traffic(
                            rate_bps=arrival_rate,
                            burst_bits=burst,
                        ),
                    )
                )
            },
            0,
        )

        packet_latency_s = (
            processing_s
            + packet_bits / rate
        )
        assert bounds.stable
        assert isclose(
            bounds.delay_bound_s,
            packet_latency_s
            + burst / rate,
            rel_tol=2e-12,
            abs_tol=1e-15,
        )
        assert isclose(
            bounds.backlog_bound_bits,
            burst
            + arrival_rate * packet_latency_s,
            rel_tol=2e-12,
            abs_tol=1e-6,
        )


def test_low_priority_matches_strict_priority_closed_form_vectors() -> None:
    """
    Check a two-class local strict-priority server independently.

    Removing alpha_h=b_h+r_h*t from C[t-T]+ gives a rate-latency
    lower-class service with:

        R_l = C-r_h
        T_l = (C*T+b_h)/(C-r_h)

    Packet service then adds L/R_l to the latency.
    """

    random = Random(20_261_113)
    for _ in range(60):
        capacity = random.uniform(
            100_000_000.0,
            10_000_000_000.0,
        )
        packet_bits = random.uniform(
            512.0,
            72_000.0,
        )
        processing_s = random.uniform(
            0.0,
            0.00005,
        )
        high_rate = capacity * random.uniform(
            0.01,
            0.65,
        )
        residual_rate = capacity - high_rate
        low_rate = residual_rate * random.uniform(
            0.0,
            1.0,
        )
        high_burst = random.uniform(
            1.0,
            500_000.0,
        )
        low_burst = random.uniform(
            1.0,
            500_000.0,
        )
        config = PortConfig(
            link_rate_bps=capacity,
            processing_overhead_s=processing_s,
            max_packet_bits=packet_bits,
            queues=(
                QueueConfig(
                    "high",
                    0,
                    10.0,
                    1e20,
                ),
                QueueConfig(
                    "low",
                    1,
                    10.0,
                    1e20,
                ),
            ),
        )
        bounds = StrictPriorityDNCValidator(
            config,
            "theory_tight",
        ).bounds_for_queue(
            {
                0: QueueState(
                    inputs=(
                        _traffic(
                            rate_bps=high_rate,
                            burst_bits=high_burst,
                        ),
                    )
                ),
                1: QueueState(
                    inputs=(
                        _traffic(
                            rate_bps=low_rate,
                            burst_bits=low_burst,
                        ),
                    )
                ),
            },
            1,
        )

        leftover_latency_s = (
            capacity * processing_s
            + high_burst
            + packet_bits
        ) / residual_rate
        assert bounds.stable
        assert isclose(
            bounds.long_term_service_rate_bps,
            residual_rate,
            rel_tol=2e-15,
            abs_tol=1e-6,
        )
        assert isclose(
            bounds.delay_bound_s,
            leftover_latency_s
            + low_burst / residual_rate,
            rel_tol=3e-12,
            abs_tol=1e-15,
        )
        assert isclose(
            bounds.backlog_bound_bits,
            low_burst
            + low_rate * leftover_latency_s,
            rel_tol=3e-12,
            abs_tol=1e-5,
        )


def test_high_priority_pays_one_blocker_and_one_packet_service() -> None:
    capacity = 1_000_000_000.0
    packet_bits = 12_240.0
    processing_s = 2e-6
    burst = 24_000.0
    arrival_rate = 100_000_000.0
    config = PortConfig(
        link_rate_bps=capacity,
        processing_overhead_s=processing_s,
        max_packet_bits=packet_bits,
        queues=(
            QueueConfig(
                "high",
                0,
                1.0,
                1e12,
            ),
            QueueConfig(
                "low",
                1,
                1.0,
                1e12,
            ),
        ),
    )
    bounds = StrictPriorityDNCValidator(
        config,
        "theory_tight",
    ).bounds_for_queue(
        {
            0: QueueState(
                inputs=(
                    _traffic(
                        rate_bps=arrival_rate,
                        burst_bits=burst,
                    ),
                )
            ),
            1: QueueState.empty(),
        },
        0,
    )

    latency_s = (
        processing_s
        + 2.0 * packet_bits / capacity
    )
    assert bounds.stable
    assert isclose(
        bounds.delay_bound_s,
        latency_s + burst / capacity,
        rel_tol=1e-12,
    )
    assert isclose(
        bounds.backlog_bound_bits,
        burst + arrival_rate * latency_s,
        rel_tol=1e-12,
    )


def test_piecewise_bounds_dominate_dense_independent_time_samples() -> None:
    """
    Exercise shaped multi-input curves at times beyond the implementation's
    finite candidate set. A reported supremum must dominate every sampled
    horizontal and vertical deviation.
    """

    random = Random(20_260_914)
    checked = 0
    for _ in range(40):
        capacity = random.uniform(
            100_000_000.0,
            2_000_000_000.0,
        )
        packet_bits = random.uniform(
            4_000.0,
            72_000.0,
        )
        config = PortConfig(
            link_rate_bps=capacity,
            processing_overhead_s=random.uniform(
                0.0,
                0.00005,
            ),
            max_packet_bits=packet_bits,
            queues=(
                QueueConfig(
                    "high",
                    0,
                    10.0,
                    1e20,
                ),
                QueueConfig(
                    "low",
                    1,
                    10.0,
                    1e20,
                ),
            ),
        )
        states: dict[int, QueueState] = {}
        for priority in range(2):
            groups = tuple(
                InputLinkTraffic(
                    input_link_id=(
                        f"input-{priority}-{index}"
                    ),
                    input_link_rate_bps=random.uniform(
                        capacity * 0.25,
                        capacity * 1.5,
                    ),
                    input_link_max_packet_bits=(
                        packet_bits
                    ),
                    arrival=TokenBucket(
                        rate_bps=random.uniform(
                            0.0,
                            capacity * 0.12,
                        ),
                        burst_bits=random.uniform(
                            1.0,
                            1_000_000.0,
                        ),
                    ),
                    is_local=False,
                )
                for index in range(3)
            )
            states[priority] = QueueState(
                inputs=groups
            )

        validator = StrictPriorityDNCValidator(
            config,
            "theory_tight",
        )
        for priority in range(2):
            bounds = validator.bounds_for_queue(
                states,
                priority,
            )
            if not bounds.stable:
                continue

            arrival = (
                validator._queue_arrival_curve(  # noqa: SLF001
                    states,
                    priority,
                )
            )
            service = vertical_shift_down(
                validator._residual_service_curve(  # noqa: SLF001
                    states,
                    priority,
                ),
                packet_bits,
            )
            sample_times = {
                0.0,
                *arrival.breakpoints_s,
                *service.breakpoints_s,
            }
            for exponent in range(-10, 1):
                scale = 10.0**exponent
                sample_times.update(
                    scale * step / 10.0
                    for step in range(1, 11)
                )

            sampled_delay = 0.0
            sampled_backlog = 0.0
            for time_s in sample_times:
                arrival_bits = arrival.value_at(
                    time_s
                )
                service_time_s = (
                    service.inverse_at_least(
                        arrival_bits
                    )
                )
                sampled_delay = max(
                    sampled_delay,
                    service_time_s - time_s,
                )
                sampled_backlog = max(
                    sampled_backlog,
                    arrival_bits
                    - service.value_at(time_s),
                )

            assert (
                bounds.delay_bound_s
                + 1e-12
                >= sampled_delay
            )
            assert (
                bounds.backlog_bound_bits
                + 1e-6
                >= sampled_backlog
            )
            checked += 1

    assert checked >= 40
