from math import isclose

import pytest

from verifier import (
    InputLinkTraffic,
    PortConfig,
    QueueConfig,
    QueueState,
    StrictPriorityDNCValidator,
    TokenBucket,
    ValidatorSemanticProfile,
    bytes_to_bits,
    kilobytes,
    mbps,
)
from verifier.api import (
    DNCValidatorService,
    FlowSpec,
    LinkSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueuePathSpec,
    QueueSpec,
    TokenBucketSpec,
    TopologySpec,
    ValidationRequest,
)
from verifier.engine.strict_priority import (
    collapse_to_least_latency,
)
from verifier.interface.curves import (
    LinearSegment,
    PiecewiseLinearCurve,
)


RATE_BPS = mbps(1_000)
PACKET_BITS = bytes_to_bits(1_530)


def one_queue_port() -> PortConfig:
    return PortConfig(
        link_rate_bps=RATE_BPS,
        processing_overhead_s=0.0,
        max_packet_bits=PACKET_BITS,
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=1.0,
                buffer_bits=1e12,
            ),
        ),
    )


def test_theory_tight_allows_finite_equal_rate_bounds() -> None:
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local",
                    input_link_rate_bps=RATE_BPS,
                    arrival=TokenBucket(
                        rate_bps=RATE_BPS,
                        burst_bits=0.0,
                    ),
                    is_local=True,
                ),
            )
        )
    }

    theory = StrictPriorityDNCValidator(
        one_queue_port(),
        ValidatorSemanticProfile.THEORY_TIGHT,
    ).bounds_for_queue(states, 0)
    compat = StrictPriorityDNCValidator(
        one_queue_port(),
        ValidatorSemanticProfile.CHAMELEON_COMPAT,
    ).bounds_for_queue(states, 0)

    assert theory.stable
    assert isclose(
        theory.delay_bound_s,
        PACKET_BITS / RATE_BPS,
        rel_tol=1e-9,
    )
    assert not compat.stable


def test_theory_rejects_any_positive_asymptotic_rate_excess() -> None:
    config = PortConfig(
        link_rate_bps=1.0,
        processing_overhead_s=0.0,
        max_packet_bits=0.001,
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=1.0,
                buffer_bits=1.0,
            ),
        ),
    )
    validator = StrictPriorityDNCValidator(
        config,
        "theory_tight",
    )
    bounds = validator.bounds_for_queue(
        {
            0: QueueState(
                inputs=(
                    InputLinkTraffic(
                        input_link_id="local",
                        input_link_rate_bps=1.0,
                        arrival=TokenBucket(
                            rate_bps=1.0 + 5e-13,
                            burst_bits=0.0,
                        ),
                        is_local=True,
                    ),
                )
            )
        },
        0,
    )

    assert not bounds.stable
    assert not validator.resource_limit_ok(
        1.0 + 5e-13,
        1.0,
    )


def test_tiny_positive_rate_is_not_rounded_to_empty_traffic() -> None:
    config = PortConfig(
        link_rate_bps=1.0,
        processing_overhead_s=0.0,
        max_packet_bits=0.001,
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=1.0,
                buffer_bits=1.0,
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
                    InputLinkTraffic(
                        input_link_id="local",
                        input_link_rate_bps=1.0,
                        arrival=TokenBucket(
                            rate_bps=5e-13,
                            burst_bits=0.0,
                        ),
                        is_local=True,
                    ),
                )
            )
        },
        0,
    )

    assert bounds.stable
    assert bounds.long_term_arrival_rate_bps == 5e-13
    assert bounds.delay_bound_s == 0.001


def test_tiny_positive_burst_is_not_accepted_at_zero_service() -> None:
    config = PortConfig(
        link_rate_bps=1.0,
        processing_overhead_s=0.0,
        max_packet_bits=0.001,
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=1.0,
                buffer_bits=1.0,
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
                    InputLinkTraffic(
                        input_link_id="local",
                        input_link_rate_bps=1.0,
                        arrival=TokenBucket(
                            rate_bps=0.0,
                            burst_bits=5e-13,
                        ),
                        is_local=True,
                    ),
                )
            )
        },
        0,
    )

    assert bounds.stable
    assert bounds.delay_bound_s > 0.001
    assert bounds.backlog_bound_bits == 5e-13


def test_compat_uses_blanket_two_packet_latency() -> None:
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local",
                    input_link_rate_bps=RATE_BPS,
                    arrival=TokenBucket(
                        rate_bps=0.0,
                        burst_bits=kilobytes(3),
                    ),
                    is_local=True,
                ),
            )
        )
    }

    theory = StrictPriorityDNCValidator(
        one_queue_port(),
        "theory_tight",
    ).bounds_for_queue(states, 0)
    compat = StrictPriorityDNCValidator(
        one_queue_port(),
        "chameleon_compat",
    ).bounds_for_queue(states, 0)

    assert isclose(
        theory.delay_bound_s,
        (kilobytes(3) + PACKET_BITS)
        / RATE_BPS,
        rel_tol=1e-9,
    )
    assert isclose(
        compat.delay_bound_s,
        (kilobytes(3) + 2 * PACKET_BITS)
        / RATE_BPS,
        rel_tol=1e-9,
    )


