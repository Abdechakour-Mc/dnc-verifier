from __future__ import annotations

from enum import Enum


class ValidatorSemanticProfile(str, Enum):
    """
    Named, non-interchangeable DNC interpretations.

    ``THEORY_TIGHT`` is the standalone validator's default.  It keeps
    the full piecewise leftover-service curve, models one
    lower-priority non-preemptive blocker only where such a queue
    exists, and applies a separate packet-service correction to delay
    and backlog.
    Equal long-term rates are permitted when the resulting horizontal
    and vertical deviations are finite.

    ``CHAMELEON_COMPAT`` reproduces the released ECES-DNM TBM choices:
    every priority starts with the same two-packet rate-latency service
    curve, each higher-priority arrival is removed recursively, and
    every leftover is collapsed to the first-positive-slope
    (``LEAST_LATENCY``) rate-latency curve.  It retains the legacy
    strict rate and resource-boundary decisions.

    These profiles are compatibility contracts, not claims that either
    model captures every physical-network effect.
    """

    THEORY_TIGHT = "theory_tight"
    CHAMELEON_COMPAT = "chameleon_compat"

    @property
    def uses_recursive_least_latency(self) -> bool:
        return self is self.CHAMELEON_COMPAT

    @property
    def service_includes_packetization(self) -> bool:
        return self is self.CHAMELEON_COMPAT

    @property
    def allows_finite_equal_rate_bounds(self) -> bool:
        return self is self.THEORY_TIGHT

    @property
    def allows_resource_bound_equality(self) -> bool:
        return self is self.THEORY_TIGHT


DEFAULT_SEMANTIC_PROFILE = (
    ValidatorSemanticProfile.THEORY_TIGHT
)


def resolve_semantic_profile(
    profile: ValidatorSemanticProfile | str,
) -> ValidatorSemanticProfile:
    """Return a validated semantic profile from an enum or wire name."""

    if isinstance(
        profile,
        ValidatorSemanticProfile,
    ):
        return profile

    try:
        return ValidatorSemanticProfile(profile)
    except ValueError as error:
        supported = ", ".join(
            item.value
            for item in ValidatorSemanticProfile
        )
        raise ValueError(
            "unknown DNC semantic profile "
            f"{profile!r}; expected one of: {supported}"
        ) from error
