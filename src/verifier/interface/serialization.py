from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

from .api_models import (
    API_VERSION,
    FlowSpec,
    LinkSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueuePathSpec,
    QueueSpec,
    QueueTrafficAggregate,
    TokenBucketSpec,
    TopologySpec,
    ValidationEnvelope,
    ValidationRequest,
    ValidationResponse,
)
from .service import (
    DNCValidatorService,
)


class PayloadError(ValueError):
    """
    Raised when a JSON-compatible object does not match
    the API contract.
    """


def _mapping(
    value: object,
    field_name: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PayloadError(
            f"{field_name} must be an object"
        )

    return value


def _sequence(
    value: object,
    field_name: str,
) -> list[Any]:
    if not isinstance(value, list):
        raise PayloadError(
            f"{field_name} must be an array"
        )

    return value


def _required(
    data: Mapping[str, Any],
    key: str,
) -> Any:
    if key not in data:
        raise PayloadError(
            f"missing required field {key!r}"
        )

    return data[key]


def _string(
    value: object,
    field_name: str,
) -> str:
    if not isinstance(value, str):
        raise PayloadError(
            f"{field_name} must be a string"
        )

    return value


def _optional_string(
    value: object,
    field_name: str,
) -> str | None:
    if value is None:
        return None

    return _string(
        value,
        field_name,
    )


def _integer(
    value: object,
    field_name: str,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
    ):
        raise PayloadError(
            f"{field_name} must be an integer"
        )

    return value


def _number(
    value: object,
    field_name: str,
) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
    ):
        raise PayloadError(
            f"{field_name} must be a number"
        )

    return float(value)


def _boolean(
    value: object,
    field_name: str,
) -> bool:
    if not isinstance(value, bool):
        raise PayloadError(
            f"{field_name} must be a boolean"
        )

    return value


def _token_bucket(
    data: object,
    field_name: str,
) -> TokenBucketSpec:
    item = _mapping(
        data,
        field_name,
    )

    return TokenBucketSpec(
        rate_bps=_number(
            _required(item, "rate_bps"),
            f"{field_name}.rate_bps",
        ),
        burst_bits=_number(
            _required(item, "burst_bits"),
            f"{field_name}.burst_bits",
        ),
    )


def envelope_from_dict(
    payload: Mapping[str, Any],
) -> ValidationEnvelope:
    api_version = _string(
        _required(
            payload,
            "api_version",
        ),
        "api_version",
    )

    if api_version != API_VERSION:
        raise PayloadError(
            "unsupported api_version "
            f"{api_version!r}; "
            f"expected {API_VERSION!r}"
        )

    semantic_profile = _string(
        _required(
            payload,
            "semantic_profile",
        ),
        "semantic_profile",
    )

    topology_data = _mapping(
        _required(
            payload,
            "topology",
        ),
        "topology",
    )

    links = tuple(
        _link_from_dict(
            item,
            f"topology.links[{index}]",
        )
        for index, item in enumerate(
            _sequence(
                _required(
                    topology_data,
                    "links",
                ),
                "topology.links",
            )
        )
    )

    request_data = _mapping(
        _required(
            payload,
            "request",
        ),
        "request",
    )

    state_data = _mapping(
        _required(
            request_data,
            "state",
        ),
        "request.state",
    )

    traffic = tuple(
        _traffic_from_dict(
            item,
            (
                "request.state."
                f"queue_traffic[{index}]"
            ),
        )
        for index, item in enumerate(
            _sequence(
                state_data.get(
                    "queue_traffic",
                    [],
                ),
                "request.state.queue_traffic",
            )
        )
    )

    flow_data = _mapping(
        _required(
            request_data,
            "flow",
        ),
        "request.flow",
    )

    path_data = _mapping(
        _required(
            request_data,
            "path",
        ),
        "request.path",
    )

    hops_data = _sequence(
        _required(
            path_data,
            "hops",
        ),
        "request.path.hops",
    )

    path_hops: list[QueueHopSpec] = []

    for index, raw_hop in enumerate(
        hops_data
    ):
        field_name = (
            f"request.path.hops[{index}]"
        )

        hop_data = _mapping(
            raw_hop,
            field_name,
        )

        path_hops.append(
            QueueHopSpec(
                link_id=_string(
                    _required(
                        hop_data,
                        "link_id",
                    ),
                    f"{field_name}.link_id",
                ),
                priority=_integer(
                    _required(
                        hop_data,
                        "priority",
                    ),
                    f"{field_name}.priority",
                ),
            )
        )

    request = ValidationRequest(
        request_id=_optional_string(
            request_data.get(
                "request_id"
            ),
            "request.request_id",
        ),
        state=NetworkStateSnapshot(
            queue_traffic=traffic
        ),
        flow=FlowSpec(
            flow_id=_string(
                _required(
                    flow_data,
                    "flow_id",
                ),
                "request.flow.flow_id",
            ),
            source=_string(
                _required(
                    flow_data,
                    "source",
                ),
                "request.flow.source",
            ),
            destination=_string(
                _required(
                    flow_data,
                    "destination",
                ),
                "request.flow.destination",
            ),
            arrival=_token_bucket(
                _required(
                    flow_data,
                    "arrival",
                ),
                "request.flow.arrival",
            ),
            deadline_s=_number(
                _required(
                    flow_data,
                    "deadline_s",
                ),
                "request.flow.deadline_s",
            ),
        ),
        path=QueuePathSpec(
            hops=tuple(path_hops)
        ),
    )

    return ValidationEnvelope(
        api_version=api_version,
        semantic_profile=semantic_profile,
        topology=TopologySpec(
            links=links
        ),
        request=request,
    )


