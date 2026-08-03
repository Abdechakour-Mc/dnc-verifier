from math import isclose

import pytest

from verifier.engine.arrival_curves import (
    add_flow_to_queue_state,
    build_shaped_arrival_curve,
    merge_input_groups,
)
from verifier.engine.models import (
    InputLinkTraffic,
    QueueState,
    TokenBucket,
    bytes_to_bits,
    kilobytes,
    mbps,
    milliseconds,
)


MAX_PACKET_BITS = bytes_to_bits(1_530)


def test_input_link_shapes_a_large_burst() -> None:
    curve = build_shaped_arrival_curve(
        groups=(
            InputLinkTraffic(
                input_link_id="A-to-S",
                input_link_rate_bps=mbps(100),
                input_link_max_packet_bits=MAX_PACKET_BITS,
                arrival=TokenBucket(
                    rate_bps=mbps(80),
                    burst_bits=kilobytes(20),
                ),
            ),
        ),
    )

    # At time zero, the input link can contribute at most one
    # maximum-sized packet.
    assert isclose(
        curve.value_at(0.0),
        kilobytes(1.53),
        rel_tol=1e-9,
    )

    # At 0.1 ms:
    #
    # Token bucket:
    # 20 KB + 80 Mbps * 0.1 ms = 21 KB
    #
    # Input link:
    # 1.53 KB + 100 Mbps * 0.1 ms = 2.78 KB
    #
    # min(21, 2.78) = 2.78 KB
    assert isclose(
        curve.value_at(milliseconds(0.1)),
        kilobytes(2.78),
        rel_tol=1e-9,
    )


def test_different_input_links_are_shaped_separately() -> None:
    curve = build_shaped_arrival_curve(
        groups=(
            InputLinkTraffic(
                input_link_id="input-1",
                input_link_rate_bps=mbps(100),
                input_link_max_packet_bits=MAX_PACKET_BITS,
                arrival=TokenBucket(
                    rate_bps=mbps(80),
                    burst_bits=kilobytes(20),
                ),
            ),
            InputLinkTraffic(
                input_link_id="input-2",
                input_link_rate_bps=mbps(200),
                input_link_max_packet_bits=MAX_PACKET_BITS,
                arrival=TokenBucket(
                    rate_bps=mbps(100),
                    burst_bits=kilobytes(30),
                ),
            ),
        ),
    )

    # Each input link can initially contribute one packet:
    #
    # 1.53 KB + 1.53 KB = 3.06 KB
    assert isclose(
        curve.value_at(0.0),
        kilobytes(3.06),
        rel_tol=1e-9,
    )


def test_candidate_merges_with_same_input_link() -> None:
    state = QueueState.empty()

    state = add_flow_to_queue_state(
        state=state,
        candidate=InputLinkTraffic(
            input_link_id="input-1",
            input_link_rate_bps=mbps(1_000),
            input_link_max_packet_bits=MAX_PACKET_BITS,
            arrival=TokenBucket(
                rate_bps=mbps(100),
                burst_bits=kilobytes(5),
            ),
        ),
    )

    state = add_flow_to_queue_state(
        state=state,
        candidate=InputLinkTraffic(
            input_link_id="input-1",
            input_link_rate_bps=mbps(1_000),
            input_link_max_packet_bits=MAX_PACKET_BITS,
            arrival=TokenBucket(
                rate_bps=mbps(200),
                burst_bits=kilobytes(3),
            ),
        ),
    )

    assert len(state.inputs) == 1

    assert (
        state.inputs[0].arrival.rate_bps
        == mbps(300)
    )

    assert (
        state.inputs[0].arrival.burst_bits
        == kilobytes(8)
    )

    assert (
        state.inputs[0].input_link_max_packet_bits
        == MAX_PACKET_BITS
    )


def test_unknown_ingress_mtu_disables_shaping_safely() -> None:
    group = InputLinkTraffic(
        input_link_id="unknown-ingress",
        input_link_rate_bps=mbps(100),
        arrival=TokenBucket(
            rate_bps=mbps(80),
            burst_bits=kilobytes(20),
        ),
    )

    curve = build_shaped_arrival_curve(
        (group,)
    )

    # With no trustworthy L_in, using the unshaped token bucket
    # avoids understating a possibly larger ingress packet.
    assert curve.value_at(0.0) == kilobytes(20)


def test_same_input_link_rejects_conflicting_mtu_metadata() -> None:
    states = {
        0: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="A-B",
                    input_link_rate_bps=mbps(1_000),
                    input_link_max_packet_bits=(
                        bytes_to_bits(1_530)
                    ),
                    arrival=TokenBucket(
                        rate_bps=mbps(10),
                        burst_bits=kilobytes(1),
                    ),
                ),
            )
        ),
        1: QueueState(
            inputs=(
                InputLinkTraffic(
                    input_link_id="A-B",
                    input_link_rate_bps=mbps(1_000),
                    input_link_max_packet_bits=(
                        bytes_to_bits(9_000)
                    ),
                    arrival=TokenBucket(
                        rate_bps=mbps(10),
                        burst_bits=kilobytes(1),
                    ),
                ),
            )
        ),
    }

    with pytest.raises(
        ValueError,
        match="conflicting maximum packet sizes",
    ):
        merge_input_groups(
            states,
            range(2),
        )

    with pytest.raises(
        ValueError,
        match="conflicting maximum packet sizes",
    ):
        add_flow_to_queue_state(
            state=states[0],
            candidate=states[1].inputs[0],
        )
