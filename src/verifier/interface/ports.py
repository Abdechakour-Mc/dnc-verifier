from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from .api_models import (
    FlowSpec,
    NetworkStateSnapshot,
    QueueHopSpec,
    QueueReport,
    ValidationRequest,
    ValidationResponse,
)


@runtime_checkable
class AdmissionValidator(Protocol):
    """
    Interface used by the future state manager and teacher.

    Those components should depend on this protocol instead of
    depending directly on DNCValidatorService.
    """

    def validate(
        self,
        request: ValidationRequest,
    ) -> ValidationResponse:
        ...

    def validate_many(
        self,
        requests: Iterable[ValidationRequest],
    ) -> tuple[ValidationResponse, ...]:
        ...


@runtime_checkable
class PrefixValidationSession(Protocol):
    """
    Prepared, branch-safe validator for an append-only path search.

    ``continuation`` is deliberately opaque to callers.  A continuation
    may be reused as the parent of several extensions; implementations
    must not mutate it.
    """

    def extend(
        self,
        *,
        continuation: object | None,
        hop: QueueHopSpec,
        request_id: str,
    ) -> tuple[object | None, ValidationResponse]:
        ...


@runtime_checkable
class IncrementalAdmissionValidator(Protocol):
    """
    Optional acceleration supported by validators that can reuse DNC
    work between path prefixes.
    """

    def prepare_prefix_session(
        self,
        *,
        state: NetworkStateSnapshot,
        flow: FlowSpec,
        enforce_end_to_end_deadline: bool,
    ) -> PrefixValidationSession:
        ...


@runtime_checkable
class QueueStateInspector(Protocol):
    """Optional read-only queue-bound inspection for routing objectives."""

    def inspect_state(
        self,
        *,
        state: NetworkStateSnapshot,
    ) -> tuple[QueueReport, ...]:
        ...