def _link_from_dict(
    data: object,
    field_name: str,
) -> LinkSpec:
    item = _mapping(
        data,
        field_name,
    )

    queues = tuple(
        _queue_from_dict(
            queue,
            f"{field_name}.queues[{index}]",
        )
        for index, queue in enumerate(
            _sequence(
                _required(
                    item,
                    "queues",
                ),
                f"{field_name}.queues",
            )
        )
    )

    return LinkSpec(
        link_id=_string(
            _required(
                item,
                "link_id",
            ),
            f"{field_name}.link_id",
        ),
        source=_string(
            _required(
                item,
                "source",
            ),
            f"{field_name}.source",
        ),
        destination=_string(
            _required(
                item,
                "destination",
            ),
            f"{field_name}.destination",
        ),
        link_rate_bps=_number(
            _required(
                item,
                "link_rate_bps",
            ),
            f"{field_name}.link_rate_bps",
        ),
        processing_overhead_s=_number(
            item.get(
                "processing_overhead_s",
                0.0,
            ),
            f"{field_name}.processing_overhead_s",
        ),
        max_packet_bits=_number(
            _required(
                item,
                "max_packet_bits",
            ),
            f"{field_name}.max_packet_bits",
        ),
        queues=queues,
    )


def _queue_from_dict(
    data: object,
    field_name: str,
) -> QueueSpec:
    item = _mapping(
        data,
        field_name,
    )

    return QueueSpec(
        queue_id=_string(
            _required(
                item,
                "queue_id",
            ),
            f"{field_name}.queue_id",
        ),
        priority=_integer(
            _required(
                item,
                "priority",
            ),
            f"{field_name}.priority",
        ),
        delay_budget_s=_number(
            _required(
                item,
                "delay_budget_s",
            ),
            f"{field_name}.delay_budget_s",
        ),
        buffer_bits=_number(
            _required(
                item,
                "buffer_bits",
            ),
            f"{field_name}.buffer_bits",
        ),
    )


def _traffic_from_dict(
    data: object,
    field_name: str,
) -> QueueTrafficAggregate:
    item = _mapping(
        data,
        field_name,
    )

    return QueueTrafficAggregate(
        link_id=_string(
            _required(
                item,
                "link_id",
            ),
            f"{field_name}.link_id",
        ),
        priority=_integer(
            _required(
                item,
                "priority",
            ),
            f"{field_name}.priority",
        ),
        input_link_id=_string(
            _required(
                item,
                "input_link_id",
            ),
            f"{field_name}.input_link_id",
        ),
        input_link_rate_bps=_number(
            _required(
                item,
                "input_link_rate_bps",
            ),
            f"{field_name}.input_link_rate_bps",
        ),
        arrival=_token_bucket(
            _required(
                item,
                "arrival",
            ),
            f"{field_name}.arrival",
        ),
        is_local=_boolean(
            _required(
                item,
                "is_local",
            ),
            f"{field_name}.is_local",
        ),
    )


def response_to_dict(
    response: ValidationResponse,
) -> dict[str, Any]:
    """
    Convert a response into a JSON-safe dictionary.
    """

    return asdict(response)


def validate_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """
    Stateless JSON-compatible black-box entry point.
    """

    try:
        envelope = envelope_from_dict(
            payload
        )

        response = DNCValidatorService(
            envelope.topology,
            semantic_profile=(
                envelope.semantic_profile
            ),
        ).validate(
            envelope.request
        )

    except (
        PayloadError,
        TypeError,
        ValueError,
    ) as error:
        response = (
            DNCValidatorService._invalid_request(
                request_id=None,
                message=str(error),
            )
        )

    return response_to_dict(
        response
    )
