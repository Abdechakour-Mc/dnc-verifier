from __future__ import annotations

from math import inf, isfinite
from typing import Mapping

from .arrival_curves import (
    add_flow_to_queue_state,
    build_shaped_arrival_curve,
    merge_input_groups,
)
from ..interface.curves import (
    EPSILON,
    LinearSegment,
    PiecewiseLinearCurve,
    merge_adjacent_segments,
    positive_part,
    vertical_shift_down,
)
from .models import (
    InputLinkTraffic,
    PortConfig,
    PortValidationResult,
    QueueBounds,
    QueueState,
    QueueValidation,
)
from .semantics import (
    DEFAULT_SEMANTIC_PROFILE,
    ValidatorSemanticProfile,
    resolve_semantic_profile,
)


def collapse_to_least_latency(
    service: PiecewiseLinearCurve,
) -> PiecewiseLinearCurve:
    """
    Collapse a leftover service curve to ECES-DNM's
    ``ResidualMode.LEAST_LATENCY`` rate-latency lower curve.

    The latency is the first time at which service can become
    positive and the rate is the first positive right-hand slope
    there.  A zero service curve remains zero.
    """

    for segment in service.segments:
        if segment.slope_bps <= EPSILON:
            continue

        start = segment.start_s
        start_value = segment.value_at(start)
        latency_s = start

        if start_value < -EPSILON:
            latency_s = max(
                start,
                -segment.intercept_bits
                / segment.slope_bps,
            )
        elif start_value > EPSILON:
            # A service curve should normally start from the origin,
            # but anchoring at the x-axis keeps the returned curve a
            # conservative rate-latency lower bound.
            latency_s = max(
                0.0,
                -segment.intercept_bits
                / segment.slope_bps,
            )

        if (
            segment.end_s is not None
            and latency_s
            >= segment.end_s - EPSILON
        ):
            continue

        if latency_s <= 0.0:
            return PiecewiseLinearCurve(
                segments=(
                    LinearSegment(
                        start_s=0.0,
                        end_s=None,
                        slope_bps=segment.slope_bps,
                        intercept_bits=0.0,
                    ),
                )
            )

        return PiecewiseLinearCurve(
            segments=(
                LinearSegment(
                    start_s=0.0,
                    end_s=latency_s,
                    slope_bps=0.0,
                    intercept_bits=0.0,
                ),
                LinearSegment(
                    start_s=latency_s,
                    end_s=None,
                    slope_bps=segment.slope_bps,
                    intercept_bits=(
                        -segment.slope_bps
                        * latency_s
                    ),
                ),
            )
        )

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


