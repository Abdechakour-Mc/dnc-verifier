from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from verifier.api import (
    API_VERSION,
    DNCValidatorService,
    FlowSpec,
    LinkSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueuePathSpec,
    QueueSpec,
    QueueTrafficAggregate,
    TokenBucketSpec,
    TopologySpec,
    ValidationRequest,
    validate_payload,
)
from verifier.interface.cli import (
    main as cli_main,
)
from verifier.engine.models import (
    bytes_to_bits,
    kilobytes,
    mbps,
    milliseconds,
)


def make_queue_specs() -> tuple[
    QueueSpec,
    ...
]:
    return (
        QueueSpec(
            queue_id="high",
            priority=0,
            delay_budget_s=milliseconds(0.5),
            buffer_bits=kilobytes(97),
        ),
        QueueSpec(
            queue_id="medium",
            priority=1,
            delay_budget_s=milliseconds(1.0),
            buffer_bits=kilobytes(97),
        ),
        QueueSpec(
            queue_id="low",
            priority=2,
            delay_budget_s=milliseconds(2.0),
            buffer_bits=kilobytes(97),
        ),
    )


def make_topology() -> TopologySpec:
    queues = make_queue_specs()

    return TopologySpec(
        links=(
            LinkSpec(
                link_id="A-B",
                source="A",
                destination="B",
                link_rate_bps=mbps(1_000),
                processing_overhead_s=0.0,
                max_packet_bits=bytes_to_bits(
                    1_530
                ),
                queues=queues,
            ),
            LinkSpec(
                link_id="B-C",
                source="B",
                destination="C",
                link_rate_bps=mbps(1_000),
                processing_overhead_s=0.0,
                max_packet_bits=bytes_to_bits(
                    1_530
                ),
                queues=queues,
            ),
        )
    )


def test_snapshot_shaping_uses_topology_ingress_mtu() -> None:
    queue = QueueSpec(
        queue_id="q0",
        priority=0,
        delay_budget_s=milliseconds(1),
        buffer_bits=kilobytes(500),
    )
    large_ingress_packet_bits = bytes_to_bits(
        9_000
    )
    topology = TopologySpec(
        links=(
            LinkSpec(
                link_id="A-B",
                source="A",
                destination="B",
                link_rate_bps=mbps(1_000),
                processing_overhead_s=0.0,
                max_packet_bits=(
                    large_ingress_packet_bits
                ),
                queues=(queue,),
            ),
            LinkSpec(
                link_id="B-C",
                source="B",
                destination="C",
                link_rate_bps=mbps(1_000),
                processing_overhead_s=0.0,
                max_packet_bits=bytes_to_bits(
                    1_530
                ),
                queues=(queue,),
            ),
        )
    )
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=0,
                input_link_id="A-B",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(20),
                ),
                is_local=False,
            ),
        )
    )

    report = next(
        item
        for item in DNCValidatorService(
            topology
        ).inspect_state(state=state)
        if item.link_id == "B-C"
    )

    assert (
        report.backlog_bound_bits
        == (
            large_ingress_packet_bits
            + bytes_to_bits(1_530)
        )
    )


def make_request(
    *,
    state: NetworkStateSnapshot | None = None,
    rate_mbps: float = 100,
    burst_kb: float = 3,
    priority: int = 1,
    deadline_ms: float = 3,
    request_id: str = "request-1",
) -> ValidationRequest:
    return ValidationRequest(
        request_id=request_id,
        state=(
            state
            or NetworkStateSnapshot()
        ),
        flow=FlowSpec(
            flow_id="flow-1",
            source="A",
            destination="C",
            arrival=TokenBucketSpec(
                rate_bps=mbps(
                    rate_mbps
                ),
                burst_bits=kilobytes(
                    burst_kb
                ),
            ),
            deadline_s=milliseconds(
                deadline_ms
            ),
        ),
        path=QueuePathSpec(
            hops=(
                QueueHopSpec(
                    link_id="A-B",
                    priority=priority,
                ),
                QueueHopSpec(
                    link_id="B-C",
                    priority=priority,
                ),
            )
        ),
    )


