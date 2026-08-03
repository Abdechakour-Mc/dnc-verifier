from __future__ import annotations

from typing import Mapping

from .arrival_curves import (
    add_flow_to_queue_state,
)
from .models import (
    InputLinkTraffic,
    QueueState,
    TokenBucket,
)
from .network_models import (
    DirectedLink,
    FlowRequest,
    HopValidation,
    NetworkConfig,
    NetworkFailure,
    NetworkPrefixContinuation,
    NetworkState,
    NetworkValidationResult,
    QueueHop,
    QueuePath,
)
from .strict_priority import (
    StrictPriorityDNCValidator,
)
from .semantics import (
    DEFAULT_SEMANTIC_PROFILE,
    ValidatorSemanticProfile,
    resolve_semantic_profile,
)


class NetworkDNCValidator:
    """
    Validate one complete queue-level path.

    The validator:

    1. Checks path connectivity.
    2. Evaluates every selected output queue.
    3. Rechecks lower-priority queues at each output port.
    4. Propagates the flow burst between hops.
    5. Checks the end-to-end deadline.
    6. Returns a new state only when everything succeeds.
    """

    def __init__(
        self,
        config: NetworkConfig,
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

    def _validate_network_state(
        self,
        state: NetworkState,
    ) -> None:
        expected_links = set(
            self.config.link_by_id
        )

        actual_links = set(
            state.ports
        )

        if actual_links != expected_links:
            raise ValueError(
                "network state does not match network topology: "
                f"expected links {sorted(expected_links)}, "
                f"received {sorted(actual_links)}"
            )

        for link_id, link in self.config.link_by_id.items():
            expected_priorities = set(
                link.port_config.queue_by_priority
            )

            actual_priorities = set(
                state.ports[link_id]
            )

            if actual_priorities != expected_priorities:
                raise ValueError(
                    f"state for link {link_id!r} must contain "
                    f"priorities {sorted(expected_priorities)}, "
                    f"but contains {sorted(actual_priorities)}"
                )

    def _path_error(
        self,
        flow: FlowRequest,
        path: QueuePath,
    ) -> str | None:
        """
        Return an error message when the queue-level path is invalid.
        """

        links = self.config.link_by_id
        current_node = flow.source
        visited_nodes = {flow.source}

        for hop_index, hop in enumerate(path.hops):
            link = links.get(hop.link_id)

            if link is None:
                return (
                    f"hop {hop_index} refers to unknown link "
                    f"{hop.link_id!r}"
                )

            if link.source != current_node:
                return (
                    f"hop {hop_index} is disconnected: "
                    f"expected a link leaving {current_node!r}, "
                    f"but {link.link_id!r} leaves {link.source!r}"
                )

            if (
                hop.priority
                not in link.port_config.queue_by_priority
            ):
                return (
                    f"priority {hop.priority} does not exist "
                    f"on link {link.link_id!r}"
                )

            if link.destination in visited_nodes:
                return (
                    f"path contains a loop through node "
                    f"{link.destination!r}"
                )

            visited_nodes.add(link.destination)
            current_node = link.destination

        if current_node != flow.destination:
            return (
                f"path ends at {current_node!r}, "
                f"but flow destination is {flow.destination!r}"
            )

        return None

    @staticmethod
    def _copy_ports(
        ports: Mapping[
            str,
            Mapping[int, QueueState],
        ],
    ) -> dict[str, dict[int, QueueState]]:
        """
        Copy the dictionary structure.

        QueueState objects are immutable, so they do not need to
        be copied.
        """

        return {
            link_id: dict(queue_states)
            for link_id, queue_states in ports.items()
        }

    @staticmethod
    def _input_for_hop(
        hop_index: int,
        current_link: DirectedLink,
        previous_link: DirectedLink | None,
    ) -> tuple[str, float, float, bool]:
        """
        Determine how traffic reaches the current output queue.

        First hop:
            Locally generated traffic. No input-link shaping.

        Later hops:
            Transit traffic shaped by the previous physical link.
        """

        if hop_index == 0:
            return (
                current_link.link_id,
                current_link.port_config.link_rate_bps,
                current_link.port_config.max_packet_bits,
                True,
            )

        if previous_link is None:
            raise RuntimeError(
                "previous_link is required after the first hop"
            )

        return (
            previous_link.link_id,
            previous_link.port_config.link_rate_bps,
            previous_link.port_config.max_packet_bits,
            False,
        )

    def evaluate_path(
        self,
        current_state: NetworkState,
        flow: FlowRequest,
        path: QueuePath,
    ) -> NetworkValidationResult:
        """
        Evaluate a complete path without modifying current_state.
        """

        self._validate_network_state(
            current_state
        )

        path_error = self._path_error(
            flow,
            path,
        )

        if path_error is not None:
            return NetworkValidationResult(
                feasible=False,
                flow=flow,
                path=path,
                hop_results=(),
                guaranteed_delay_s=0.0,
                final_burst_bits=flow.arrival.burst_bits,
                failure=NetworkFailure(
                    kind="invalid_path",
                    message=path_error,
                ),
                new_state=None,
            )

        links = self.config.link_by_id

        # Temporary state used during evaluation.
        proposed_ports = self._copy_ports(
            current_state.ports
        )

        hop_results: list[HopValidation] = []

        incoming_burst_bits = (
            flow.arrival.burst_bits
        )

        guaranteed_delay_s = 0.0
        previous_link: DirectedLink | None = None

        for hop_index, hop in enumerate(path.hops):
            link = links[hop.link_id]

            queue_config = (
                link.port_config
                .queue_by_priority[hop.priority]
            )

            (
                input_link_id,
                input_link_rate_bps,
                input_link_max_packet_bits,
                is_local,
            ) = self._input_for_hop(
                hop_index=hop_index,
                current_link=link,
                previous_link=previous_link,
            )

            candidate = InputLinkTraffic(
                input_link_id=input_link_id,
                input_link_rate_bps=input_link_rate_bps,
                input_link_max_packet_bits=(
                    input_link_max_packet_bits
                ),
                arrival=TokenBucket(
                    rate_bps=flow.arrival.rate_bps,
                    burst_bits=incoming_burst_bits,
                ),
                is_local=is_local,
            )

            port_validator = (
                StrictPriorityDNCValidator(
                    link.port_config,
                    semantic_profile=(
                        self.semantic_profile
                    ),
                )
            )

            port_result = (
                port_validator.evaluate_candidate(
                    current_states=proposed_ports[
                        link.link_id
                    ],
                    candidate_priority=hop.priority,
                    candidate=candidate,
                )
            )

            # Chameleon reserves the configured queue delay D_q.
            assigned_delay_s = (
                queue_config.delay_budget_s
            )

            guaranteed_delay_after_hop = (
                guaranteed_delay_s
                + assigned_delay_s
            )

            # b_next = b_current + r_f * D_q
            outgoing_burst_bits = (
                incoming_burst_bits
                + flow.arrival.rate_bps
                * assigned_delay_s
            )

            hop_result = HopValidation(
                hop_index=hop_index,
                hop=hop,
                input_link_id=input_link_id,
                input_link_rate_bps=input_link_rate_bps,
                incoming_burst_bits=incoming_burst_bits,
                outgoing_burst_bits=outgoing_burst_bits,
                assigned_delay_s=assigned_delay_s,
                cumulative_guaranteed_delay_s=(
                    guaranteed_delay_after_hop
                ),
                port_result=port_result,
            )

            hop_results.append(hop_result)

            # The candidate might break its own queue or an
            # already reserved lower-priority queue.
            if not port_result.feasible:
                failed_priorities = (
                    port_result.failed_priorities
                )

                return NetworkValidationResult(
                    feasible=False,
                    flow=flow,
                    path=path,
                    hop_results=tuple(hop_results),
                    guaranteed_delay_s=(
                        guaranteed_delay_after_hop
                    ),
                    final_burst_bits=(
                        outgoing_burst_bits
                    ),
                    failure=NetworkFailure(
                        kind="queue_violation",
                        message=(
                            f"DNC violation at hop "
                            f"{hop_index} on link "
                            f"{link.link_id!r}; failed "
                            f"priorities: "
                            f"{failed_priorities}"
                        ),
                        hop_index=hop_index,
                        link_id=link.link_id,
                        failed_priorities=(
                            failed_priorities
                        ),
                    ),
                    new_state=None,
                )

            # Reserve the candidate only in the temporary state.
            proposed_ports[
                link.link_id
            ][hop.priority] = (
                add_flow_to_queue_state(
                    state=proposed_ports[
                        link.link_id
                    ][hop.priority],
                    candidate=candidate,
                )
            )

            guaranteed_delay_s = (
                guaranteed_delay_after_hop
            )

            # Check the flow's end-to-end deadline.
            if (
                guaranteed_delay_s
                > flow.deadline_s
            ):
                return NetworkValidationResult(
                    feasible=False,
                    flow=flow,
                    path=path,
                    hop_results=tuple(hop_results),
                    guaranteed_delay_s=(
                        guaranteed_delay_s
                    ),
                    final_burst_bits=(
                        outgoing_burst_bits
                    ),
                    failure=NetworkFailure(
                        kind="deadline_violation",
                        message=(
                            "end-to-end assigned delay "
                            f"{guaranteed_delay_s:.9f} s "
                            "exceeds flow deadline "
                            f"{flow.deadline_s:.9f} s"
                        ),
                        hop_index=hop_index,
                        link_id=link.link_id,
                    ),
                    new_state=None,
                )

            incoming_burst_bits = (
                outgoing_burst_bits
            )

            previous_link = link

        return NetworkValidationResult(
            feasible=True,
            flow=flow,
            path=path,
            hop_results=tuple(hop_results),
            guaranteed_delay_s=guaranteed_delay_s,
            final_burst_bits=incoming_burst_bits,
            failure=None,
            new_state=NetworkState(
                ports=proposed_ports
            ),
        )

    def start_prefix(
        self,
        *,
        current_state: NetworkState,
        flow: FlowRequest,
    ) -> NetworkPrefixContinuation:
        """Prepare a state once for an append-only prefix search."""

        self._validate_network_state(current_state)
        return NetworkPrefixContinuation(
            flow=flow,
            path=None,
            proposed_ports=self._copy_ports(current_state.ports),
            hop_results=(),
            incoming_burst_bits=flow.arrival.burst_bits,
            guaranteed_delay_s=0.0,
            previous_link=None,
            current_node=flow.source,
            visited_nodes=frozenset((flow.source,)),
        )

    def extend_prefix(
        self,
        *,
        continuation: NetworkPrefixContinuation,
        hop: QueueHop,
    ) -> tuple[
        NetworkPrefixContinuation | None,
        NetworkValidationResult,
    ]:
        """
        Validate only one appended hop.

        This is mathematically identical to reevaluating the complete
        prefix, but reuses the prepared snapshot and all prior hop work.
        """

        flow = continuation.flow
        link = self.config.link_by_id.get(hop.link_id)
        prior_hops = (
            ()
            if continuation.path is None
            else continuation.path.hops
        )
        path = QueuePath(hops=prior_hops + (hop,))

        error: str | None = None
        if link is None:
            error = f"unknown link {hop.link_id!r}"
        elif link.source != continuation.current_node:
            error = (
                f"disconnected link {link.link_id!r}: expected a link "
                f"leaving {continuation.current_node!r}"
            )
        elif hop.priority not in link.port_config.queue_by_priority:
            error = (
                f"priority {hop.priority} does not exist on link "
                f"{link.link_id!r}"
            )
        elif link.destination in continuation.visited_nodes:
            error = f"path contains a loop through node {link.destination!r}"

        if error is not None:
            return (
                None,
                NetworkValidationResult(
                    feasible=False,
                    flow=flow,
                    path=path,
                    hop_results=continuation.hop_results,
                    guaranteed_delay_s=continuation.guaranteed_delay_s,
                    final_burst_bits=continuation.incoming_burst_bits,
                    failure=NetworkFailure(
                        kind="invalid_path",
                        message=error,
                    ),
                    new_state=None,
                ),
            )

        assert link is not None
        queue_config = link.port_config.queue_by_priority[hop.priority]
        hop_index = len(prior_hops)
        (
            input_link_id,
            input_link_rate_bps,
            input_link_max_packet_bits,
            is_local,
        ) = self._input_for_hop(
            hop_index=hop_index,
            current_link=link,
            previous_link=continuation.previous_link,
        )
        candidate = InputLinkTraffic(
            input_link_id=input_link_id,
            input_link_rate_bps=input_link_rate_bps,
            input_link_max_packet_bits=(
                input_link_max_packet_bits
            ),
            arrival=TokenBucket(
                rate_bps=flow.arrival.rate_bps,
                burst_bits=continuation.incoming_burst_bits,
            ),
            is_local=is_local,
        )
        port_result = StrictPriorityDNCValidator(
            link.port_config,
            semantic_profile=self.semantic_profile,
        ).evaluate_candidate(
            current_states=continuation.proposed_ports[link.link_id],
            candidate_priority=hop.priority,
            candidate=candidate,
        )
        assigned_delay_s = queue_config.delay_budget_s
        guaranteed_delay_s = (
            continuation.guaranteed_delay_s + assigned_delay_s
        )
        outgoing_burst_bits = (
            continuation.incoming_burst_bits
            + flow.arrival.rate_bps * assigned_delay_s
        )
        hop_result = HopValidation(
            hop_index=hop_index,
            hop=hop,
            input_link_id=input_link_id,
            input_link_rate_bps=input_link_rate_bps,
            incoming_burst_bits=continuation.incoming_burst_bits,
            outgoing_burst_bits=outgoing_burst_bits,
            assigned_delay_s=assigned_delay_s,
            cumulative_guaranteed_delay_s=guaranteed_delay_s,
            port_result=port_result,
        )
        hop_results = continuation.hop_results + (hop_result,)

        if not port_result.feasible:
            failed_priorities = port_result.failed_priorities
            return (
                None,
                NetworkValidationResult(
                    feasible=False,
                    flow=flow,
                    path=path,
                    hop_results=hop_results,
                    guaranteed_delay_s=guaranteed_delay_s,
                    final_burst_bits=outgoing_burst_bits,
                    failure=NetworkFailure(
                        kind="queue_violation",
                        message=(
                            f"DNC violation at hop {hop_index} on link "
                            f"{link.link_id!r}; failed priorities: "
                            f"{failed_priorities}"
                        ),
                        hop_index=hop_index,
                        link_id=link.link_id,
                        failed_priorities=failed_priorities,
                    ),
                    new_state=None,
                ),
            )

        if guaranteed_delay_s > flow.deadline_s:
            return (
                None,
                NetworkValidationResult(
                    feasible=False,
                    flow=flow,
                    path=path,
                    hop_results=hop_results,
                    guaranteed_delay_s=guaranteed_delay_s,
                    final_burst_bits=outgoing_burst_bits,
                    failure=NetworkFailure(
                        kind="deadline_violation",
                        message=(
                            "end-to-end assigned delay "
                            f"{guaranteed_delay_s:.9f} s exceeds flow "
                            f"deadline {flow.deadline_s:.9f} s"
                        ),
                        hop_index=hop_index,
                        link_id=link.link_id,
                    ),
                    new_state=None,
                ),
            )

        proposed_ports = dict(continuation.proposed_ports)
        selected_port = dict(proposed_ports[link.link_id])
        selected_port[hop.priority] = add_flow_to_queue_state(
            state=selected_port[hop.priority],
            candidate=candidate,
        )
        proposed_ports[link.link_id] = selected_port
        child = NetworkPrefixContinuation(
            flow=flow,
            path=path,
            proposed_ports=proposed_ports,
            hop_results=hop_results,
            incoming_burst_bits=outgoing_burst_bits,
            guaranteed_delay_s=guaranteed_delay_s,
            previous_link=link,
            current_node=link.destination,
            visited_nodes=continuation.visited_nodes | {link.destination},
        )
        return (
            child,
            NetworkValidationResult(
                feasible=True,
                flow=flow,
                path=path,
                hop_results=hop_results,
                guaranteed_delay_s=guaranteed_delay_s,
                final_burst_bits=outgoing_burst_bits,
                failure=None,
                new_state=NetworkState(ports=proposed_ports),
            ),
        )
