from math import isclose

from verifier import (
    DirectedLink,
    FlowRequest,
    InputLinkTraffic,
    NetworkConfig,
    NetworkDNCValidator,
    NetworkState,
    PortConfig,
    QueueConfig,
    QueueHop,
    QueuePath,
    QueueState,
    TokenBucket,
    bytes_to_bits,
    kilobytes,
    mbps,
    milliseconds,
)
from verifier.engine.arrival_curves import (
    build_shaped_arrival_curve,
)


def make_port() -> PortConfig:
    return PortConfig(
        link_rate_bps=mbps(1_000),
        processing_overhead_s=0.0,
        max_packet_bits=bytes_to_bits(1_530),
        queues=(
            QueueConfig(
                queue_id="high",
                priority=0,
                delay_budget_s=milliseconds(0.5),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="medium",
                priority=1,
                delay_budget_s=milliseconds(1.0),
                buffer_bits=kilobytes(97),
            ),
            QueueConfig(
                queue_id="low",
                priority=2,
                delay_budget_s=milliseconds(2.0),
                buffer_bits=kilobytes(97),
            ),
        ),
    )


def make_network() -> NetworkConfig:
    return NetworkConfig(
        links=(
            DirectedLink(
                link_id="A-B",
                source="A",
                destination="B",
                port_config=make_port(),
            ),
            DirectedLink(
                link_id="B-C",
                source="B",
                destination="C",
                port_config=make_port(),
            ),
            DirectedLink(
                link_id="X-C",
                source="X",
                destination="C",
                port_config=make_port(),
            ),
        )
    )


def make_flow(
    *,
    rate_mbps: float = 100,
    burst_kb: float = 3,
    deadline_ms: float = 3,
) -> FlowRequest:
    return FlowRequest(
        flow_id="flow-1",
        source="A",
        destination="C",
        arrival=TokenBucket(
            rate_bps=mbps(rate_mbps),
            burst_bits=kilobytes(burst_kb),
        ),
        deadline_s=milliseconds(
            deadline_ms
        ),
    )


def medium_path() -> QueuePath:
    return QueuePath(
        hops=(
            QueueHop(
                link_id="A-B",
                priority=1,
            ),
            QueueHop(
                link_id="B-C",
                priority=1,
            ),
        )
    )


def test_two_hop_flow_is_accepted() -> None:
    config = make_network()

    validator = NetworkDNCValidator(
        config
    )

    result = validator.evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(),
        path=medium_path(),
    )

    assert result.feasible
    assert result.failure is None
    assert result.new_state is not None

    assert len(result.hop_results) == 2

    assert isclose(
        result.guaranteed_delay_s,
        milliseconds(2.0),
        rel_tol=1e-9,
    )


def test_burst_grows_between_hops() -> None:
    config = make_network()

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(
            rate_mbps=100,
            burst_kb=3,
        ),
        path=medium_path(),
    )

    assert result.feasible

    first_hop = result.hop_results[0]
    second_hop = result.hop_results[1]

    assert isclose(
        first_hop.incoming_burst_bits,
        kilobytes(3),
        rel_tol=1e-9,
    )

    # 3 KB + 100 Mbps * 1 ms = 15.5 KB
    assert isclose(
        second_hop.incoming_burst_bits,
        kilobytes(15.5),
        rel_tol=1e-9,
    )

    # 15.5 KB + 100 Mbps * 1 ms = 28 KB
    assert isclose(
        result.final_burst_bits,
        kilobytes(28),
        rel_tol=1e-9,
    )


def test_first_hop_is_local_and_second_is_transit() -> None:
    config = make_network()

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(),
        path=medium_path(),
    )

    assert result.feasible
    assert result.new_state is not None

    first_group = (
        result.new_state
        .ports["A-B"][1]
        .inputs[0]
    )

    second_group = (
        result.new_state
        .ports["B-C"][1]
        .inputs[0]
    )

    assert first_group.is_local
    assert not second_group.is_local

    assert (
        second_group.input_link_id
        == "A-B"
    )

    assert (
        second_group.input_link_rate_bps
        == mbps(1_000)
    )

    assert (
        second_group.input_link_max_packet_bits
        == bytes_to_bits(1_530)
    )

    assert isclose(
        second_group.arrival.burst_bits,
        kilobytes(15.5),
        rel_tol=1e-9,
    )