def test_compat_preserves_strict_resource_boundaries() -> None:
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local",
                    input_link_rate_bps=RATE_BPS,
                    arrival=TokenBucket(
                        rate_bps=0.0,
                        burst_bits=kilobytes(3),
                    ),
                    is_local=True,
                ),
            )
        )
    }
    theory = StrictPriorityDNCValidator(
        one_queue_port(),
        "theory_tight",
    )
    compat = StrictPriorityDNCValidator(
        one_queue_port(),
        "chameleon_compat",
    )
    theory_bounds = theory.bounds_for_queue(states, 0)
    compat_bounds = compat.bounds_for_queue(states, 0)

    assert theory.resource_limit_ok(
        theory_bounds.delay_bound_s,
        theory_bounds.delay_bound_s,
    )
    assert not compat.resource_limit_ok(
        compat_bounds.delay_bound_s,
        compat_bounds.delay_bound_s,
    )


def test_least_latency_collapse_uses_first_positive_slope() -> None:
    full_service = PiecewiseLinearCurve(
        segments=(
            LinearSegment(0.0, 1.0, 0.0, 0.0),
            LinearSegment(1.0, 2.0, 2.0, -2.0),
            LinearSegment(2.0, None, 5.0, -8.0),
        )
    )

    collapsed = collapse_to_least_latency(
        full_service
    )

    assert collapsed.breakpoints_s == (1.0,)
    assert collapsed.long_term_slope_bps == 2.0
    assert collapsed.value_at(3.0) == 4.0
    assert full_service.value_at(3.0) == 7.0


def test_compat_recursively_collapses_higher_priority_service() -> None:
    config = PortConfig(
        link_rate_bps=RATE_BPS,
        processing_overhead_s=0.0,
        max_packet_bits=PACKET_BITS,
        queues=(
            QueueConfig("high", 0, 1.0, 1e12),
            QueueConfig("low", 1, 1.0, 1e12),
        ),
    )
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="transit",
                    input_link_rate_bps=mbps(500),
                    input_link_max_packet_bits=(
                        PACKET_BITS
                    ),
                    arrival=TokenBucket(
                        rate_bps=mbps(100),
                        burst_bits=kilobytes(100),
                    ),
                ),
            )
        ),
        1: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="local",
                    input_link_rate_bps=RATE_BPS,
                    arrival=TokenBucket(
                        rate_bps=mbps(600),
                        burst_bits=kilobytes(1),
                    ),
                    is_local=True,
                ),
            )
        ),
    }

    theory = StrictPriorityDNCValidator(
        config,
        "theory_tight",
    ).bounds_for_queue(states, 1)
    compat = StrictPriorityDNCValidator(
        config,
        "chameleon_compat",
    ).bounds_for_queue(states, 1)

    assert theory.stable
    assert theory.long_term_service_rate_bps == mbps(
        900
    )
    assert not compat.stable
    assert compat.long_term_service_rate_bps == mbps(
        500
    )


def test_service_threads_profile_to_network_engine() -> None:
    topology = TopologySpec(
        links=(
            LinkSpec(
                link_id="A-B",
                source="A",
                destination="B",
                link_rate_bps=RATE_BPS,
                processing_overhead_s=0.0,
                max_packet_bits=PACKET_BITS,
                queues=(
                    QueueSpec(
                        queue_id="q0",
                        priority=0,
                        delay_budget_s=0.000040,
                        buffer_bits=1e12,
                    ),
                ),
            ),
        )
    )
    request = ValidationRequest(
        state=NetworkStateSnapshot(),
        flow=FlowSpec(
            flow_id="f",
            source="A",
            destination="B",
            arrival=TokenBucketSpec(
                rate_bps=0.0,
                burst_bits=kilobytes(3),
            ),
            deadline_s=1.0,
        ),
        path=QueuePathSpec(
            hops=(QueueHopSpec("A-B", 0),)
        ),
    )

    theory_service = DNCValidatorService(
        topology
    )
    compat_service = DNCValidatorService(
        topology,
        semantic_profile="chameleon_compat",
    )

    assert (
        theory_service.semantic_profile
        is ValidatorSemanticProfile.THEORY_TIGHT
    )
    assert theory_service.validate(request).feasible
    assert not compat_service.validate(request).feasible


def test_unknown_semantic_profile_is_rejected() -> None:
    with pytest.raises(
        ValueError,
        match="unknown DNC semantic profile",
    ):
        StrictPriorityDNCValidator(
            one_queue_port(),
            "not-a-profile",
        )
