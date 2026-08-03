from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .serialization import (
    validate_payload,
)


def _read_payload(
    path: str,
) -> dict[str, Any]:
    if path == "-":
        data = json.load(
            sys.stdin
        )
    else:
        with Path(path).open(
            "r",
            encoding="utf-8",
        ) as file:
            data = json.load(
                file
            )

    if not isinstance(data, dict):
        raise ValueError(
            "top-level JSON value must be an object"
        )

    return data


def _write_response(
    path: str,
    response: dict[str, Any],
) -> None:
    text = json.dumps(
        response,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )

    if path == "-":
        sys.stdout.write(
            text + "\n"
        )
    else:
        Path(path).write_text(
            text + "\n",
            encoding="utf-8",
        )


def main(
    argv: Sequence[str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="dnc-validate",
        description=(
            "Validate one queue-level path using "
            "deterministic network calculus."
        ),
    )

    parser.add_argument(
        "input",
        nargs="?",
        default="-",
        help=(
            "request JSON file, or '-' for stdin"
        ),
    )

    parser.add_argument(
        "--output",
        default="-",
        help=(
            "response JSON file, or '-' for stdout"
        ),
    )

    args = parser.parse_args(
        argv
    )

    try:
        payload = _read_payload(
            args.input
        )

        response = validate_payload(
            payload
        )

        _write_response(
            args.output,
            response,
        )

    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
    ) as error:
        parser.error(
            str(error)
        )

    if response["status"] == "invalid_request":
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(
        main()
    )