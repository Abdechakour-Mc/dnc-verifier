"""
End-to-end traffic admission verification against the standalone DNC verifier.

Run from the repository root:

    PYTHONPATH=src python3 examples/verifier/admission_loop.py

The verifier never stores anything. This script therefore plays the role of the
caller's own state manager: it owns the committed snapshot, asks the verifier
whether one more flow is safe, and commits the returned delta only when the
answer is "accepted".
"""

from __future__ import annotations

from verifier.api import (
    CommittedFlowSpec,
    DNCStateReplayAuditor,
    DNCValidatorService,
    FlowSpec,
    LinkSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueuePathSpec,
    QueueSpec,
    QueueTrafficAggregate,
    StateDelta,
    StateReplayAuditRequest,
    TokenBucketSpec,
    TopologySpec,
    ValidationRequest,
)

GIGABIT_BPS = 1_000_000_000.0
MTU_BITS = 12_240.0
BUFFER_BITS = 776_000.0


def build_topology() -> TopologySpec:
    """A three-node line A -> B -> C with three strict-priority queues."""

    def queues() -> tuple[QueueSpec, ...]:
        return (
            QueueSpec(
                queue_id="high",
                priority=0,
                delay_budget_s=0.000_5,
                buffer_bits=BUFFER_BITS,
            ),
            QueueSpec(
                queue_id="medium",
                priority=1,
                delay_budget_s=0.001,
                buffer_bits=BUFFER_BITS,
            ),
            QueueSpec(
                queue_id="low",
                priority=2,
                delay_budget_s=0.002,
                buffer_bits=BUFFER_BITS,
            ),
        )

    def link(
        link_id: str,
        source: str,
        destination: str,
    ) -> LinkSpec:
        return LinkSpec(
            link_id=link_id,
            source=source,
            destination=destination,
            link_rate_bps=GIGABIT_BPS,
            processing_overhead_s=0.0,
            max_packet_bits=MTU_BITS,
            queues=queues(),
        )

    return TopologySpec(
        links=(
            link("A-B", "A", "B"),
            link("B-C", "B", "C"),
        )
    )


def apply_delta(
    state: NetworkStateSnapshot,
    delta: StateDelta,
) -> NetworkStateSnapshot:
    """
    Commit an accepted decision into the caller's own snapshot.

    Every field is copied verbatim. The verifier re-derives ingress identity
    and capacity from the topology on the next request and rejects any
    aggregate that disagrees with it, so rewriting these values here would
    only produce an ``invalid_request``.
    """

    added: list[QueueTrafficAggregate] = []

    for operation in delta.operations:
        if operation.operation != "add":
            raise NotImplementedError(
                "this example only commits additive reservations; "
                f"received {operation.operation!r}"
            )

        added.append(
            QueueTrafficAggregate(
                link_id=operation.link_id,
                priority=operation.priority,
                input_link_id=operation.input_link_id,
                input_link_rate_bps=operation.input_link_rate_bps,
                arrival=operation.arrival,
                is_local=operation.is_local,
            )
        )

    return NetworkStateSnapshot(
        queue_traffic=state.queue_traffic + tuple(added)
    )


def offered_flows() -> tuple[tuple[FlowSpec, QueuePathSpec], ...]:
    """A saturating sequence of identical 100 Mbps requests from A to C."""

    path = QueuePathSpec(
        hops=(
            QueueHopSpec(link_id="A-B", priority=1),
            QueueHopSpec(link_id="B-C", priority=1),
        )
    )

    return tuple(
        (
            FlowSpec(
                flow_id=f"flow-{index:02d}",
                source="A",
                destination="C",
                arrival=TokenBucketSpec(
                    rate_bps=100_000_000.0,
                    burst_bits=24_000.0,
                ),
                deadline_s=0.003,
            ),
            path,
        )
        for index in range(1, 13)
    )


def main() -> None:
    topology = build_topology()
    service = DNCValidatorService(topology)

    print(f"engine semantics : {service.semantic_profile.value}")
    print(f"topology sha256  : {service.topology_sha256[:16]}...")
    print()

    state = NetworkStateSnapshot()
    committed: list[CommittedFlowSpec] = []

    for flow, path in offered_flows():
        response = service.validate(
            ValidationRequest(
                state=state,
                flow=flow,
                path=path,
                request_id=flow.flow_id,
            )
        )

        if response.status == "accepted":
            # The snapshot only changes because this caller chose to commit.
            state = apply_delta(state, response.state_delta)
            committed.append(
                CommittedFlowSpec(flow=flow, path=path)
            )

            delay_us = response.guaranteed_delay_s * 1e6
            print(
                f"{flow.flow_id}  accepted  "
                f"guaranteed delay {delay_us:7.2f} us  "
                f"deadline {flow.deadline_s * 1e6:7.2f} us"
            )
        else:
            failure = response.failure
            print(
                f"{flow.flow_id}  {response.status}  "
                f"{failure.kind}: {failure.message}"
            )

    print()
    print(f"admitted {len(committed)} of {len(offered_flows())} flows")
    print()

    report_headroom(service, state)
    audit(topology, committed, state)


def report_headroom(
    service: DNCValidatorService,
    state: NetworkStateSnapshot,
) -> None:
    """Read-only queue pressure for the committed snapshot."""

    print("queue headroom for the committed state")
    print(
        f"  {'link':6} {'prio':>4} "
        f"{'arrival Mbps':>13} {'service Mbps':>13} "
        f"{'delay us':>9} {'budget us':>10}"
    )

    for report in service.inspect_state(state=state):
        if report.arrival_rate_bps == 0.0:
            continue

        delay_us = (
            "inf"
            if report.delay_bound_s is None
            else f"{report.delay_bound_s * 1e6:.2f}"
        )

        print(
            f"  {report.link_id:6} {report.priority:>4} "
            f"{report.arrival_rate_bps / 1e6:>13.1f} "
            f"{report.service_rate_bps / 1e6:>13.1f} "
            f"{delay_us:>9} "
            f"{report.delay_budget_s * 1e6:>10.2f}"
        )

    print()


def audit(
    topology: TopologySpec,
    committed: list[CommittedFlowSpec],
    claimed_state: NetworkStateSnapshot,
) -> None:
    """
    Prove the claimed snapshot is exactly what the committed flows imply.

    The auditor is given only the flow contracts and their paths. It rebuilds
    the reservations itself, so a state manager that drifted, double-counted, or
    silently dropped a reservation cannot pass.
    """

    response = DNCStateReplayAuditor(topology).audit(
        StateReplayAuditRequest(
            committed_flows=tuple(committed),
            claimed_state=claimed_state,
            request_id="final-ledger",
        )
    )

    print(f"replay audit     : {response.status}")

    for failure in response.failures:
        print(f"  {failure.kind}: {failure.message}")


if __name__ == "__main__":
    main()
