from __future__ import annotations

from collections import defaultdict

from ..interface.curves import (
    LinearSegment,
    PiecewiseLinearCurve,
    merge_adjacent_segments,
)
from .models import (
    InputLinkTraffic,
    QueueState,
    TokenBucket,
)


def _group_value_at(
    group: InputLinkTraffic,
    time_s: float,
) -> float:
    token_bucket_value = (
        group.arrival.burst_bits
        + group.arrival.rate_bps * time_s
    )

    # Chameleon does not input-shape local traffic.  A direct
    # engine caller may also omit ingress MTU metadata; in that
    # case retaining the source token bucket is the only safe
    # fallback.
    if (
        group.is_local
        or group.input_link_max_packet_bits is None
    ):
        return token_bucket_value

    input_link_value = (
        group.input_link_max_packet_bits
        + group.input_link_rate_bps * time_s
    )

    return min(
        token_bucket_value,
        input_link_value,
    )


def _group_breakpoint_s(
    group: InputLinkTraffic,
) -> float | None:
    if (
        group.is_local
        or group.input_link_max_packet_bits is None
    ):
        return None

    denominator = (
        group.arrival.rate_bps
        - group.input_link_rate_bps
    )

    if denominator == 0.0:
        return None

    time_s = (
        group.input_link_max_packet_bits
        - group.arrival.burst_bits
    ) / denominator

    if time_s > 0.0:
        return time_s

    return None


def _group_slope_at(
    group: InputLinkTraffic,
    time_s: float,
) -> float:
    if (
        group.is_local
        or group.input_link_max_packet_bits is None
    ):
        return group.arrival.rate_bps

    token_value = (
        group.arrival.burst_bits
        + group.arrival.rate_bps * time_s
    )

    link_value = (
        group.input_link_max_packet_bits
        + group.input_link_rate_bps * time_s
    )

    if token_value < link_value:
        return group.arrival.rate_bps

    if link_value < token_value:
        return group.input_link_rate_bps

    return min(
        group.arrival.rate_bps,
        group.input_link_rate_bps,
    )


def merge_input_groups(
    states: dict[int, QueueState],
    priorities: range,
) -> tuple[InputLinkTraffic, ...]:
    """
    Merge traffic from the selected priorities by physical input link.

    Traffic from the same input link must be merged before applying
    input-link shaping because all of it shares one physical link rate.

    Local and non-local traffic cannot share the same input_link_id.
    """

    rates: dict[str, float] = {}
    max_packets: dict[
        str,
        float | None,
    ] = {}
    local_flags: dict[str, bool] = {}

    arrivals: dict[str, TokenBucket] = defaultdict(
        TokenBucket.zero
    )

    for priority in priorities:
        for group in states[priority].inputs:
            input_link_id = group.input_link_id

            previous_rate = rates.get(input_link_id)

            if (
                previous_rate is not None
                and previous_rate
                != group.input_link_rate_bps
            ):
                raise ValueError(
                    f"input link {input_link_id!r} "
                    "has conflicting capacities"
                )

            previous_local = local_flags.get(
                input_link_id
            )

            if (
                previous_local is not None
                and previous_local != group.is_local
            ):
                raise ValueError(
                    f"input group {input_link_id!r} "
                    "cannot be both local and non-local"
                )

            if input_link_id in max_packets:
                previous_max_packet = max_packets[
                    input_link_id
                ]
                current_max_packet = (
                    group.input_link_max_packet_bits
                )

                if (
                    previous_max_packet is not None
                    and current_max_packet is not None
                    and previous_max_packet
                    != current_max_packet
                ):
                    raise ValueError(
                        f"input link {input_link_id!r} "
                        "has conflicting maximum packet sizes"
                    )

                # One missing value makes shaping the aggregate
                # unsafe, even when another fragment has metadata.
                max_packets[input_link_id] = (
                    previous_max_packet
                    if current_max_packet is not None
                    else None
                )
            else:
                max_packets[input_link_id] = (
                    group.input_link_max_packet_bits
                )

            rates[input_link_id] = (
                group.input_link_rate_bps
            )

            local_flags[input_link_id] = (
                group.is_local
            )

            arrivals[input_link_id] = (
                arrivals[input_link_id]
                + group.arrival
            )

    return tuple(
        InputLinkTraffic(
            input_link_id=input_link_id,
            input_link_rate_bps=rates[input_link_id],
            input_link_max_packet_bits=(
                max_packets[input_link_id]
            ),
            arrival=arrivals[input_link_id],
            is_local=local_flags[input_link_id],
        )
        for input_link_id in sorted(arrivals)
    )