def test_typed_service_accepts_and_returns_only_delta() -> None:
    service = DNCValidatorService(
        make_topology()
    )

    response = service.validate(
        make_request()
    )

    assert response.status == "accepted"
    assert response.feasible

    assert response.failure is None
    assert response.state_delta is not None

    assert len(
        response.state_delta.operations
    ) == 2

    first, second = (
        response.state_delta.operations
    )

    assert first.operation == "add"
    assert first.flow_id == "flow-1"
    assert first.link_id == "A-B"
    assert first.priority == 1
    assert first.is_local

    assert (
        first.arrival.burst_bits
        == kilobytes(3)
    )

    assert second.link_id == "B-C"
    assert not second.is_local
    assert second.input_link_id == "A-B"

    assert (
        second.arrival.burst_bits
        == kilobytes(15.5)
    )


def test_service_does_not_mutate_input_snapshot() -> None:
    snapshot = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=2,
                input_link_id="A-B",
                input_link_rate_bps=mbps(
                    1_000
                ),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=False,
            ),
        )
    )

    before = copy.deepcopy(
        snapshot
    )

    service = DNCValidatorService(
        make_topology()
    )

    service.validate(
        make_request(
            state=snapshot
        )
    )

    assert snapshot == before


def test_state_rejects_spoofed_ingress_capacity() -> None:
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=2,
                input_link_id="A-B",
                input_link_rate_bps=mbps(1),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=False,
            ),
        )
    )

    response = DNCValidatorService(
        make_topology()
    ).validate(
        make_request(state=state)
    )

    assert response.status == "invalid_request"
    assert response.failure is not None
    assert "topology defines" in response.failure.message


def test_state_rejects_even_tiny_ingress_capacity_mismatch() -> None:
    topology_rate = mbps(1_000)
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=2,
                input_link_id="A-B",
                input_link_rate_bps=(
                    topology_rate - 0.0001
                ),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=False,
            ),
        )
    )

    response = DNCValidatorService(
        make_topology()
    ).validate(
        make_request(state=state)
    )

    assert response.status == "invalid_request"
    assert response.failure is not None
    assert "topology defines" in response.failure.message


def test_state_rejects_spoofed_local_flag() -> None:
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=2,
                input_link_id="A-B",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=True,
            ),
        )
    )

    response = DNCValidatorService(
        make_topology()
    ).validate(
        make_request(state=state)
    )

    assert response.status == "invalid_request"
    assert response.failure is not None
    assert "topology-derived value is False" in (
        response.failure.message
    )


def test_state_rejects_disconnected_ingress_link() -> None:
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="A-B",
                priority=2,
                input_link_id="B-C",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(3),
                ),
                is_local=False,
            ),
        )
    )

    response = DNCValidatorService(
        make_topology()
    ).validate(
        make_request(state=state)
    )

    assert response.status == "invalid_request"
    assert response.failure is not None
    assert "does not enter the source" in (
        response.failure.message
    )


def test_queue_rejection_contains_training_friendly_details() -> None:
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="B-C",
                priority=2,
                input_link_id="A-B",
                input_link_rate_bps=mbps(
                    1_000
                ),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(350),
                    burst_bits=kilobytes(3),
                ),
                is_local=False,
            ),
        )
    )

    service = DNCValidatorService(
        make_topology()
    )

    response = service.validate(
        make_request(
            state=state,
            rate_mbps=700,
            priority=0,
            deadline_ms=3,
        )
    )

    assert response.status == "rejected"
    assert response.state_delta is None

    assert response.failure is not None
    assert (
        response.failure.kind
        == "queue_violation"
    )
    assert response.failure.hop_index == 1
    assert response.failure.link_id == "B-C"
    assert response.failure.priority == 2
    assert response.failure.queue_id == "low"

    assert (
        response.failure.failure_types
        == ("rate_instability",)
    )

    assert (
        response.failure.rate_excess_bps
        == mbps(50)
    )


def test_bad_state_is_invalid_request_not_exception() -> None:
    state = NetworkStateSnapshot(
        queue_traffic=(
            QueueTrafficAggregate(
                link_id="missing-link",
                priority=0,
                input_link_id="input",
                input_link_rate_bps=mbps(
                    1_000
                ),
                arrival=TokenBucketSpec(
                    rate_bps=mbps(1),
                    burst_bits=kilobytes(1),
                ),
                is_local=False,
            ),
        )
    )

    service = DNCValidatorService(
        make_topology()
    )

    response = service.validate(
        make_request(
            state=state
        )
    )

    assert (
        response.status
        == "invalid_request"
    )

    assert response.failure is not None

    assert (
        response.failure.kind
        == "invalid_request"
    )

    assert response.state_delta is None


