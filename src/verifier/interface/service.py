from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite

from .api_models import (
    API_VERSION,
    ENGINE_VERSION,
    FlowSpec,
    HopReport,
    LinkSpec,
    NetworkStateSnapshot,
    QueueReport,
    QueueHopSpec,
    QueueTrafficAggregate,
    ReservationOperation,
    StateDelta,
    TokenBucketSpec,
    TopologySpec,
    ValidationFailure,
    ValidationRequest,
    ValidationResponse,
)
from ..engine.arrival_curves import (
    add_flow_to_queue_state,
)
from ..engine.models import (
    InputLinkTraffic,
    PortConfig,
    QueueConfig,
    QueueState,
    QueueValidation,
    TokenBucket,
)
from ..engine.network_models import (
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
from ..engine.network_validator import (
    NetworkDNCValidator,
)
from ..engine.strict_priority import StrictPriorityDNCValidator
from ..engine.semantics import (
    DEFAULT_SEMANTIC_PROFILE,
    ValidatorSemanticProfile,
    resolve_semantic_profile,
)


@dataclass(frozen=True, slots=True)
class _DNCContinuationHandle:
    """Opaque continuation bound to exactly one prepared session."""

    owner: object
    token: object


class _DNCValidationSession:
    """Concrete opaque continuation session used by the public service."""

    def __init__(
        self,
        *,
        service: "DNCValidatorService",
        state: NetworkStateSnapshot,
        flow: FlowSpec,
        enforce_end_to_end_deadline: bool,
    ) -> None:
        self._service = service
        self._public_flow = flow
        self._continuation_owner = object()
        self._continuations: dict[
            object,
            NetworkPrefixContinuation,
        ] = {}
        internal_flow = service._build_flow(flow)
        if not enforce_end_to_end_deadline:
            internal_flow = FlowRequest(
                flow_id=internal_flow.flow_id,
                source=internal_flow.source,
                destination=internal_flow.destination,
                arrival=internal_flow.arrival,
                deadline_s=max(internal_flow.deadline_s, 1_000_000.0),
            )
        self._root = service._validator.start_prefix(
            current_state=service._build_network_state(state),
            flow=internal_flow,
        )

    def extend(
        self,
        *,
        continuation: object | None,
        hop: QueueHopSpec,
        request_id: str,
    ) -> tuple[object | None, ValidationResponse]:
        if continuation is None:
            parent = self._root
        else:
            if (
                not isinstance(
                    continuation,
                    _DNCContinuationHandle,
                )
                or continuation.owner
                is not self._continuation_owner
            ):
                raise TypeError(
                    "continuation was created by another "
                    "validation session"
                )
            try:
                parent = self._continuations[
                    continuation.token
                ]
            except KeyError as error:
                raise TypeError(
                    "continuation is not registered with this "
                    "validation session"
                ) from error

        child, result = self._service._validator.extend_prefix(
            continuation=parent,
            hop=QueueHop(
                link_id=hop.link_id,
                priority=hop.priority,
            ),
        )
        return (
            (
                None
                if child is None
                else self._register_continuation(
                    child
                )
            ),
            self._service._response_from_result(
                request_id=request_id,
                flow=self._public_flow,
                result=result,
            ),
        )

    def _register_continuation(
        self,
        continuation: NetworkPrefixContinuation,
    ) -> _DNCContinuationHandle:
        token = object()
        self._continuations[token] = continuation
        return _DNCContinuationHandle(
            owner=self._continuation_owner,
            token=token,
        )


class DNCValidatorService:
    """
    Stable black-box API around the DNC implementation.

    Construct one instance for a fixed topology and reuse it.

    The service is stateless:
    - it never commits reservations;
    - it never modifies the supplied snapshot;
    - an accepted result returns only a state delta.

    ``semantic_profile`` is mandatory provenance even though it has a
    backwards-compatible default.  ``theory_tight`` is the standalone
    default; select ``chameleon_compat`` explicitly for released-Java
    compatibility experiments.
    """

    def __init__(
        self,
        topology: TopologySpec,
        semantic_profile: (
            ValidatorSemanticProfile | str
        ) = DEFAULT_SEMANTIC_PROFILE,
    ) -> None:
        self._topology_spec = topology
        self._topology_sha256 = self._hash_topology(
            topology
        )
        self._semantic_profile = (
            resolve_semantic_profile(
                semantic_profile
            )
        )

        self._network_config = (
            self._build_network_config(
                topology
            )
        )

        self._validator = (
            NetworkDNCValidator(
                self._network_config,
                semantic_profile=(
                    self._semantic_profile
                ),
            )
        )

    @property
    def topology(self) -> TopologySpec:
        return self._topology_spec

    @property
    def semantic_profile(
        self,
    ) -> ValidatorSemanticProfile:
        """The explicit mathematical compatibility contract in use."""

        return self._semantic_profile

    @property
    def topology_sha256(self) -> str:
        """Canonical digest of the topology governing every response."""

        return self._topology_sha256

    def validate(
        self,
        request: ValidationRequest,
    ) -> ValidationResponse:
        try:
            state = self._build_network_state(
                request.state
            )

            flow = self._build_flow(
                request.flow
            )

            path = QueuePath(
                hops=tuple(
                    QueueHop(
                        link_id=hop.link_id,
                        priority=hop.priority,
                    )
                    for hop in request.path.hops
                )
            )

            result = self._validator.evaluate_path(
                current_state=state,
                flow=flow,
                path=path,
            )

        except (
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            return self._invalid_request(
                request_id=request.request_id,
                message=str(error),
                semantic_profile=(
                    self._semantic_profile.value
                ),
                topology_sha256=(
                    self._topology_sha256
                ),
            )

        return self._response_from_result(
            request_id=request.request_id,
            flow=request.flow,
            result=result,
        )

    def prepare_prefix_session(
        self,
        *,
        state: NetworkStateSnapshot,
        flow: FlowSpec,
        enforce_end_to_end_deadline: bool,
    ) -> _DNCValidationSession:
        """
        Prepare a snapshot once and reuse prior DNC work across branches.
        """

        return _DNCValidationSession(
            service=self,
            state=state,
            flow=flow,
            enforce_end_to_end_deadline=enforce_end_to_end_deadline,
        )

    def inspect_state(
        self,
        *,
        state: NetworkStateSnapshot,
    ) -> tuple[QueueReport, ...]:
        """Calculate baseline DNC pressure inputs once for a snapshot."""

        internal_state = self._build_network_state(state)
        reports: list[QueueReport] = []
        for link in sorted(
            self._network_config.links,
            key=lambda item: item.link_id,
        ):
            validator = StrictPriorityDNCValidator(
                link.port_config,
                semantic_profile=(
                    self._semantic_profile
                ),
            )
            queue_states = internal_state.ports[link.link_id]
            for priority, queue in sorted(
                link.port_config.queue_by_priority.items()
            ):
                bounds = validator.bounds_for_queue(
                    queue_states,
                    priority,
                )
                reports.append(
                    self._build_queue_report(
                        link_id=link.link_id,
                        priority=priority,
                        validation=QueueValidation(
                            queue=queue,
                            bounds=bounds,
                            delay_ok=validator.resource_limit_ok(
                                bounds.delay_bound_s,
                                queue.delay_budget_s,
                            ),
                            buffer_ok=validator.resource_limit_ok(
                                bounds.backlog_bound_bits,
                                queue.buffer_bits,
                            ),
                        ),
                    )
                )
        return tuple(reports)

    def validate_many(
        self,
        requests: Iterable[ValidationRequest],
    ) -> tuple[ValidationResponse, ...]:
        """
        Validate independent requests using the same topology.
        """

        return tuple(
            self.validate(request)
            for request in requests
        )

    # ------------------------------------------------------------------
    # Topology conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_topology(
        topology: TopologySpec,
    ) -> str:
        canonical = {
            "links": [
                {
                    "link_id": link.link_id,
                    "source": link.source,
                    "destination": link.destination,
                    "link_rate_bps": (
                        float(link.link_rate_bps).hex()
                    ),
                    "processing_overhead_s": (
                        float(
                            link.processing_overhead_s
                        ).hex()
                    ),
                    "max_packet_bits": (
                        float(link.max_packet_bits).hex()
                    ),
                    "queues": [
                        {
                            "queue_id": queue.queue_id,
                            "priority": queue.priority,
                            "delay_budget_s": (
                                float(
                                    queue.delay_budget_s
                                ).hex()
                            ),
                            "buffer_bits": (
                                float(queue.buffer_bits).hex()
                            ),
                        }
                        for queue in sorted(
                            link.queues,
                            key=lambda item: (
                                item.priority,
                                item.queue_id,
                            ),
                        )
                    ],
                }
                for link in sorted(
                    topology.links,
                    key=lambda item: item.link_id,
                )
            ]
        }
        return sha256(
            json.dumps(
                canonical,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _build_network_config(
        topology: TopologySpec,
    ) -> NetworkConfig:
        return NetworkConfig(
            links=tuple(
                DNCValidatorService._build_link(
                    link
                )
                for link in topology.links
            )
        )

    @staticmethod
    def _build_link(
        link: LinkSpec,
    ) -> DirectedLink:
        return DirectedLink(
            link_id=link.link_id,
            source=link.source,
            destination=link.destination,
            port_config=PortConfig(
                link_rate_bps=link.link_rate_bps,
                processing_overhead_s=(
                    link.processing_overhead_s
                ),
                max_packet_bits=(
                    link.max_packet_bits
                ),
                queues=tuple(
                    QueueConfig(
                        queue_id=queue.queue_id,
                        priority=queue.priority,
                        delay_budget_s=(
                            queue.delay_budget_s
                        ),
                        buffer_bits=(
                            queue.buffer_bits
                        ),
                    )
                    for queue in link.queues
                ),
            ),
        )

    # ------------------------------------------------------------------
    # State conversion
    # ------------------------------------------------------------------

    def _build_network_state(
        self,
        snapshot: NetworkStateSnapshot,
    ) -> NetworkState:
        empty_state = NetworkState.empty(
            self._network_config
        )

        ports = {
            link_id: dict(queue_states)
            for link_id, queue_states
            in empty_state.ports.items()
        }

        for aggregate in snapshot.queue_traffic:
            self._add_aggregate(
                ports=ports,
                aggregate=aggregate,
            )

        return NetworkState(
            ports=ports
        )

    def _add_aggregate(
        self,
        ports: dict[
            str,
            dict[int, QueueState],
        ],
        aggregate: QueueTrafficAggregate,
    ) -> None:
        if aggregate.link_id not in ports:
            raise ValueError(
                "unknown state link "
                f"{aggregate.link_id!r}"
            )

        if (
            aggregate.priority
            not in ports[aggregate.link_id]
        ):
            raise ValueError(
                f"priority {aggregate.priority} "
                "does not exist on link "
                f"{aggregate.link_id!r}"
            )

        output_link = (
            self._network_config
            .link_by_id[aggregate.link_id]
        )

        # A local aggregate uses the output link itself as its
        # synthetic ingress identity. A transit aggregate must
        # name a physical link that enters the output link's
        # source node. These are the same conventions used when
        # the network validator creates reservation deltas.
        topology_local = (
            aggregate.input_link_id
            == aggregate.link_id
        )

        input_link = (
            output_link
            if topology_local
            else self._network_config.link_by_id.get(
                aggregate.input_link_id
            )
        )

        if input_link is None:
            raise ValueError(
                "unknown state input link "
                f"{aggregate.input_link_id!r}"
            )

        if (
            not topology_local
            and input_link.destination
            != output_link.source
        ):
            raise ValueError(
                "state input link "
                f"{aggregate.input_link_id!r} "
                "does not enter the source of "
                f"output link {aggregate.link_id!r}"
            )

        if aggregate.is_local != topology_local:
            raise ValueError(
                "state aggregate for output link "
                f"{aggregate.link_id!r} declares "
                f"is_local={aggregate.is_local}, but "
                "the topology-derived value is "
                f"{topology_local}"
            )

        topology_input_rate_bps = (
            input_link.port_config.link_rate_bps
        )

        if (
            aggregate.input_link_rate_bps
            != topology_input_rate_bps
        ):
            raise ValueError(
                "state input link "
                f"{aggregate.input_link_id!r} declares "
                "capacity "
                f"{aggregate.input_link_rate_bps}, but "
                "the topology defines "
                f"{topology_input_rate_bps}"
            )

        current_queue_state = (
            ports[aggregate.link_id][
                aggregate.priority
            ]
        )

        ports[
            aggregate.link_id
        ][
            aggregate.priority
        ] = add_flow_to_queue_state(
            state=current_queue_state,
            candidate=InputLinkTraffic(
                input_link_id=(
                    aggregate.input_link_id
                ),
                input_link_rate_bps=(
                    topology_input_rate_bps
                ),
                input_link_max_packet_bits=(
                    input_link.port_config.max_packet_bits
                ),
                arrival=TokenBucket(
                    rate_bps=(
                        aggregate.arrival.rate_bps
                    ),
                    burst_bits=(
                        aggregate.arrival.burst_bits
                    ),
                ),
                is_local=topology_local,
            ),
        )

    @staticmethod
    def _build_flow(
        flow: FlowSpec,
    ) -> FlowRequest:
        return FlowRequest(
            flow_id=flow.flow_id,
            source=flow.source,
            destination=flow.destination,
            arrival=TokenBucket(
                rate_bps=flow.arrival.rate_bps,
                burst_bits=flow.arrival.burst_bits,
            ),
            deadline_s=flow.deadline_s,
        )

    # ------------------------------------------------------------------
    # Result conversion
    # ------------------------------------------------------------------

    def _response_from_result(
        self,
        *,
        request_id: str | None,
        flow: FlowSpec,
        result: NetworkValidationResult,
    ) -> ValidationResponse:
        hop_reports = tuple(
            self._build_hop_report(hop)
            for hop in result.hop_results
        )
        if result.feasible:
            return ValidationResponse(
                api_version=API_VERSION,
                engine_version=ENGINE_VERSION,
                semantic_profile=(
                    self._semantic_profile.value
                ),
                topology_sha256=(
                    self._topology_sha256
                ),
                status="accepted",
                request_id=request_id,
                guaranteed_delay_s=result.guaranteed_delay_s,
                final_burst_bits=result.final_burst_bits,
                hop_reports=hop_reports,
                failure=None,
                state_delta=self._build_state_delta(
                    flow=flow,
                    hop_reports=hop_reports,
                ),
            )
        return ValidationResponse(
            api_version=API_VERSION,
            engine_version=ENGINE_VERSION,
            semantic_profile=(
                self._semantic_profile.value
            ),
            topology_sha256=(
                self._topology_sha256
            ),
            status="rejected",
            request_id=request_id,
            guaranteed_delay_s=result.guaranteed_delay_s,
            final_burst_bits=result.final_burst_bits,
            hop_reports=hop_reports,
            failure=self._build_failure(
                internal_failure=result.failure,
                hop_reports=hop_reports,
            ),
            state_delta=None,
        )

    @staticmethod
    def _finite_or_none(
        value: float,
    ) -> float | None:
        if isfinite(value):
            return value

        return None

    @classmethod
    def _build_queue_report(
        cls,
        *,
        link_id: str,
        priority: int,
        validation: QueueValidation,
    ) -> QueueReport:
        return QueueReport(
            link_id=link_id,
            priority=priority,
            queue_id=validation.queue.queue_id,
            stable=validation.bounds.stable,
            arrival_rate_bps=(
                validation.bounds.long_term_arrival_rate_bps
            ),
            service_rate_bps=(
                validation.bounds.long_term_service_rate_bps
            ),
            rate_excess_bps=validation.rate_excess_bps,
            delay_bound_s=cls._finite_or_none(
                validation.bounds.delay_bound_s
            ),
            delay_budget_s=validation.queue.delay_budget_s,
            delay_excess_s=validation.delay_excess_s,
            backlog_bound_bits=cls._finite_or_none(
                validation.bounds.backlog_bound_bits
            ),
            buffer_bits=validation.queue.buffer_bits,
            buffer_excess_bits=validation.buffer_excess_bits,
            failure_types=validation.failure_types,
        )

    @classmethod
    def _build_hop_report(
        cls,
        hop: HopValidation,
    ) -> HopReport:
        """
        Convert internal validator classes into public API classes.

        Internal mathematical classes never cross the public
        black-box boundary.
        """

        queue_reports = tuple(
            cls._build_queue_report(
                link_id=hop.hop.link_id,
                priority=priority,
                validation=validation,
            )
            for priority, validation
            in sorted(
                hop.port_result.queue_results.items()
            )
        )

        return HopReport(
            hop_index=hop.hop_index,
            link_id=hop.hop.link_id,
            selected_priority=(
                hop.hop.priority
            ),
            input_link_id=(
                hop.input_link_id
            ),
            input_link_rate_bps=(
                hop.input_link_rate_bps
            ),
            incoming_burst_bits=(
                hop.incoming_burst_bits
            ),
            outgoing_burst_bits=(
                hop.outgoing_burst_bits
            ),
            assigned_delay_s=(
                hop.assigned_delay_s
            ),
            cumulative_guaranteed_delay_s=(
                hop.cumulative_guaranteed_delay_s
            ),
            queue_reports=queue_reports,
        )

    @staticmethod
    def _build_failure(
        internal_failure: NetworkFailure | None,
        hop_reports: tuple[HopReport, ...],
    ) -> ValidationFailure:
        if internal_failure is None:
            return ValidationFailure(
                kind="invalid_request",
                message=(
                    "validator returned no failure details"
                ),
            )

        first_queue_failure: (
            QueueReport | None
        ) = None

        if internal_failure.hop_index is not None:
            matching_hop = next(
                (
                    hop
                    for hop in hop_reports
                    if (
                        hop.hop_index
                        == internal_failure.hop_index
                    )
                ),
                None,
            )

            if matching_hop is not None:
                first_queue_failure = next(
                    (
                        queue
                        for queue
                        in matching_hop.queue_reports
                        if queue.failure_types
                    ),
                    None,
                )

        if first_queue_failure is None:
            return ValidationFailure(
                kind=internal_failure.kind,
                message=internal_failure.message,
                hop_index=(
                    internal_failure.hop_index
                ),
                link_id=(
                    internal_failure.link_id
                ),
            )

        return ValidationFailure(
            kind=internal_failure.kind,
            message=internal_failure.message,
            hop_index=(
                internal_failure.hop_index
            ),
            link_id=(
                internal_failure.link_id
            ),
            priority=(
                first_queue_failure.priority
            ),
            queue_id=(
                first_queue_failure.queue_id
            ),
            failure_types=(
                first_queue_failure.failure_types
            ),
            rate_excess_bps=(
                first_queue_failure.rate_excess_bps
            ),
            delay_excess_s=(
                first_queue_failure.delay_excess_s
            ),
            buffer_excess_bits=(
                first_queue_failure
                .buffer_excess_bits
            ),
        )

    @staticmethod
    def _build_state_delta(
        flow: FlowSpec,
        hop_reports: tuple[HopReport, ...],
    ) -> StateDelta:
        return StateDelta(
            operations=tuple(
                ReservationOperation(
                    operation="add",
                    flow_id=flow.flow_id,
                    link_id=hop.link_id,
                    priority=(
                        hop.selected_priority
                    ),
                    input_link_id=(
                        hop.input_link_id
                    ),
                    input_link_rate_bps=(
                        hop.input_link_rate_bps
                    ),
                    arrival=TokenBucketSpec(
                        rate_bps=(
                            flow.arrival.rate_bps
                        ),
                        burst_bits=(
                            hop.incoming_burst_bits
                        ),
                    ),
                    is_local=(
                        hop.hop_index == 0
                    ),
                )
                for hop in hop_reports
            )
        )

    @staticmethod
    def _invalid_request(
        request_id: str | None,
        message: str,
        semantic_profile: str | None = None,
        topology_sha256: str | None = None,
    ) -> ValidationResponse:
        return ValidationResponse(
            api_version=API_VERSION,
            engine_version=ENGINE_VERSION,
            semantic_profile=semantic_profile,
            topology_sha256=topology_sha256,
            status="invalid_request",
            request_id=request_id,
            guaranteed_delay_s=None,
            final_burst_bits=None,
            hop_reports=(),
            failure=ValidationFailure(
                kind="invalid_request",
                message=message,
            ),
            state_delta=None,
        )
