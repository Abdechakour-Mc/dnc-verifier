# DNC verifier

A standalone deterministic network calculus (DNC) verifier for traffic admission
control. It answers exactly one question:

> Can this flow be admitted along this queue-level path without breaking any
> guarantee already promised to the flows that are currently committed?

The verifier is a **pure I/O black box**. It has no database, no background
state, and no opinion about routing. You hand it a topology, a snapshot of
committed traffic, a flow contract, and a path; it returns a decision
certificate. If the decision is `accepted`, the certificate contains the exact
reservation delta *you* may then commit to *your* state.

It depends only on the Python standard library, so it installs into a Colab or
Jupyter kernel in seconds with nothing to compile.

## Install

Python 3.11 or newer.

### From GitHub (Colab, Jupyter, or any environment)

```python
%pip install "git+https://github.com/YOUR-USER/dnc-verifier.git"
```

Replace `YOUR-USER/dnc-verifier` with your repository path. Push this directory
to GitHub first; the install works because `pyproject.toml` declares a real
package. Pin a tag or commit for reproducible research runs:

```python
%pip install "git+https://github.com/YOUR-USER/dnc-verifier.git@v0.4.2"
```

Restart the kernel only if a previous version was already imported. Then:

```python
from verifier.api import DNCValidatorService
```

### From a local checkout

```bash
pip install "/path/to/dnc-verifier"          # regular install
pip install -e "/path/to/dnc-verifier[dev]"  # editable, with test tooling
```

### Without installing

Because there are no dependencies, adding `src/` to the path is enough:

```python
import sys
sys.path.insert(0, "/path/to/dnc-verifier/src")
```

## Quickstart

```python
from verifier.api import (
    DNCValidatorService, FlowSpec, LinkSpec, NetworkStateSnapshot,
    QueueHopSpec, QueuePathSpec, QueueSpec, TokenBucketSpec, TopologySpec,
    ValidationRequest,
)

link = LinkSpec(
    link_id="A-B",
    source="A",
    destination="B",
    link_rate_bps=1e9,
    processing_overhead_s=0.0,
    max_packet_bits=12_240.0,
    queues=(
        QueueSpec(queue_id="high", priority=0, delay_budget_s=5e-4, buffer_bits=776_000.0),
    ),
)

service = DNCValidatorService(TopologySpec(links=(link,)))

response = service.validate(
    ValidationRequest(
        state=NetworkStateSnapshot(),                      # empty network
        flow=FlowSpec(
            flow_id="flow-1",
            source="A",
            destination="B",
            arrival=TokenBucketSpec(rate_bps=1e8, burst_bits=24_000.0),
            deadline_s=1e-3,
        ),
        path=QueuePathSpec(hops=(QueueHopSpec(link_id="A-B", priority=0),)),
    )
)

print(response.status)              # 'accepted'
print(response.guaranteed_delay_s)  # proven worst-case end-to-end delay
print(response.state_delta)         # what to commit, if you accept the decision
```

A complete admission loop — including committing state and auditing it
afterwards — is in [`examples/verifier/admission_loop.py`](examples/verifier/admission_loop.py):

```bash
PYTHONPATH=src python3 examples/verifier/admission_loop.py
```

**Start with the [usage guide](docs/usage-guide.md).** It covers units,
topology construction, the admission loop, state ownership, path search,
the JSON boundary, and replay auditing.

## What you get back

| Field | Meaning |
|---|---|
| `status` | `accepted`, `rejected`, or `invalid_request` |
| `guaranteed_delay_s` | proven worst-case end-to-end delay for the new flow |
| `final_burst_bits` | burstiness of the flow as it leaves the last hop |
| `hop_reports` | per-hop and per-queue rate, delay, and backlog bounds |
| `failure` | why a rejection happened, localized to a hop, queue, and margin |
| `state_delta` | the reservations to commit, present only when `accepted` |
| `semantic_profile`, `engine_version`, `topology_sha256` | provenance that binds the decision to one model and one topology |

## Command line and JSON

For use from other languages, containers, or shell pipelines, one
self-contained JSON envelope carries topology, state, flow, and path:

```bash
dnc-validate examples/verifier/validate_request.json
cat request.json | dnc-validate - --output response.json
```

The same boundary is available in-process through
`verifier.api.validate_payload`, which takes and returns plain dictionaries.

## Semantic profiles

Two named, non-interchangeable DNC interpretations are supported:

- `theory_tight` (default) — the standalone conservative model;
- `chameleon_compat` — reproduces the released ECES-DNM/Chameleon Java choices,
  for baseline-replication studies only.

Every response records which profile produced it. Never compare numbers across
profiles as if they were the same experiment.

## What this proves, and what it does not

The verifier is a deterministic network calculus model under an explicit,
written contract — not a packet-level digital twin of a switch. Read
[`docs/model-contract.md`](docs/model-contract.md) before citing any bound, and
[`docs/validation-protocol.md`](docs/validation-protocol.md) for which trust
gates are met and which are still open.

In short: results are defensible as a standalone, controller-independent
software referee under the documented assumptions. They are not yet backed by a
structurally independent second implementation or by calibrated hardware
evidence.

## Repository map

```text
src/verifier/
  api.py               the stable public surface; import from here
  cli.py               console-script shim
  engine/              DNC mathematics (curves, strict priority, bounds)
  interface/           public models, JSON serialization, service, replay audit
tests/                 unit tests and the stdlib-only dependency guard
docs/                  usage guide, model contract, validation gates, audit
examples/verifier/     runnable admission loop and a JSON request
```

`engine/` is internal. Import from `verifier.api` so that internal
mathematical types never cross the black-box boundary.

## Develop and test

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
.venv/bin/python -m mypy
```

The test suite includes hand-derived closed-form vectors, ported Java reference
vectors, adversarial numerical cases, and a guard asserting the package imports
nothing outside the standard library.

## Documentation

- [Usage guide](docs/usage-guide.md) — how to integrate the verifier
- [Model contract](docs/model-contract.md) — what is assumed and proven
- [Validation protocol](docs/validation-protocol.md) — trust gates and status
- [DNC referee audit](docs/dnc-audit-report.md) — findings and fixes
- [References](docs/references.md) — mathematical and baseline sources
