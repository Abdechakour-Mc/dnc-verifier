from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import fsum

from ..engine.semantics import (
    DEFAULT_SEMANTIC_PROFILE,
    ValidatorSemanticProfile,
)
from .api_models import (
    API_VERSION,
    ENGINE_VERSION,
    LinkSpec,
    NetworkStateSnapshot,
    QueueSpec,
    QueueTrafficAggregate,
    TokenBucketSpec,
    TopologySpec,
)
from .audit_models import (
    CommittedFlowSpec,
    FlowReplayReport,
    ReplayHopReport,
    StateAuditFailure,
    StateReplayAuditRequest,
    StateReplayAuditResponse,
)
from .service import DNCValidatorService


_AggregateKey = tuple[str, int, str, bool]


@dataclass(frozen=True, slots=True)
class _ResolvedHop:
    link: LinkSpec
    queue: QueueSpec


@dataclass(frozen=True, slots=True)
class _AggregateContribution:
    key: _AggregateKey
    input_link_rate_bps: float
    rate_bps: float
    burst_bits: float


class DNCStateReplayAuditor:
    """
    Stand-alone, flow-level referee for a claimed committed network state.

    The auditor depends only on the verifier package. In particular, it does
    not consume controller deltas or state-manager aggregates. It rebuilds
    ingress identities from the topology and each physical path:

    * the first hop is local and uses the output link as its synthetic ingress;
    * every later hop uses the immediately preceding physical link;
    * one source token bucket is carried along the path using
      ``b_next = b_current + r_f * D_q``.

    After replay, equivalent aggregate fragments are canonicalized, an
    optional claimed snapshot is compared with the reconstruction, and the
    complete reconstructed state is checked for DNC queue feasibility.
    """

    def __init__(
        self,
        topology: TopologySpec,
        semantic_profile: (
            ValidatorSemanticProfile | str
        ) = DEFAULT_SEMANTIC_PROFILE,
    ) -> None:
        self._topology = topology
        self._link_by_id = {
            link.link_id: link
            for link in topology.links
        }
        self._service = DNCValidatorService(
            topology,
            semantic_profile=semantic_profile,
        )

    @property
    def topology(self) -> TopologySpec:
        return self._topology

    @property
    def semantic_profile(
        self,
    ) -> ValidatorSemanticProfile:
        return self._service.semantic_profile

    def audit(
        self,
        request: StateReplayAuditRequest,
    ) -> StateReplayAuditResponse:
        failures: list[StateAuditFailure] = []
        reports: list[FlowReplayReport] = []
        contributions: list[_AggregateContribution] = []

        flow_id_counts = Counter(
            committed.flow.flow_id
            for committed in request.committed_flows
        )
        duplicate_ids = {
            flow_id
            for flow_id, count in flow_id_counts.items()
            if count > 1
        }

        for flow_id in sorted(duplicate_ids):
            failures.append(
                StateAuditFailure(
                    kind="duplicate_flow_id",
                    flow_id=flow_id,
                    message=(
                        f"flow ID {flow_id!r} occurs "
                        f"{flow_id_counts[flow_id]} times; duplicate "
                        "identities are excluded from replay"
                    ),
                )
            )

        for committed in request.committed_flows:
            if committed.flow.flow_id in duplicate_ids:
                continue

            resolved_hops, path_failure = self._resolve_path(
                committed
            )
            if path_failure is not None:
                failures.append(path_failure)
                continue

            flow_report, flow_contributions = self._replay_flow(
                committed=committed,
                resolved_hops=resolved_hops,
            )
            reports.append(flow_report)
            contributions.extend(flow_contributions)

            if not flow_report.deadline_met:
                failures.append(
                    StateAuditFailure(
                        kind="deadline_violation",
                        flow_id=committed.flow.flow_id,
                        message=(
                            "replayed configured queue delay "
                            f"{flow_report.guaranteed_delay_s:.9f} s "
                            "exceeds flow deadline "
                            f"{committed.flow.deadline_s:.9f} s"
                        ),
                    )
                )

        reconstructed_state = self._canonicalize_contributions(
            contributions
        )

        canonical_claimed_state: NetworkStateSnapshot | None = None
        if request.claimed_state is not None:
            try:
                # This rejects unknown links/priorities, spoofed capacities,
                # disconnected ingress links, and inconsistent local flags
                # before canonicalization.
                self._service.inspect_state(
                    state=request.claimed_state
                )
                canonical_claimed_state = self._canonicalize_snapshot(
                    request.claimed_state
                )
            except (KeyError, TypeError, ValueError) as error:
                failures.append(
                    StateAuditFailure(
                        kind="claimed_state_invalid",
                        message=str(error),
                    )
                )
            else:
                failures.extend(
                    self._compare_states(
                        expected=reconstructed_state,
                        claimed=canonical_claimed_state,
                    )
                )

        queue_reports = self._service.inspect_state(
            state=reconstructed_state
        )
        for queue_report in queue_reports:
            if not queue_report.failure_types:
                continue

            failures.append(
                StateAuditFailure(
                    kind="queue_violation",
                    link_id=queue_report.link_id,
                    priority=queue_report.priority,
                    queue_id=queue_report.queue_id,
                    failure_types=queue_report.failure_types,
                    message=(
                        "reconstructed state violates queue "
                        f"{queue_report.queue_id!r} on link "
                        f"{queue_report.link_id!r}: "
                        f"{queue_report.failure_types}"
                    ),
                )
            )

        return StateReplayAuditResponse(
            api_version=API_VERSION,
            engine_version=ENGINE_VERSION,
            semantic_profile=(
                self.semantic_profile.value
            ),
            topology_sha256=(
                self._service.topology_sha256
            ),
            status="failed" if failures else "passed",
            request_id=request.request_id,
            reconstructed_state=reconstructed_state,
            canonical_claimed_state=canonical_claimed_state,
            flow_reports=tuple(reports),
            queue_reports=queue_reports,
            failures=tuple(failures),
        )

    def _resolve_path(
        self,
        committed: CommittedFlowSpec,
    ) -> tuple[
        tuple[_ResolvedHop, ...],
        StateAuditFailure | None,
    ]:
        flow = committed.flow
        current_node = flow.source
        visited_nodes = {flow.source}
        resolved: list[_ResolvedHop] = []

        for hop_index, hop in enumerate(committed.path.hops):
            link = self._link_by_id.get(hop.link_id)
            if link is None:
                return (), self._path_failure(
                    flow_id=flow.flow_id,
                    hop_index=hop_index,
                    link_id=hop.link_id,
                    priority=hop.priority,
                    message=(
                        f"hop {hop_index} refers to unknown link "
                        f"{hop.link_id!r}"
                    ),
                )

            if link.source != current_node:
                return (), self._path_failure(
                    flow_id=flow.flow_id,
                    hop_index=hop_index,
                    link_id=hop.link_id,
                    priority=hop.priority,
                    message=(
                        f"hop {hop_index} is disconnected: expected "
                        f"a link leaving {current_node!r}, but "
                        f"{link.link_id!r} leaves {link.source!r}"
                    ),
                )

            queue_by_priority = {
                queue.priority: queue
                for queue in link.queues
            }
            queue = queue_by_priority.get(hop.priority)
            if queue is None:
                return (), self._path_failure(
                    flow_id=flow.flow_id,
                    hop_index=hop_index,
                    link_id=hop.link_id,
                    priority=hop.priority,
                    message=(
                        f"priority {hop.priority} does not exist "
                        f"on link {link.link_id!r}"
                    ),
                )

            if link.destination in visited_nodes:
                return (), self._path_failure(
                    flow_id=flow.flow_id,
                    hop_index=hop_index,
                    link_id=hop.link_id,
                    priority=hop.priority,
                    message=(
                        "path contains a loop through node "
                        f"{link.destination!r}"
                    ),
                )

            resolved.append(
                _ResolvedHop(
                    link=link,
                    queue=queue,
                )
            )
            visited_nodes.add(link.destination)
            current_node = link.destination

        if current_node != flow.destination:
            return (), self._path_failure(
                flow_id=flow.flow_id,
                message=(
                    f"path ends at {current_node!r}, but flow "
                    f"destination is {flow.destination!r}"
                ),
            )

        return tuple(resolved), None

    @staticmethod
    def _path_failure(
        *,
        flow_id: str,
        message: str,
        hop_index: int | None = None,
        link_id: str | None = None,
        priority: int | None = None,
    ) -> StateAuditFailure:
        return StateAuditFailure(
            kind="invalid_path",
            flow_id=flow_id,
            hop_index=hop_index,
            link_id=link_id,
            priority=priority,
            message=message,
        )

    @staticmethod
    def _replay_flow(
        *,
        committed: CommittedFlowSpec,
        resolved_hops: tuple[_ResolvedHop, ...],
    ) -> tuple[
        FlowReplayReport,
        tuple[_AggregateContribution, ...],
    ]:
        flow = committed.flow
        burst_bits = flow.arrival.burst_bits
        cumulative_delay_s = 0.0
        previous_link: LinkSpec | None = None
        hop_reports: list[ReplayHopReport] = []
        contributions: list[_AggregateContribution] = []

        for hop_index, resolved in enumerate(resolved_hops):
            link = resolved.link
            queue = resolved.queue
            is_local = hop_index == 0
            input_link = link if is_local else previous_link
            if input_link is None:
                raise RuntimeError(
                    "a transit replay hop requires its predecessor link"
                )

            incoming_burst_bits = burst_bits
            assigned_delay_s = queue.delay_budget_s
            cumulative_delay_s += assigned_delay_s

            # Delay-bound output envelope for alpha(t) = b + r*t:
            # alpha_out(t) = alpha(t + D_q), hence
            # b_next = b_current + r_f * D_q.
            burst_bits = (
                incoming_burst_bits
                + flow.arrival.rate_bps * assigned_delay_s
            )

            contributions.append(
                _AggregateContribution(
                    key=(
                        link.link_id,
                        queue.priority,
                        input_link.link_id,
                        is_local,
                    ),
                    input_link_rate_bps=input_link.link_rate_bps,
                    rate_bps=flow.arrival.rate_bps,
                    burst_bits=incoming_burst_bits,
                )
            )
            hop_reports.append(
                ReplayHopReport(
                    hop_index=hop_index,
                    link_id=link.link_id,
                    priority=queue.priority,
                    input_link_id=input_link.link_id,
                    input_link_rate_bps=input_link.link_rate_bps,
                    is_local=is_local,
                    incoming_burst_bits=incoming_burst_bits,
                    outgoing_burst_bits=burst_bits,
                    assigned_delay_s=assigned_delay_s,
                    cumulative_guaranteed_delay_s=cumulative_delay_s,
                )
            )
            previous_link = link

        return (
            FlowReplayReport(
                flow_id=flow.flow_id,
                deadline_s=flow.deadline_s,
                guaranteed_delay_s=cumulative_delay_s,
                final_burst_bits=burst_bits,
                deadline_met=(
                    cumulative_delay_s
                    <= flow.deadline_s
                ),
                hops=tuple(hop_reports),
            ),
            tuple(contributions),
        )

    @staticmethod
    def _canonicalize_contributions(
        contributions: list[_AggregateContribution],
    ) -> NetworkStateSnapshot:
        grouped: dict[
            _AggregateKey,
            list[_AggregateContribution],
        ] = defaultdict(list)
        for contribution in contributions:
            grouped[contribution.key].append(
                contribution
            )

        aggregates: list[QueueTrafficAggregate] = []
        for key in sorted(grouped):
            link_id, priority, input_link_id, is_local = key
            parts = grouped[key]
            rate_bps = fsum(
                part.rate_bps
                for part in parts
            )
            burst_bits = fsum(
                part.burst_bits
                for part in parts
            )
            if rate_bps == 0.0 and burst_bits == 0.0:
                continue

            aggregates.append(
                QueueTrafficAggregate(
                    link_id=link_id,
                    priority=priority,
                    input_link_id=input_link_id,
                    input_link_rate_bps=(
                        parts[0].input_link_rate_bps
                    ),
                    arrival=TokenBucketSpec(
                        rate_bps=rate_bps,
                        burst_bits=burst_bits,
                    ),
                    is_local=is_local,
                )
            )

        return NetworkStateSnapshot(
            queue_traffic=tuple(aggregates)
        )

    def _canonicalize_snapshot(
        self,
        snapshot: NetworkStateSnapshot,
    ) -> NetworkStateSnapshot:
        contributions: list[_AggregateContribution] = []
        for aggregate in snapshot.queue_traffic:
            output_link = self._link_by_id[aggregate.link_id]
            input_link = (
                output_link
                if aggregate.is_local
                else self._link_by_id[aggregate.input_link_id]
            )
            contributions.append(
                _AggregateContribution(
                    key=(
                        aggregate.link_id,
                        aggregate.priority,
                        input_link.link_id,
                        aggregate.is_local,
                    ),
                    # Canonical states use the topology capacity, never a
                    # redundant caller-provided floating-point spelling.
                    input_link_rate_bps=input_link.link_rate_bps,
                    rate_bps=aggregate.arrival.rate_bps,
                    burst_bits=aggregate.arrival.burst_bits,
                )
            )
        return self._canonicalize_contributions(
            contributions
        )

    @staticmethod
    def _compare_states(
        *,
        expected: NetworkStateSnapshot,
        claimed: NetworkStateSnapshot,
    ) -> tuple[StateAuditFailure, ...]:
        expected_by_key = {
            DNCStateReplayAuditor._aggregate_key(aggregate): aggregate
            for aggregate in expected.queue_traffic
        }
        claimed_by_key = {
            DNCStateReplayAuditor._aggregate_key(aggregate): aggregate
            for aggregate in claimed.queue_traffic
        }
        failures: list[StateAuditFailure] = []

        for key in sorted(
            set(expected_by_key) | set(claimed_by_key)
        ):
            expected_aggregate = expected_by_key.get(key)
            claimed_aggregate = claimed_by_key.get(key)
            link_id, priority, input_link_id, _ = key

            if expected_aggregate is None:
                failures.append(
                    StateAuditFailure(
                        kind="state_mismatch",
                        link_id=link_id,
                        priority=priority,
                        input_link_id=input_link_id,
                        message=(
                            "claimed state contains an unexpected "
                            f"aggregate {key!r}"
                        ),
                    )
                )
                continue

            if claimed_aggregate is None:
                failures.append(
                    StateAuditFailure(
                        kind="state_mismatch",
                        link_id=link_id,
                        priority=priority,
                        input_link_id=input_link_id,
                        message=(
                            "claimed state is missing reconstructed "
                            f"aggregate {key!r}"
                        ),
                    )
                )
                continue

            expected_arrival = expected_aggregate.arrival
            claimed_arrival = claimed_aggregate.arrival
            # This is an integrity comparison, not a noisy physical
            # measurement.  Both the state snapshot and replay aggregate
            # deterministic flow terms with ``fsum``.  A tolerance here
            # would let a claimed state reserve slightly less traffic than
            # the committed-flow ledger while still receiving a passing
            # audit.
            rate_matches = (
                expected_arrival.rate_bps
                == claimed_arrival.rate_bps
            )
            burst_matches = (
                expected_arrival.burst_bits
                == claimed_arrival.burst_bits
            )
            if rate_matches and burst_matches:
                continue

            failures.append(
                StateAuditFailure(
                    kind="state_mismatch",
                    link_id=link_id,
                    priority=priority,
                    input_link_id=input_link_id,
                    message=(
                        f"aggregate {key!r} arrival mismatch: "
                        "reconstructed "
                        f"(r={expected_arrival.rate_bps}, "
                        f"b={expected_arrival.burst_bits}), claimed "
                        f"(r={claimed_arrival.rate_bps}, "
                        f"b={claimed_arrival.burst_bits})"
                    ),
                )
            )

        return tuple(failures)

    @staticmethod
    def _aggregate_key(
        aggregate: QueueTrafficAggregate,
    ) -> _AggregateKey:
        return (
            aggregate.link_id,
            aggregate.priority,
            aggregate.input_link_id,
            aggregate.is_local,
        )