class StrictPriorityDNCValidator:
    """
    DNC validator for one output port using non-preemptive
    strict-priority scheduling.

    Shared assumptions:

    1. Priority 0 is the highest priority.
    2. Every flow is source-shaped by a token bucket.
    3. Every input link also shapes the traffic entering the switch.
    4. Traffic is grouped by physical input link.
    5. Arrival and service curves are piecewise linear.

    Packet latency, residual-curve reduction, and equal-rate policy
    are selected explicitly by ``semantic_profile``; see
    :class:`ValidatorSemanticProfile`.
    """

    def __init__(
        self,
        config: PortConfig,
        semantic_profile: (
            ValidatorSemanticProfile | str
        ) = DEFAULT_SEMANTIC_PROFILE,
    ) -> None:
        self.config = config
        self.semantic_profile = (
            resolve_semantic_profile(
                semantic_profile
            )
        )

    def _validate_state_keys(
        self,
        states: Mapping[int, QueueState],
    ) -> None:
        expected = set(
            self.config.queue_by_priority
        )

        actual = set(states)

        if actual != expected:
            raise ValueError(
                f"states must contain priorities "
                f"{sorted(expected)}, but received "
                f"{sorted(actual)}"
            )

    def resource_limit_ok(
        self,
        bound: float,
        limit: float,
    ) -> bool:
        """Apply the selected profile's resource-boundary convention."""

        if (
            self.semantic_profile
            .allows_resource_bound_equality
        ):
            # Never use a positive tolerance to accept a mathematical
            # resource violation. Floating-point ambiguity is resolved
            # conservatively by rejection.
            return bound <= limit

        return bound < limit - EPSILON

    def _base_latency_s(
        self,
        target_priority: int,
    ) -> float:
        """
        A queue can be blocked by one packet already being sent
        from a lower-priority queue.
        """

        if (
            self.semantic_profile
            is ValidatorSemanticProfile.CHAMELEON_COMPAT
        ):
            # Released ECES-DNM gives every TBM queue the same
            # beta_{R,T}, T=2*L_max/R.  This latency already
            # includes packetization, so it must not be shifted
            # down by another packet later.
            return (
                self.config.processing_overhead_s
                + 2.0
                * self.config.max_packet_bits
                / self.config.link_rate_bps
            )

        lowest_priority = len(self.config.queues) - 1

        has_lower_priority = (
            target_priority < lowest_priority
        )

        if has_lower_priority:
            non_preemptive_blocking_s = (
                self.config.max_packet_bits
                / self.config.link_rate_bps
            )
        else:
            non_preemptive_blocking_s = 0.0

        return (
            self.config.processing_overhead_s
            + non_preemptive_blocking_s
        )

    def _base_service_curve(
        self,
        target_priority: int,
    ) -> PiecewiseLinearCurve:
        latency_s = self._base_latency_s(
            target_priority
        )

        if latency_s <= 0.0:
            return PiecewiseLinearCurve(
                segments=(
                    LinearSegment(
                        start_s=0.0,
                        end_s=None,
                        slope_bps=(
                            self.config.link_rate_bps
                        ),
                        intercept_bits=0.0,
                    ),
                )
            )

        return PiecewiseLinearCurve(
            segments=(
                LinearSegment(
                    start_s=0.0,
                    end_s=latency_s,
                    slope_bps=0.0,
                    intercept_bits=0.0,
                ),
                LinearSegment(
                    start_s=latency_s,
                    end_s=None,
                    slope_bps=(
                        self.config.link_rate_bps
                    ),
                    intercept_bits=(
                        -self.config.link_rate_bps
                        * latency_s
                    ),
                ),
            )
        )

    @staticmethod
    def _leftover_service_curve(
        service: PiecewiseLinearCurve,
        arrival: PiecewiseLinearCurve,
    ) -> PiecewiseLinearCurve:
        """Return the arbitrary-multiplexing leftover ``[beta-alpha]+``."""

        if (
            arrival.long_term_slope_bps
            >= service.long_term_slope_bps
        ):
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

        boundaries = sorted(
            {
                0.0,
                *service.breakpoints_s,
                *arrival.breakpoints_s,
            }
        )
        segments: list[LinearSegment] = []

        for index, start in enumerate(boundaries):
            end = (
                boundaries[index + 1]
                if index + 1 < len(boundaries)
                else None
            )
            probe = (
                start
                + max(
                    1e-9,
                    abs(start) * 1e-6 + 1e-9,
                )
                if end is None
                else (start + end) / 2.0
            )
            slope = (
                service.slope_at(probe)
                - arrival.slope_at(probe)
            )
            raw_at_start = (
                service.value_at(start)
                - arrival.value_at(start)
            )
            segments.append(
                LinearSegment(
                    start_s=start,
                    end_s=end,
                    slope_bps=slope,
                    intercept_bits=(
                        raw_at_start - slope * start
                    ),
                )
            )

        leftover = positive_part(
            PiecewiseLinearCurve(
                merge_adjacent_segments(segments)
            )
        )

        for segment in leftover.segments:
            if segment.slope_bps < 0.0:
                raise ValueError(
                    "calculated residual service "
                    "is not nondecreasing"
                )

        return leftover

    def _higher_priority_arrival_curve(
        self,
        states: dict[int, QueueState],
        target_priority: int,
    ) -> PiecewiseLinearCurve:
        """
        Aggregate and input-shape all queues above the target
        priority.
        """

        groups = merge_input_groups(
            states,
            range(target_priority),
        )

        return build_shaped_arrival_curve(
            groups,
        )

    def _queue_arrival_curve(
        self,
        states: dict[int, QueueState],
        target_priority: int,
    ) -> PiecewiseLinearCurve:
        """
        Input-shaped arrival curve of the target queue itself.
        """

        return build_shaped_arrival_curve(
            states[target_priority].inputs,
        )

    def _residual_service_curve(
        self,
        states: dict[int, QueueState],
        target_priority: int,
    ) -> PiecewiseLinearCurve:
        """
        Calculate the service remaining after higher-priority
        traffic.

        beta_remaining(t)
        =
        max(
            0,
            beta_link(t) - alpha_higher(t)
        )
        """

        service = self._base_service_curve(
            target_priority
        )

        if (
            self.semantic_profile
            is ValidatorSemanticProfile.CHAMELEON_COMPAT
        ):
            # ECES-DNM updates the service of the next-lower queue
            # after each priority, collapsing every intermediate
            # leftover curve to ResidualMode.LEAST_LATENCY.
            for priority in range(target_priority):
                service = self._leftover_service_curve(
                    service,
                    self._queue_arrival_curve(
                        states,
                        priority,
                    ),
                )
                service = collapse_to_least_latency(
                    service
                )
            return service

        # The tighter theory profile subtracts the shaped aggregate
        # of all higher priorities once and retains the complete
        # piecewise leftover curve.
        return self._leftover_service_curve(
            service,
            self._higher_priority_arrival_curve(
                states,
                target_priority,
            ),
        )

    @staticmethod
    def _backlog_bound(
        arrival: PiecewiseLinearCurve,
        service: PiecewiseLinearCurve,
    ) -> float:
        """
        Vertical deviation:

            B = sup_t [alpha(t) - beta(t)]
        """

        candidate_times = {
            0.0,
            *arrival.breakpoints_s,
            *service.breakpoints_s,
        }

        return max(
            0.0,
            max(
                arrival.value_at(time_s)
                - service.value_at(time_s)
                for time_s in candidate_times
            ),
        )

    @staticmethod
    def _delay_bound(
        arrival: PiecewiseLinearCurve,
        service: PiecewiseLinearCurve,
    ) -> float:
        """
        Horizontal deviation between the arrival and service
        curves.
        """

        candidate_times = {
            0.0,
            *arrival.breakpoints_s,
        }

        # Add times where the arrival curve crosses a service
        # breakpoint value.
        for service_breakpoint in service.breakpoints_s:
            service_value = service.value_at(
                service_breakpoint
            )

            time_s = arrival.inverse_at_least(
                service_value
            )

            if isfinite(time_s):
                candidate_times.add(time_s)

        maximum_delay = 0.0

        for time_s in candidate_times:
            required_bits = arrival.value_at(
                time_s
            )

            service_time = service.inverse_at_least(
                required_bits
            )

            if not isfinite(service_time):
                return inf

            delay = (
                service_time
                - time_s
            )

            maximum_delay = max(
                maximum_delay,
                delay,
            )

            # When the arrival has positive slope immediately
            # after this time, values just above required_bits
            # also belong to the horizontal-deviation supremum.
            #
            # This matters when required_bits lies on a flat
            # service segment. For example, alpha(t) = r*t has
            # alpha(0) = 0, while a packetized rate-latency
            # service curve also has beta(0) = 0. Evaluating only
            # t=0 would incorrectly report zero delay; the
            # right-hand limit includes the service latency.
            if (
                arrival.slope_at(time_s)
                > 0.0
            ):
                service_time_right = (
                    service.inverse_strictly_above(
                        required_bits
                    )
                )

                if not isfinite(
                    service_time_right
                ):
                    return inf

                maximum_delay = max(
                    maximum_delay,
                    service_time_right - time_s,
                )

        return max(
            0.0,
            maximum_delay,
        )

    def bounds_for_queue(
        self,
        states: Mapping[int, QueueState],
        target_priority: int,
    ) -> QueueBounds:
        self._validate_state_keys(states)

        if (
            target_priority
            not in self.config.queue_by_priority
        ):
            raise KeyError(
                f"unknown priority {target_priority}"
            )

        concrete_states = dict(states)

        arrival = self._queue_arrival_curve(
            concrete_states,
            target_priority,
        )

        service = self._residual_service_curve(
            concrete_states,
            target_priority,
        )
        
        if (
            self.semantic_profile
            .service_includes_packetization
        ):
            # chameleon_compat starts from T=2*L_max/C for every
            # queue, as released ECES-DNM does.  Applying another
            # vertical shift would pay packetization twice.
            packet_service = service
        else:
            # theory_tight separates packet delay from physical
            # queue occupancy:
            #
            # beta_packet(t) = max(0, beta(t) - L_max)
            packet_service = vertical_shift_down(
                service,
                self.config.max_packet_bits,
            )

        arrival_rate = (
            arrival.long_term_slope_bps
        )

        service_rate = (
            packet_service.long_term_slope_bps
        )

        # No traffic means no current delay/backlog guarantee can be
        # violated, but the residual service rate is still meaningful
        # observability: it is the queue's current rate headroom after
        # higher-priority traffic. Returning zero here made empty-queue
        # headroom metrics indistinguishable from complete starvation.
        if arrival.is_zero():
            return QueueBounds(
                stable=True,
                delay_bound_s=0.0,
                backlog_bound_bits=0.0,
                long_term_arrival_rate_bps=0.0,
                long_term_service_rate_bps=(
                    service_rate
                ),
            )

        if (
            self.semantic_profile
            .allows_finite_equal_rate_bounds
        ):
            # Equal asymptotic rates can still have finite vertical
            # and horizontal deviations.  They have no robustness
            # margin, but labelling them mathematically unstable is
            # incorrect.
            stable = (
                arrival_rate
                <= service_rate
            )
        else:
            # Preserve the released comparison policy: a positive
            # rate margin is mandatory.
            stable = (
                service_rate
                > arrival_rate + EPSILON
            )

        if not stable:
            return QueueBounds(
                stable=False,
                long_term_arrival_rate_bps=arrival_rate,
                long_term_service_rate_bps=service_rate,
            )

        return QueueBounds(
            stable=True,

            # Packet delay uses the packetized service curve.
            delay_bound_s=self._delay_bound(
                arrival,
                packet_service,
            ),

            # Packetization weakens the service available to a packet
            # flow for both delay and backlog bounds. Using the
            # unpacketized curve here can understate occupancy by the
            # traffic arriving during one packet-service latency.
            backlog_bound_bits=self._backlog_bound(
                arrival,
                packet_service,
            ),

            long_term_arrival_rate_bps=arrival_rate,
            long_term_service_rate_bps=service_rate,
        )

    def evaluate_candidate(
        self,
        current_states: Mapping[int, QueueState],
        candidate_priority: int,
        candidate: InputLinkTraffic,
    ) -> PortValidationResult:
        """
        Test a candidate flow without changing the committed state.
        """

        self._validate_state_keys(
            current_states
        )

        if (
            candidate_priority
            not in self.config.queue_by_priority
        ):
            raise KeyError(
                f"unknown priority {candidate_priority}"
            )

        proposed_states = dict(
            current_states
        )

        proposed_states[candidate_priority] = (
            add_flow_to_queue_state(
                proposed_states[candidate_priority],
                candidate,
            )
        )

        queue_results: dict[
            int,
            QueueValidation,
        ] = {}

        # Every queue is recalculated because adding a
        # high-priority flow can damage lower priorities.
        for priority, queue in (
            self.config.queue_by_priority.items()
        ):
            bounds = self.bounds_for_queue(
                proposed_states,
                priority,
            )

            queue_results[priority] = QueueValidation(
                queue=queue,
                bounds=bounds,
                delay_ok=self.resource_limit_ok(
                    bounds.delay_bound_s,
                    queue.delay_budget_s,
                ),
                buffer_ok=self.resource_limit_ok(
                    bounds.backlog_bound_bits,
                    queue.buffer_bits,
                ),
            )

        feasible = all(
            result.feasible
            for result in queue_results.values()
        )

        return PortValidationResult(
            feasible=feasible,
            queue_results=queue_results,
            candidate_priority=candidate_priority,
        )
