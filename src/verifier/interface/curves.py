from __future__ import annotations

from dataclasses import dataclass
from math import inf


EPSILON = 1e-12


@dataclass(frozen=True, slots=True)
class LinearSegment:
    """
    One linear part of a piecewise-linear curve:

        value(t) = slope_bps * t + intercept_bits
    """

    start_s: float
    end_s: float | None

    slope_bps: float
    intercept_bits: float

    def value_at(self, time_s: float) -> float:
        return (
            self.slope_bps * time_s
            + self.intercept_bits
        )


@dataclass(frozen=True, slots=True)
class PiecewiseLinearCurve:
    segments: tuple[LinearSegment, ...]

    def __post_init__(self) -> None:
        if not self.segments:
            raise ValueError(
                "a curve needs at least one segment"
            )

        if self.segments[0].start_s != 0.0:
            raise ValueError(
                "the first segment must start at t=0"
            )

        if self.segments[-1].end_s is not None:
            raise ValueError(
                "the final segment must extend to infinity"
            )

    def value_at(self, time_s: float) -> float:
        if time_s < 0:
            raise ValueError(
                "time_s must be non-negative"
            )

        for segment in self.segments:
            if (
                segment.end_s is None
                or time_s <= segment.end_s
            ):
                return segment.value_at(time_s)

        raise RuntimeError(
            "curve has no segment for the requested time"
        )

    def slope_at(self, time_s: float) -> float:
        if time_s < 0:
            raise ValueError(
                "time_s must be non-negative"
            )

        for segment in self.segments:
            if (
                segment.end_s is None
                or time_s < segment.end_s
            ):
                return segment.slope_bps

        return self.segments[-1].slope_bps

    @property
    def breakpoints_s(self) -> tuple[float, ...]:
        return tuple(
            segment.start_s
            for segment in self.segments[1:]
        )

    @property
    def long_term_slope_bps(self) -> float:
        return self.segments[-1].slope_bps

    def is_zero(self) -> bool:
        return all(
            segment.slope_bps == 0.0
            and segment.intercept_bits == 0.0
            for segment in self.segments
        )

    def inverse_at_least(self, bits: float) -> float:
        """
        Return the earliest time t where:

            curve(t) >= bits

        The curve must be nondecreasing.
        """

        # This inverse feeds admission bounds. A positive tolerance here
        # could map a value just above the curve to an earlier time and
        # therefore understate delay. Exact comparisons make ambiguity
        # conservative instead of acceptance-biased.
        if bits <= self.value_at(0.0):
            return 0.0

        for segment in self.segments:
            if segment.slope_bps < 0.0:
                raise ValueError(
                    "inverse_at_least requires "
                    "a nondecreasing curve"
                )

            if segment.end_s is None:
                if segment.slope_bps <= 0.0:
                    return inf

                time_s = (
                    bits - segment.intercept_bits
                ) / segment.slope_bps

                return max(
                    segment.start_s,
                    time_s,
                )

            end_value = segment.value_at(
                segment.end_s
            )

            if bits <= end_value:
                if segment.slope_bps <= 0.0:
                    return segment.start_s

                time_s = (
                    bits - segment.intercept_bits
                ) / segment.slope_bps

                return min(
                    max(segment.start_s, time_s),
                    segment.end_s,
                )

        return inf

    def inverse_strictly_above(
        self,
        bits: float,
    ) -> float:
        """
        Return the infimum time t where:

            curve(t) > bits

        This is the right-hand limit of ``inverse_at_least`` at
        ``bits``. It differs from ``inverse_at_least`` when the
        curve stays flat at exactly ``bits``. In particular, for
        a rate-latency service curve it returns the end of the
        zero-service latency when ``bits == 0``.

        The curve must be nondecreasing.
        """

        if self.value_at(0.0) > bits:
            return 0.0

        for segment in self.segments:
            if segment.slope_bps < 0.0:
                raise ValueError(
                    "inverse_strictly_above requires "
                    "a nondecreasing curve"
                )

            start_value = segment.value_at(
                segment.start_s
            )

            if start_value > bits:
                return segment.start_s

            if segment.slope_bps <= 0.0:
                continue

            if segment.end_s is not None:
                end_value = segment.value_at(
                    segment.end_s
                )

                if end_value <= bits:
                    continue

            crossing_s = (
                bits - segment.intercept_bits
            ) / segment.slope_bps

            return max(
                segment.start_s,
                crossing_s,
            )

        return inf