def test_validate_many_reuses_one_topology() -> None:
    service = DNCValidatorService(
        make_topology()
    )

    responses = service.validate_many(
        (
            make_request(
                request_id="one"
            ),
            make_request(
                request_id="two",
                deadline_ms=1.5,
            ),
        )
    )

    assert tuple(
        response.request_id
        for response in responses
    ) == (
        "one",
        "two",
    )

    assert tuple(
        response.status
        for response in responses
    ) == (
        "accepted",
        "rejected",
    )


def test_incremental_prefix_session_matches_full_validation() -> None:
    service = DNCValidatorService(make_topology())
    request = make_request()
    expected = service.validate(request)
    session = service.prepare_prefix_session(
        state=request.state,
        flow=request.flow,
        enforce_end_to_end_deadline=True,
    )

    continuation, first = session.extend(
        continuation=None,
        hop=request.path.hops[0],
        request_id="prefix",
    )
    continuation, actual = session.extend(
        continuation=continuation,
        hop=request.path.hops[1],
        request_id=request.request_id or "",
    )

    assert first.status == "accepted"
    assert continuation is not None
    assert actual == expected


def test_incremental_prefix_session_matches_deadline_rejection() -> None:
    service = DNCValidatorService(make_topology())
    request = make_request(deadline_ms=1.5)
    expected = service.validate(request)
    session = service.prepare_prefix_session(
        state=request.state,
        flow=request.flow,
        enforce_end_to_end_deadline=True,
    )

    continuation, _ = session.extend(
        continuation=None,
        hop=request.path.hops[0],
        request_id="prefix",
    )
    continuation, actual = session.extend(
        continuation=continuation,
        hop=request.path.hops[1],
        request_id=request.request_id or "",
    )

    assert continuation is None
    assert actual == expected


def test_prefix_session_rejects_a_foreign_flow_continuation() -> None:
    service = DNCValidatorService(make_topology())
    small = make_request(
        rate_mbps=1,
        burst_kb=0.001,
    )
    unsafe = make_request(
        rate_mbps=2_000,
        burst_kb=1_000,
    )
    assert service.validate(unsafe).status == "rejected"

    small_session = service.prepare_prefix_session(
        state=small.state,
        flow=small.flow,
        enforce_end_to_end_deadline=True,
    )
    unsafe_session = service.prepare_prefix_session(
        state=unsafe.state,
        flow=unsafe.flow,
        enforce_end_to_end_deadline=True,
    )
    foreign_continuation, first = small_session.extend(
        continuation=None,
        hop=small.path.hops[0],
        request_id="small-prefix",
    )

    assert first.status == "accepted"
    assert foreign_continuation is not None
    with pytest.raises(
        TypeError,
        match="another validation session",
    ):
        unsafe_session.extend(
            continuation=foreign_continuation,
            hop=unsafe.path.hops[1],
            request_id="unsafe-prefix",
        )


def test_same_session_prefix_can_still_branch_repeatedly() -> None:
    service = DNCValidatorService(make_topology())
    request = make_request()
    session = service.prepare_prefix_session(
        state=request.state,
        flow=request.flow,
        enforce_end_to_end_deadline=True,
    )
    parent, first = session.extend(
        continuation=None,
        hop=request.path.hops[0],
        request_id="branch-root",
    )

    assert first.status == "accepted"
    assert parent is not None
    for priority in (0, 2):
        request_id = f"branch-{priority}"
        second_hop = QueueHopSpec(
            link_id="B-C",
            priority=priority,
        )
        _, actual = session.extend(
            continuation=parent,
            hop=second_hop,
            request_id=request_id,
        )
        expected = service.validate(
            ValidationRequest(
                request_id=request_id,
                state=request.state,
                flow=request.flow,
                path=QueuePathSpec(
                    hops=(
                        request.path.hops[0],
                        second_hop,
                    )
                ),
            )
        )
        assert actual == expected


