"""
Golden tests ported from the official ECES-DNM Java reference test:

    src/test/java/de/tum/ei/lkn/eces/dnm/ModelsTest.java
    detServTBMSuppMaterialTest()

The Java test uses one 1 Gbit/s output link, three strict-priority
queues, TBM delay budgets of 1.74 ms, 6.6 ms, and 11.22 ms, and
300,000-byte queue buffers.

Its expected decisions are:

1. Existing high-priority flow: accepted in q0.
2. Existing medium-priority flow: accepted in q1.
3. Existing low-priority flow: accepted in q2.
4. Candidate f1: rejected from q1 because it invalidates q2.
5. Candidate f2: accepted in q1.

The reference Java code stores rates in bytes/s and bursts in bytes.
This Python project stores rates in bits/s and bursts in bits, so the
values below are converted at the test boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

from verifier import (
    InputLinkTraffic,
    PortConfig,
    QueueConfig,
    QueueState,
    StrictPriorityDNCValidator,
    TokenBucket,
    ValidatorSemanticProfile,
    bytes_to_bits,
    mbps,
    milliseconds,
)
from verifier.engine.arrival_curves import add_flow_to_queue_state


@dataclass(frozen=True, slots=True)
class ReferenceFlow:
    name: str
    priority: int
    rate_mbps: float
    burst_bytes: float


def make_reference_port() -> PortConfig:
    return PortConfig(
        link_rate_bps=mbps(1_000),
        processing_overhead_s=0.0,
        max_packet_bits=bytes_to_bits(1_530),
        queues=(
            QueueConfig(
                queue_id="q0",
                priority=0,
                delay_budget_s=milliseconds(1.74),
                buffer_bits=bytes_to_bits(300_000),
            ),
            QueueConfig(
                queue_id="q1",
                priority=1,
                delay_budget_s=milliseconds(6.6),
                buffer_bits=bytes_to_bits(300_000),
            ),
            QueueConfig(
                queue_id="q2",
                priority=2,
                delay_budget_s=milliseconds(11.22),
                buffer_bits=bytes_to_bits(300_000),
            ),
        ),
    )


def empty_states() -> dict[int, QueueState]:
    return {
        0: QueueState.empty(),
        1: QueueState.empty(),
        2: QueueState.empty(),
    }


def candidate_for(flow: ReferenceFlow) -> InputLinkTraffic:
    # All flows originate at the source of this one-link scenario,
    # so the first modeled queue sees local traffic.
    return InputLinkTraffic(
        input_link_id="reference-link",
        input_link_rate_bps=mbps(1_000),
        arrival=TokenBucket(
            rate_bps=mbps(flow.rate_mbps),
            burst_bits=bytes_to_bits(flow.burst_bytes),
        ),
        is_local=True,
    )


def make_java_compat_validator() -> StrictPriorityDNCValidator:
    """Pin golden vectors to the released ECES-DNM semantics."""

    return StrictPriorityDNCValidator(
        make_reference_port(),
        semantic_profile=(
            ValidatorSemanticProfile.CHAMELEON_COMPAT
        ),
    )


def admit(
    validator: StrictPriorityDNCValidator,
    states: dict[int, QueueState],
    flow: ReferenceFlow,
) -> dict[int, QueueState]:
    candidate = candidate_for(flow)

    result = validator.evaluate_candidate(
        current_states=states,
        candidate_priority=flow.priority,
        candidate=candidate,
    )

    assert result.feasible, (
        f"Reference flow {flow.name!r} should be accepted, "
        f"but failed priorities were {result.failed_priorities}"
    )

    updated = dict(states)
    updated[flow.priority] = add_flow_to_queue_state(
        state=updated[flow.priority],
        candidate=candidate,
    )
    return updated


def test_chameleon_compat_official_tbm_accept_reject_sequence() -> None:
    """Reproduce the official Java TBM admission sequence."""

    validator = make_java_compat_validator()
    states = empty_states()

    existing_high = ReferenceFlow(
        name="existing-high",
        priority=0,
        rate_mbps=322,
        burst_bytes=186_000,
    )
    existing_medium = ReferenceFlow(
        name="existing-medium",
        priority=1,
        rate_mbps=275,
        burst_bytes=195_000,
    )
    existing_low = ReferenceFlow(
        name="existing-low",
        priority=2,
        rate_mbps=93,
        burst_bytes=90_000,
    )

    states = admit(validator, states, existing_high)
    states = admit(validator, states, existing_medium)
    states = admit(validator, states, existing_low)

    # Exact reservation values expected by the Java reference test.
    assert states[0].raw_arrival == TokenBucket(
        rate_bps=mbps(322),
        burst_bits=bytes_to_bits(186_000),
    )
    assert states[1].raw_arrival == TokenBucket(
        rate_bps=mbps(275),
        burst_bits=bytes_to_bits(195_000),
    )
    assert states[2].raw_arrival == TokenBucket(
        rate_bps=mbps(93),
        burst_bits=bytes_to_bits(90_000),
    )

    f1 = ReferenceFlow(
        name="f1",
        priority=1,
        rate_mbps=81,
        burst_bytes=5_500,
    )

    state_before_f1 = states
    f1_result = validator.evaluate_candidate(
        current_states=states,
        candidate_priority=f1.priority,
        candidate=candidate_for(f1),
    )

    assert not f1_result.feasible
    assert f1_result.failed_priorities == (2,)
    assert f1_result.queue_results[2].primary_failure == "delay_violation"

    # A failed tentative admission must not change the committed state.
    assert states is state_before_f1
    assert states[1].raw_arrival == TokenBucket(
        rate_bps=mbps(275),
        burst_bits=bytes_to_bits(195_000),
    )

    f2 = ReferenceFlow(
        name="f2",
        priority=1,
        rate_mbps=30,
        burst_bytes=15_000,
    )

    states = admit(validator, states, f2)

    assert states[1].raw_arrival == TokenBucket(
        rate_bps=mbps(305),
        burst_bits=bytes_to_bits(210_000),
    )


def test_chameleon_compat_reference_bounds_fit_allocations() -> None:
    """Check the three accepted baseline flows against their TBM limits."""

    validator = make_java_compat_validator()
    states = empty_states()

    states = admit(
        validator,
        states,
        ReferenceFlow("existing-high", 0, 322, 186_000),
    )
    states = admit(
        validator,
        states,
        ReferenceFlow("existing-medium", 1, 275, 195_000),
    )
    states = admit(
        validator,
        states,
        ReferenceFlow("existing-low", 2, 93, 90_000),
    )

    expected_delay_budgets_ms = {
        0: 1.74,
        1: 6.6,
        2: 11.22,
    }

    for priority, delay_budget_ms in expected_delay_budgets_ms.items():
        bounds = validator.bounds_for_queue(
            states=states,
            target_priority=priority,
        )

        assert bounds.stable
        assert bounds.delay_bound_s < milliseconds(delay_budget_ms)
        assert bounds.backlog_bound_bits < bytes_to_bits(300_000)
