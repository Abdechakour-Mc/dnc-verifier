from __future__ import annotations

import pytest

from verifier.api import (
    CommittedFlowSpec,
    DNCStateReplayAuditor,
    FlowSpec,
    LinkSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueuePathSpec,
    QueueSpec,
    QueueTrafficAggregate,
    StateReplayAuditRequest,
    TokenBucketSpec,
    TopologySpec,
)


LINK_RATE_BPS = 1_000_000_000.0
FLOW_RATE_BPS = 100_000_000.0
SOURCE_BURST_BITS = 20_000.0
QUEUE_DELAY_S = 0.001


def _queues() -> tuple[QueueSpec, ...]:
    return (
        QueueSpec(
            queue_id="best",
            priority=0,
            delay_budget_s=QUEUE_DELAY_S,
            buffer_bits=1_000_000_000.0,
        ),
    )


def _link(
    link_id: str,
    source: str,
    destination: str,
) -> LinkSpec:
    return LinkSpec(
        link_id=link_id,
        source=source,
        destination=destination,
        link_rate_bps=LINK_RATE_BPS,
        processing_overhead_s=0.0,
        max_packet_bits=12_240.0,
        queues=_queues(),
    )


def _topology() -> TopologySpec:
    return TopologySpec(
        links=(
            _link("A-B", "A", "B"),
            _link("B-C", "B", "C"),
            # A topologically valid, but wrong, alternative ingress to B.
            _link("X-B", "X", "B"),
            _link("B-A", "B", "A"),
        )
    )


def _flow(
    *,
    flow_id: str = "flow-1",
    rate_bps: float = FLOW_RATE_BPS,
    deadline_s: float = 0.003,
) -> FlowSpec:
    return FlowSpec(
        flow_id=flow_id,
        source="A",
        destination="C",
        arrival=TokenBucketSpec(
            rate_bps=rate_bps,
            burst_bits=SOURCE_BURST_BITS,
        ),
        deadline_s=deadline_s,
    )


def _path() -> QueuePathSpec:
    return QueuePathSpec(
        hops=(
            QueueHopSpec(
                link_id="A-B",
                priority=0,
            ),
            QueueHopSpec(
                link_id="B-C",
                priority=0,
            ),
        )
    )


def _committed(
    *,
    flow: FlowSpec | None = None,
    path: QueuePathSpec | None = None,
) -> CommittedFlowSpec:
    return CommittedFlowSpec(
        flow=flow or _flow(),
        path=path or _path(),
    )


def _aggregate(
    *,
    link_id: str,
    input_link_id: str,
    rate_bps: float,
    burst_bits: float,
    is_local: bool,
) -> QueueTrafficAggregate:
    return QueueTrafficAggregate(
        link_id=link_id,
        priority=0,
        input_link_id=input_link_id,
        input_link_rate_bps=LINK_RATE_BPS,
        arrival=TokenBucketSpec(
            rate_bps=rate_bps,
            burst_bits=burst_bits,
        ),
        is_local=is_local,
    )


def test_valid_replay_carries_source_burst_without_readding_it() -> None:
    second_hop_burst = (
        SOURCE_BURST_BITS
        + FLOW_RATE_BPS * QUEUE_DELAY_S
    )
    claimed_state = NetworkStateSnapshot(
        queue_traffic=(
            _aggregate(
                link_id="A-B",
                input_link_id="A-B",
                rate_bps=FLOW_RATE_BPS,
                burst_bits=SOURCE_BURST_BITS,
                is_local=True,
            ),
            # Two equivalent fragments deliberately exercise canonical
            # grouping rather than tuple-order/equality comparison.
            _aggregate(
                link_id="B-C",
                input_link_id="A-B",
                rate_bps=40_000_000.0,
                burst_bits=50_000.0,
                is_local=False,
            ),
            _aggregate(
                link_id="B-C",
                input_link_id="A-B",
                rate_bps=60_000_000.0,
                burst_bits=second_hop_burst - 50_000.0,
                is_local=False,
            ),
        )
    )

    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(_committed(),),
            claimed_state=claimed_state,
            request_id="audit-1",
        )
    )

    assert response.passed
    assert response.request_id == "audit-1"
    assert response.semantic_profile == "theory_tight"
    assert len(response.topology_sha256) == 64
    assert response.failures == ()
    assert (
        response.canonical_claimed_state
        == response.reconstructed_state
    )

    report = response.flow_reports[0]
    first, second = report.hops
    assert first.incoming_burst_bits == SOURCE_BURST_BITS
    assert first.outgoing_burst_bits == second_hop_burst
    assert second.incoming_burst_bits == second_hop_burst
    assert second.outgoing_burst_bits == (
        second_hop_burst
        + FLOW_RATE_BPS * QUEUE_DELAY_S
    )
    assert report.guaranteed_delay_s == 2 * QUEUE_DELAY_S
    assert report.deadline_met