def test_larger_ingress_mtu_is_not_understated_on_second_hop() -> None:
    large_ingress_packet_bits = bytes_to_bits(
        9_000
    )
    small_output_packet_bits = bytes_to_bits(
        1_530
    )
    queue = QueueConfig(
        queue_id="q0",
        priority=0,
        delay_budget_s=milliseconds(1),
        buffer_bits=kilobytes(500),
    )
    config = NetworkConfig(
        links=(
            DirectedLink(
                link_id="A-B",
                source="A",
                destination="B",
                port_config=PortConfig(
                    link_rate_bps=mbps(1_000),
                    processing_overhead_s=0.0,
                    max_packet_bits=(
                        large_ingress_packet_bits
                    ),
                    queues=(queue,),
                ),
            ),
            DirectedLink(
                link_id="B-C",
                source="B",
                destination="C",
                port_config=PortConfig(
                    link_rate_bps=mbps(1_000),
                    processing_overhead_s=0.0,
                    max_packet_bits=(
                        small_output_packet_bits
                    ),
                    queues=(queue,),
                ),
            ),
        )
    )
    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(
            rate_mbps=100,
            burst_kb=20,
            deadline_ms=3,
        ),
        path=QueuePath(
            hops=(
                QueueHop("A-B", 0),
                QueueHop("B-C", 0),
            )
        ),
    )

    assert result.feasible
    assert result.new_state is not None
    transit_group = (
        result.new_state.ports["B-C"][0].inputs[0]
    )

    assert (
        transit_group.input_link_max_packet_bits
        == large_ingress_packet_bits
    )

    shaped = build_shaped_arrival_curve(
        (transit_group,)
    )

    # The previous unsafe implementation used B-C's 1530-byte
    # output MTU here and understated the ingress envelope.
    assert shaped.value_at(0.0) == (
        large_ingress_packet_bits
    )
    assert shaped.value_at(0.0) > (
        small_output_packet_bits
    )


def test_original_state_is_not_modified() -> None:
    config = make_network()

    original_state = NetworkState.empty(
        config
    )

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=original_state,
        flow=make_flow(),
        path=medium_path(),
    )

    assert result.feasible

    assert (
        original_state
        .ports["A-B"][1]
        .inputs
        == ()
    )

    assert (
        original_state
        .ports["B-C"][1]
        .inputs
        == ()
    )

    assert result.new_state is not None

    assert len(
        result.new_state
        .ports["A-B"][1]
        .inputs
    ) == 1

    assert len(
        result.new_state
        .ports["B-C"][1]
        .inputs
    ) == 1


def test_deadline_violation_is_rejected() -> None:
    config = make_network()

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(
            deadline_ms=1.5,
        ),
        path=medium_path(),
    )

    assert not result.feasible

    assert result.failure is not None

    assert (
        result.failure.kind
        == "deadline_violation"
    )

    assert result.new_state is None


def test_disconnected_path_is_rejected() -> None:
    config = make_network()

    disconnected_path = QueuePath(
        hops=(
            QueueHop(
                link_id="A-B",
                priority=1,
            ),
            QueueHop(
                link_id="X-C",
                priority=1,
            ),
        )
    )

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=NetworkState.empty(config),
        flow=make_flow(),
        path=disconnected_path,
    )

    assert not result.feasible

    assert result.failure is not None

    assert (
        result.failure.kind
        == "invalid_path"
    )


def test_second_hop_high_flow_can_break_existing_low_queue() -> None:
    config = make_network()

    state = NetworkState.empty(
        config
    )

    modified_ports = {
        link_id: dict(queue_states)
        for link_id, queue_states
        in state.ports.items()
    }

    modified_ports["B-C"][2] = QueueState(
        inputs=(
            InputLinkTraffic(
                input_link_id="X-B",
                input_link_rate_bps=mbps(1_000),
                arrival=TokenBucket(
                    rate_bps=mbps(350),
                    burst_bits=kilobytes(3),
                ),
            ),
        )
    )

    state_with_low_flow = NetworkState(
        ports=modified_ports
    )

    high_path = QueuePath(
        hops=(
            QueueHop(
                link_id="A-B",
                priority=0,
            ),
            QueueHop(
                link_id="B-C",
                priority=0,
            ),
        )
    )

    result = NetworkDNCValidator(
        config
    ).evaluate_path(
        current_state=state_with_low_flow,
        flow=make_flow(
            rate_mbps=700,
            burst_kb=3,
            deadline_ms=3,
        ),
        path=high_path,
    )

    assert not result.feasible

    assert result.failure is not None

    assert (
        result.failure.kind
        == "queue_violation"
    )

    assert result.failure.hop_index == 1
    assert result.failure.link_id == "B-C"

    assert (
        2
        in result.failure.failed_priorities
    )

    assert result.new_state is None