def test_state_inspection_reports_every_queue_without_mutation() -> None:
    service = DNCValidatorService(make_topology())
    state = NetworkStateSnapshot()

    reports = service.inspect_state(state=state)

    assert len(reports) == 6
    assert {
        (report.link_id, report.priority)
        for report in reports
    } == {
        (link_id, priority)
        for link_id in ("A-B", "B-C")
        for priority in range(3)
    }
    assert all(report.arrival_rate_bps == 0.0 for report in reports)
    assert all(
        report.service_rate_bps == mbps(1_000)
        for report in reports
    )
    assert state == NetworkStateSnapshot()


def make_json_payload() -> dict[str, object]:
    queues = [
        {
            "queue_id": queue.queue_id,
            "priority": queue.priority,
            "delay_budget_s": (
                queue.delay_budget_s
            ),
            "buffer_bits": (
                queue.buffer_bits
            ),
        }
        for queue in make_queue_specs()
    ]

    return {
        "api_version": API_VERSION,
        "semantic_profile": "theory_tight",
        "topology": {
            "links": [
                {
                    "link_id": "A-B",
                    "source": "A",
                    "destination": "B",
                    "link_rate_bps": mbps(
                        1_000
                    ),
                    "processing_overhead_s": 0.0,
                    "max_packet_bits": (
                        bytes_to_bits(1_530)
                    ),
                    "queues": queues,
                },
                {
                    "link_id": "B-C",
                    "source": "B",
                    "destination": "C",
                    "link_rate_bps": mbps(
                        1_000
                    ),
                    "processing_overhead_s": 0.0,
                    "max_packet_bits": (
                        bytes_to_bits(1_530)
                    ),
                    "queues": queues,
                },
            ]
        },
        "request": {
            "request_id": "json-1",
            "state": {
                "queue_traffic": []
            },
            "flow": {
                "flow_id": "flow-1",
                "source": "A",
                "destination": "C",
                "arrival": {
                    "rate_bps": mbps(100),
                    "burst_bits": kilobytes(3),
                },
                "deadline_s": milliseconds(3),
            },
            "path": {
                "hops": [
                    {
                        "link_id": "A-B",
                        "priority": 1,
                    },
                    {
                        "link_id": "B-C",
                        "priority": 1,
                    },
                ]
            },
        },
    }


def test_json_boundary_is_deterministic_and_json_safe() -> None:
    payload = make_json_payload()

    first = validate_payload(
        payload
    )

    second = validate_payload(
        payload
    )

    assert first == second
    assert first["status"] == "accepted"
    assert first["request_id"] == "json-1"
    assert first["semantic_profile"] == "theory_tight"
    assert len(first["topology_sha256"]) == 64

    json.dumps(
        first,
        allow_nan=False,
    )


def test_topology_certificate_is_order_canonical() -> None:
    topology = make_topology()
    reordered = TopologySpec(
        links=tuple(
            reversed(topology.links)
        )
    )

    assert (
        DNCValidatorService(topology).topology_sha256
        == DNCValidatorService(reordered).topology_sha256
    )


def test_unsupported_api_version_returns_invalid_request() -> None:
    payload = make_json_payload()

    payload["api_version"] = "9.9"

    response = validate_payload(
        payload
    )

    assert (
        response["status"]
        == "invalid_request"
    )

    assert (
        response["failure"]["kind"]
        == "invalid_request"
    )


def test_json_boundary_requires_explicit_semantic_profile() -> None:
    payload = make_json_payload()
    del payload["semantic_profile"]

    response = validate_payload(payload)

    assert response["status"] == "invalid_request"
    assert response["semantic_profile"] is None


def test_json_certificate_records_compatibility_profile() -> None:
    payload = make_json_payload()
    payload["semantic_profile"] = "chameleon_compat"

    response = validate_payload(payload)

    assert (
        response["semantic_profile"]
        == "chameleon_compat"
    )
    assert len(response["topology_sha256"]) == 64


def test_cli_reads_and_writes_json(
    tmp_path: Path,
) -> None:
    input_path = (
        tmp_path / "request.json"
    )

    output_path = (
        tmp_path / "response.json"
    )

    input_path.write_text(
        json.dumps(
            make_json_payload()
        ),
        encoding="utf-8",
    )

    exit_code = cli_main(
        [
            str(input_path),
            "--output",
            str(output_path),
        ]
    )

    response = json.loads(
        output_path.read_text(
            encoding="utf-8"
        )
    )

    assert exit_code == 0
    assert response["status"] == "accepted"