def test_forged_but_topologically_valid_ingress_identity_mismatches() -> None:
    claimed_state = NetworkStateSnapshot(
        queue_traffic=(
            _aggregate(
                link_id="A-B",
                input_link_id="A-B",
                rate_bps=FLOW_RATE_BPS,
                burst_bits=SOURCE_BURST_BITS,
                is_local=True,
            ),
            # X-B really enters B, so aggregate-only validation accepts it.
            # Flow replay proves that this particular flow arrived via A-B.
            _aggregate(
                link_id="B-C",
                input_link_id="X-B",
                rate_bps=FLOW_RATE_BPS,
                burst_bits=(
                    SOURCE_BURST_BITS
                    + FLOW_RATE_BPS * QUEUE_DELAY_S
                ),
                is_local=False,
            ),
        )
    )

    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(_committed(),),
            claimed_state=claimed_state,
        )
    )

    assert not response.passed
    assert not any(
        failure.kind == "claimed_state_invalid"
        for failure in response.failures
    )
    mismatch_ingresses = {
        failure.input_link_id
        for failure in response.failures
        if failure.kind == "state_mismatch"
    }
    assert mismatch_ingresses == {"A-B", "X-B"}


def test_forged_tiny_underreservation_mismatches_exactly() -> None:
    second_hop_burst = (
        SOURCE_BURST_BITS
        + FLOW_RATE_BPS * QUEUE_DELAY_S
    )
    claimed_state = NetworkStateSnapshot(
        queue_traffic=(
            _aggregate(
                link_id="A-B",
                input_link_id="A-B",
                rate_bps=FLOW_RATE_BPS - 5e-5,
                burst_bits=SOURCE_BURST_BITS - 5e-9,
                is_local=True,
            ),
            _aggregate(
                link_id="B-C",
                input_link_id="A-B",
                rate_bps=FLOW_RATE_BPS - 5e-5,
                burst_bits=second_hop_burst - 5e-8,
                is_local=False,
            ),
        )
    )

    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(_committed(),),
            claimed_state=claimed_state,
        )
    )

    assert not response.passed
    mismatches = tuple(
        failure
        for failure in response.failures
        if failure.kind == "state_mismatch"
    )
    assert len(mismatches) == 2


@pytest.mark.parametrize(
    ("path", "message_fragment"),
    (
        (
            QueuePathSpec(
                hops=(
                    QueueHopSpec(
                        link_id="X-B",
                        priority=0,
                    ),
                    QueueHopSpec(
                        link_id="B-C",
                        priority=0,
                    ),
                )
            ),
            "disconnected",
        ),
        (
            QueuePathSpec(
                hops=(
                    QueueHopSpec(
                        link_id="A-B",
                        priority=1,
                    ),
                    QueueHopSpec(
                        link_id="B-C",
                        priority=0,
                    ),
                )
            ),
            "priority 1 does not exist",
        ),
        (
            QueuePathSpec(
                hops=(
                    QueueHopSpec(
                        link_id="A-B",
                        priority=0,
                    ),
                    QueueHopSpec(
                        link_id="B-A",
                        priority=0,
                    ),
                    QueueHopSpec(
                        link_id="A-B",
                        priority=0,
                    ),
                    QueueHopSpec(
                        link_id="B-C",
                        priority=0,
                    ),
                )
            ),
            "loop",
        ),
    ),
)
def test_invalid_paths_and_unknown_priorities_are_rejected(
    path: QueuePathSpec,
    message_fragment: str,
) -> None:
    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(
                _committed(path=path),
            ),
        )
    )

    assert not response.passed
    assert response.reconstructed_state == NetworkStateSnapshot()
    assert response.flow_reports == ()
    assert response.failures[0].kind == "invalid_path"
    assert message_fragment in response.failures[0].message


def test_duplicate_flow_ids_are_rejected_and_excluded_from_replay() -> None:
    duplicate = _committed()

    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(
                duplicate,
                duplicate,
            ),
        )
    )

    assert not response.passed
    assert response.reconstructed_state == NetworkStateSnapshot()
    assert response.flow_reports == ()
    assert len(response.failures) == 1
    assert response.failures[0].kind == "duplicate_flow_id"
    assert response.failures[0].flow_id == "flow-1"


def test_per_flow_deadline_violation_is_reported_after_replay() -> None:
    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(
                _committed(
                    flow=_flow(
                        deadline_s=0.0015
                    )
                ),
            ),
        )
    )

    assert not response.passed
    assert len(response.reconstructed_state.queue_traffic) == 2
    assert not response.flow_reports[0].deadline_met
    assert any(
        failure.kind == "deadline_violation"
        for failure in response.failures
    )


def test_reconstructed_final_state_is_checked_for_queue_feasibility() -> None:
    response = DNCStateReplayAuditor(
        _topology()
    ).audit(
        StateReplayAuditRequest(
            committed_flows=(
                _committed(
                    flow=_flow(
                        rate_bps=2_000_000_000.0
                    )
                ),
            ),
        )
    )

    assert not response.passed
    queue_failures = tuple(
        failure
        for failure in response.failures
        if failure.kind == "queue_violation"
    )
    assert queue_failures
    assert any(
        "rate_instability" in failure.failure_types
        for failure in queue_failures
    )