def build_shaped_arrival_curve(
    groups: tuple[InputLinkTraffic, ...],
) -> PiecewiseLinearCurve:
    """
    Build the complete shaped queue arrival curve.

    For every input link i:

        alpha_i(t)
        =
        min(
            b_i + r_i*t,
            L_i + C_i*t
        )

    Then:

        alpha_queue(t)
        =
        sum_i alpha_i(t)
    """

    if not groups:
        return PiecewiseLinearCurve(
            segments=(
                LinearSegment(
                    start_s=0.0,
                    end_s=None,
                    slope_bps=0.0,
                    intercept_bits=0.0,
                ),
            )
        )

    breakpoints = sorted(
        {
            breakpoint
            for group in groups
            if (
                breakpoint := _group_breakpoint_s(
                    group,
                )
            )
            is not None
        }
    )

    boundaries = [
        0.0,
        *breakpoints,
    ]

    segments: list[LinearSegment] = []

    def total_value(time_s: float) -> float:
        return sum(
            _group_value_at(
                group,
                time_s,
            )
            for group in groups
        )

    for index, start in enumerate(boundaries):
        if index + 1 < len(boundaries):
            end: float | None = boundaries[index + 1]
        else:
            end = None

        if end is None:
            probe = start + max(
                1e-9,
                abs(start) * 1e-6 + 1e-9,
            )
        else:
            probe = (
                start + end
            ) / 2.0

        slope = sum(
            _group_slope_at(
                group,
                probe,
            )
            for group in groups
        )

        intercept = (
            total_value(start)
            - slope * start
        )

        segments.append(
            LinearSegment(
                start_s=start,
                end_s=end,
                slope_bps=slope,
                intercept_bits=intercept,
            )
        )

    return PiecewiseLinearCurve(
        merge_adjacent_segments(segments)
    )


def add_flow_to_queue_state(
    state: QueueState,
    candidate: InputLinkTraffic,
) -> QueueState:
    """
    Return a new QueueState containing the candidate flow.

    When traffic already exists from the same input link, aggregate
    the token buckets:

        total rate  = old rate + candidate rate
        total burst = old burst + candidate burst

    QueueState is immutable, so the original state is not changed.
    """

    updated_groups: list[InputLinkTraffic] = []
    found_existing_group = False

    for group in state.inputs:
        if group.input_link_id != candidate.input_link_id:
            updated_groups.append(group)
            continue

        if (
            group.input_link_rate_bps
            != candidate.input_link_rate_bps
        ):
            raise ValueError(
                f"input link {candidate.input_link_id!r} "
                "has conflicting capacities"
            )

        if group.is_local != candidate.is_local:
            raise ValueError(
                f"input group {candidate.input_link_id!r} "
                "cannot be both local and non-local"
            )

        if (
            group.input_link_max_packet_bits
            is not None
            and candidate.input_link_max_packet_bits
            is not None
            and group.input_link_max_packet_bits
            != candidate.input_link_max_packet_bits
        ):
            raise ValueError(
                f"input link {candidate.input_link_id!r} "
                "has conflicting maximum packet sizes"
            )

        merged_max_packet_bits = (
            group.input_link_max_packet_bits
            if (
                candidate.input_link_max_packet_bits
                is not None
            )
            else None
        )

        updated_groups.append(
            InputLinkTraffic(
                input_link_id=group.input_link_id,
                input_link_rate_bps=group.input_link_rate_bps,
                input_link_max_packet_bits=(
                    merged_max_packet_bits
                ),
                arrival=(
                    group.arrival
                    + candidate.arrival
                ),
                is_local=group.is_local,
            )
        )

        found_existing_group = True

    if not found_existing_group:
        updated_groups.append(candidate)

    return QueueState(
        inputs=tuple(
            sorted(
                updated_groups,
                key=lambda group: group.input_link_id,
            )
        )
    )