def merge_adjacent_segments(
    segments: list[LinearSegment],
) -> tuple[LinearSegment, ...]:
    """
    Merge neighboring segments that represent the same line.
    """

    if not segments:
        raise ValueError(
            "segments cannot be empty"
        )

    merged: list[LinearSegment] = [
        segments[0]
    ]

    for segment in segments[1:]:
        previous = merged[-1]

        same_line = (
            previous.slope_bps
            == segment.slope_bps
            and previous.intercept_bits
            == segment.intercept_bits
        )

        touching = (
            previous.end_s is not None
            and previous.end_s
            == segment.start_s
        )

        if same_line and touching:
            merged[-1] = LinearSegment(
                start_s=previous.start_s,
                end_s=segment.end_s,
                slope_bps=previous.slope_bps,
                intercept_bits=previous.intercept_bits,
            )
        else:
            merged.append(segment)

    return tuple(merged)


def positive_part(
    curve: PiecewiseLinearCurve,
) -> PiecewiseLinearCurve:
    """
    Return:

        max(0, curve(t))
    """

    output: list[LinearSegment] = []

    for segment in curve.segments:
        start = segment.start_s
        end = segment.end_s

        start_value = segment.value_at(start)

        # Final infinite segment.
        if end is None:
            if (
                start_value >= 0.0
                and segment.slope_bps >= 0.0
            ):
                output.append(segment)

            elif (
                start_value < 0.0
                and segment.slope_bps > 0.0
            ):
                root = (
                    -segment.intercept_bits
                    / segment.slope_bps
                )

                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=root,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )

                output.append(
                    LinearSegment(
                        start_s=root,
                        end_s=None,
                        slope_bps=segment.slope_bps,
                        intercept_bits=segment.intercept_bits,
                    )
                )

            elif (
                start_value > 0.0
                and segment.slope_bps < 0.0
            ):
                root = (
                    -segment.intercept_bits
                    / segment.slope_bps
                )

                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=root,
                        slope_bps=segment.slope_bps,
                        intercept_bits=segment.intercept_bits,
                    )
                )

                output.append(
                    LinearSegment(
                        start_s=root,
                        end_s=None,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )

            else:
                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=None,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )

            continue

        end_value = segment.value_at(end)

        if (
            start_value >= 0.0
            and end_value >= 0.0
        ):
            output.append(segment)

        elif (
            start_value <= 0.0
            and end_value <= 0.0
        ):
            output.append(
                LinearSegment(
                    start_s=start,
                    end_s=end,
                    slope_bps=0.0,
                    intercept_bits=0.0,
                )
            )

        else:
            if segment.slope_bps == 0.0:
                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=end,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )
                continue

            root = (
                -segment.intercept_bits
                / segment.slope_bps
            )

            root = min(
                max(root, start),
                end,
            )

            if start_value < 0 < end_value:
                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=root,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )

                output.append(
                    LinearSegment(
                        start_s=root,
                        end_s=end,
                        slope_bps=segment.slope_bps,
                        intercept_bits=segment.intercept_bits,
                    )
                )

            else:
                output.append(
                    LinearSegment(
                        start_s=start,
                        end_s=root,
                        slope_bps=segment.slope_bps,
                        intercept_bits=segment.intercept_bits,
                    )
                )

                output.append(
                    LinearSegment(
                        start_s=root,
                        end_s=end,
                        slope_bps=0.0,
                        intercept_bits=0.0,
                    )
                )

    return PiecewiseLinearCurve(
        merge_adjacent_segments(output)
    )
    
def vertical_shift_down(
    curve: PiecewiseLinearCurve,
    shift_bits: float,
) -> PiecewiseLinearCurve:
    """
    Shift a service curve downward:

        shifted(t) = max(0, curve(t) - shift_bits)

    Chameleon uses this packetization correction when calculating
    per-packet delay bounds.
    """

    if shift_bits < 0:
        raise ValueError(
            "shift_bits must be non-negative"
        )

    shifted_segments = [
        LinearSegment(
            start_s=segment.start_s,
            end_s=segment.end_s,
            slope_bps=segment.slope_bps,
            intercept_bits=(
                segment.intercept_bits
                - shift_bits
            ),
        )
        for segment in curve.segments
    ]

    shifted_curve = PiecewiseLinearCurve(
        segments=tuple(shifted_segments)
    )

    return positive_part(shifted_curve)
