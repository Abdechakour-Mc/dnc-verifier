# Usage guide

How to use the DNC verifier as a black box inside your own project, notebook, or
service.

- [1. The mental model](#1-the-mental-model)
- [2. Install](#2-install)
- [3. Units and conventions](#3-units-and-conventions)
- [4. Describe the topology](#4-describe-the-topology)
- [5. Describe the committed traffic](#5-describe-the-committed-traffic)
- [6. Describe the flow and the path](#6-describe-the-flow-and-the-path)
- [7. Traffic admission verification](#7-traffic-admission-verification)
- [8. Reading a rejection](#8-reading-a-rejection)
- [9. Queue headroom](#9-queue-headroom)
- [10. Path search with prefix sessions](#10-path-search-with-prefix-sessions)
- [11. The JSON boundary](#11-the-json-boundary)
- [12. Auditing your own state](#12-auditing-your-own-state)
- [13. Semantic profiles](#13-semantic-profiles)
- [14. Provenance and reproducibility](#14-provenance-and-reproducibility)
- [15. Integrating without coupling](#15-integrating-without-coupling)
- [16. Troubleshooting](#16-troubleshooting)

## 1. The mental model

The verifier is a **stateless referee**. It owns no data and mutates nothing.
One decision needs four inputs:

| Input | Meaning | Lifetime |
|---|---|---|
| topology | links, capacities, queues, delay budgets, buffers | fixed per service instance |
| state | traffic already committed, as per-queue aggregates | supplied per request, owned by you |
| flow | the token-bucket contract and deadline of the candidate | one request |
| path | the queue-level hops the candidate would traverse | one request |

It returns a decision certificate. On `accepted` the certificate includes a
`state_delta`: the reservations you must record if — and only if — you decide to
commit. **You** own the committed state; the verifier just re-reads it next time.

This split is deliberate. A referee that stored its own state could be nudged
into agreeing with a controller. Because the verifier recomputes every bound
from the snapshot you pass in, it cannot be talked into a decision, and any
drift in your bookkeeping shows up as a rejection or an `invalid_request`.

The delay model matters for understanding the answers. Each queue has a
configured delay budget `D_q`. An admitted flow is *promised* the sum of the
budgets along its path, and feasibility requires each queue's computed DNC delay
bound to stay within its own budget:

```text
guaranteed_delay_s = Σ D_q  over the hops
feasible           ⟺ every queue's DNC delay bound ≤ its D_q
                     and every queue is rate-stable and within its buffer
```

So `guaranteed_delay_s` does not shrink when the network is quiet, and it does
not grow when new flows arrive later. That is the point: admitting flow 100
cannot silently degrade the promise made to flow 1. Per-queue delay budgets are
therefore your main tuning knob, not a mere assertion threshold.

## 2. Install

Python 3.11+. No third-party dependencies.

In Colab or Jupyter:

```python
%pip install "git+https://github.com/YOUR-USER/dnc-verifier.git"
```

Pin a tag or commit whenever results will be reported:

```python
%pip install "git+https://github.com/YOUR-USER/dnc-verifier.git@v0.4.2"
```

If a private repository is involved, use a token-bearing URL or install from a
local clone instead:

```python
%pip install "git+https://TOKEN@github.com/YOUR-ORG/dnc-verifier.git"
```

Import from `verifier.api`, which is the stable surface:

```python
from verifier.api import DNCValidatorService, FlowSpec  # ... and so on
```

`verifier.engine` is internal. Its types are mathematical, not contractual, and
may change without notice.

## 3. Units and conventions

Everything is SI, with no hidden scaling.

| Quantity | Unit | Example field |
|---|---|---|
| rate | bits per second | `rate_bps`, `link_rate_bps` |
| data volume | bits | `burst_bits`, `buffer_bits`, `max_packet_bits` |
| time | seconds | `deadline_s`, `delay_budget_s`, `processing_overhead_s` |

Optional helpers exist if you prefer readable literals:

```python
from verifier import bytes_to_bits, kilobytes, mbps, milliseconds

mbps(100)          # 100_000_000.0  bits per second
milliseconds(1.5)  # 0.0015         seconds
kilobytes(97)      # 776_000.0      bits (decimal KB)
bytes_to_bits(1530)  # 12_240.0     bits
```

Two conventions to keep in mind:

- **Priority 0 is the highest** strict-priority class.
- Priorities on one link must be contiguous starting at 0: a link with three
  queues must use exactly `0, 1, 2`.

All input models are frozen dataclasses that validate in `__post_init__`, so a
malformed spec raises `ValueError` at construction — near your bug, not deep
inside the engine.

## 4. Describe the topology

Links are **directed**. A bidirectional cable is two `LinkSpec` entries. Build
the topology once and reuse the service; construction hashes the topology and
compiles per-link validators.

```python
from verifier.api import LinkSpec, QueueSpec, TopologySpec

def queues() -> tuple[QueueSpec, ...]:
    return (
        QueueSpec(queue_id="high",   priority=0, delay_budget_s=0.000_5, buffer_bits=776_000.0),
        QueueSpec(queue_id="medium", priority=1, delay_budget_s=0.001,   buffer_bits=776_000.0),
        QueueSpec(queue_id="low",    priority=2, delay_budget_s=0.002,   buffer_bits=776_000.0),
    )

def link(link_id: str, source: str, destination: str) -> LinkSpec:
    return LinkSpec(
        link_id=link_id,
        source=source,
        destination=destination,
        link_rate_bps=1e9,
        processing_overhead_s=0.0,   # fixed per-hop processing/propagation
        max_packet_bits=12_240.0,    # 1530-byte MTU
        queues=queues(),
    )

topology = TopologySpec(
    links=(
        link("A-B", "A", "B"),
        link("B-C", "B", "C"),
        link("B-A", "B", "A"),
        link("C-B", "C", "B"),
    )
)
```

`max_packet_bits` is used twice: as the non-preemptive blocking term at this
output port, and as the shaping MTU for traffic *arriving from* this link at the
next hop. Setting it too small is unsafe, not merely optimistic.

Create the service once:

```python
from verifier.api import DNCValidatorService

service = DNCValidatorService(topology)
```

## 5. Describe the committed traffic

`NetworkStateSnapshot` is a flat tuple of `QueueTrafficAggregate` rows. Each row
says: *this much traffic is reserved in this output queue, arriving through this
input link.*

```python
from verifier.api import NetworkStateSnapshot

state = NetworkStateSnapshot()  # empty network
```

The ingress split is not bookkeeping noise. Transit traffic is shaped by the
physical link it arrived on, which yields materially tighter bounds than
treating it as unshaped. Three redundant fields let the verifier check your
claim against the topology rather than trust it:

| Field | Rule |
|---|---|
| `input_link_id` | equals `link_id` for locally generated traffic; otherwise a link whose destination is the output link's source node |
| `input_link_rate_bps` | must equal that input link's capacity in the topology |
| `is_local` | must equal `input_link_id == link_id` |

Any mismatch returns `invalid_request` with a message naming the field. The
verifier derives the ingress MTU from the topology and never trusts a
caller-supplied shaping value.

**You normally never write these rows by hand.** They come out of accepted
decisions, as shown next.

Rows sharing the same `(link_id, priority, input_link_id, is_local)` key
accumulate, so committing is an append — you do not have to merge them yourself.

## 6. Describe the flow and the path

```python
from verifier.api import (
    FlowSpec, QueueHopSpec, QueuePathSpec, TokenBucketSpec,
)

flow = FlowSpec(
    flow_id="video-42",
    source="A",
    destination="C",
    arrival=TokenBucketSpec(rate_bps=1e8, burst_bits=24_000.0),
    deadline_s=0.003,
)

path = QueuePathSpec(
    hops=(
        QueueHopSpec(link_id="A-B", priority=1),
        QueueHopSpec(link_id="B-C", priority=1),
    )
)
```

A hop chooses both a link and a queue on that link, because in strict-priority
hardware those are one decision. The path must start at the flow's source, end
at its destination, be connected, and be loop-free; otherwise the response is a
`rejected`/`invalid_request` with an `invalid_path` failure.

The verifier does not find paths. Routing is your algorithm's job; the verifier
only rules on the path you propose. Section 10 covers making that search cheap.

## 7. Traffic admission verification

This is the core loop. For each request: verify, then commit only if accepted.

```python
from verifier.api import (
    NetworkStateSnapshot, QueueTrafficAggregate, StateDelta, ValidationRequest,
)

def apply_delta(
    state: NetworkStateSnapshot,
    delta: StateDelta,
) -> NetworkStateSnapshot:
    """Copy an accepted delta into your own snapshot, verbatim."""

    added = tuple(
        QueueTrafficAggregate(
            link_id=operation.link_id,
            priority=operation.priority,
            input_link_id=operation.input_link_id,
            input_link_rate_bps=operation.input_link_rate_bps,
            arrival=operation.arrival,
            is_local=operation.is_local,
        )
        for operation in delta.operations
        if operation.operation == "add"
    )

    return NetworkStateSnapshot(
        queue_traffic=state.queue_traffic + added
    )


state = NetworkStateSnapshot()
admitted = []

for flow, path in offered_requests:
    response = service.validate(
        ValidationRequest(
            state=state,
            flow=flow,
            path=path,
            request_id=flow.flow_id,
        )
    )

    if response.status == "accepted":
        state = apply_delta(state, response.state_delta)
        admitted.append((flow, path))
    else:
        handle_rejection(flow, response.failure)
```

Copy the delta fields verbatim. The verifier re-derives ingress identity and
capacity from the topology on the next request, so "improving" these values only
produces an `invalid_request` later.

Three properties of this loop are worth stating explicitly:

- **Verification is side-effect free.** Calling `validate` never changes
  anything. Rejecting a flow costs you nothing, and you can probe as many
  candidate paths as you like before choosing.
- **Committing is your decision.** An `accepted` status means "this would be
  safe", not "this has been reserved".
- **Order matters, and that is real.** Admission control is inherently online;
  a different arrival order can admit a different set of flows.

Note that `arrival.burst_bits` in a delta operation is the burst *at that hop*
(`hop.incoming_burst_bits`), not the source burst. Burstiness grows along the
path as `b_next = b_current + r_f · D_q`. The source burst is paid once and
carried forward, never re-added.

For independent requests against the same topology, `validate_many` is a
convenience wrapper. It does **not** chain state between requests — each is
judged against the snapshot it carries:

```python
responses = service.validate_many([request_one, request_two])
```

A complete runnable version of this section, including committing, headroom
reporting, and auditing, is
[`examples/verifier/admission_loop.py`](../examples/verifier/admission_loop.py).

## 8. Reading a rejection

There are three statuses:

| Status | Meaning |
|---|---|
| `accepted` | feasible under the model; `state_delta` is populated |
| `rejected` | the request was well-formed but not feasible |
| `invalid_request` | the request contradicts the topology or the API contract |

Distinguish them. A `rejected` flow is a capacity result; an
`invalid_request` is a bug in your integration.

`response.failure` localizes the cause:

```python
failure = response.failure

failure.kind          # invalid_request | invalid_path | queue_violation | deadline_violation
failure.message       # human-readable summary
failure.hop_index     # which hop failed
failure.link_id       # which link
failure.priority      # which queue
failure.queue_id
failure.failure_types # rate_instability | delay_violation | buffer_violation
```

The margins tell you *how far* off it was, which is what a repair heuristic
actually needs:

```python
failure.rate_excess_bps      # bits/s of arrival rate over available service
failure.delay_excess_s       # seconds the DNC delay bound exceeded the budget
failure.buffer_excess_bits   # bits the backlog bound exceeded the buffer
```

Read them as: rate instability means the queue is oversubscribed, so no delay
bound exists at all; a delay violation means the queue is stable but too slow
for its own budget; a buffer violation means the backlog bound would overflow.

`hop_reports` is populated on rejections too, so you can inspect every queue the
path touched rather than only the first failure.

## 9. Queue headroom

`inspect_state` computes per-queue bounds for a snapshot without proposing a
flow. Use it for routing objectives, dashboards, or capacity reports:

```python
for report in service.inspect_state(state=state):
    print(
        report.link_id,
        report.priority,
        report.arrival_rate_bps,
        report.service_rate_bps,
        report.delay_bound_s,     # None when unbounded
        report.delay_budget_s,
        report.backlog_bound_bits,
        report.stable,
    )
```

Every queue in the topology gets exactly one report, including empty ones. An
empty queue reports its real residual service rate with a zero delay and backlog
bound, so idle capacity does not look like starvation.

`delay_bound_s` and `backlog_bound_bits` are `None` rather than infinity when a
bound does not exist, which keeps responses JSON-safe with `allow_nan=False`.

## 10. Path search with prefix sessions

Validating every candidate path from scratch re-does the shared prefix work. A
prefix session prepares the snapshot and flow once, then extends hop by hop:

```python
session = service.prepare_prefix_session(
    state=state,
    flow=flow,
    enforce_end_to_end_deadline=True,
)

first_hop, response = session.extend(
    continuation=None,                                   # None starts at the source
    hop=QueueHopSpec(link_id="A-B", priority=1),
    request_id="search-1",
)

if first_hop is not None:                                # feasible so far
    for priority in (0, 1, 2):
        _, branch = session.extend(
            continuation=first_hop,                      # reuse the same parent
            hop=QueueHopSpec(link_id="B-C", priority=priority),
            request_id=f"search-1-p{priority}",
        )
```

`extend` returns `(continuation, response)`. The continuation is `None` when the
prefix became infeasible, which prunes that branch. A continuation is opaque,
immutable, and reusable as the parent of several extensions, so you can explore
a tree without copying state yourself.

Continuations are bound to the session that created them; passing one to a
different session raises `TypeError`. That prevents the subtle bug of mixing
work from two different flows or snapshots.

Set `enforce_end_to_end_deadline=False` while exploring incomplete prefixes so
that a partial path is not rejected merely for not having arrived yet. **Always
re-validate the final chosen path with `service.validate`** before committing:
a full-path decision is the certificate you keep.

## 11. The JSON boundary

For other languages, containers, or reproducible request logs, one envelope
carries the topology, state, flow, and path together.

In-process, with plain dictionaries:

```python
from verifier.api import validate_payload

response = validate_payload({
    "api_version": "1.2",
    "semantic_profile": "theory_tight",
    "topology": {"links": [...]},
    "request": {
        "request_id": "json-1",
        "state": {"queue_traffic": []},
        "flow": {
            "flow_id": "flow-1",
            "source": "A",
            "destination": "C",
            "arrival": {"rate_bps": 1e8, "burst_bits": 24000},
            "deadline_s": 0.003,
        },
        "path": {"hops": [
            {"link_id": "A-B", "priority": 1},
            {"link_id": "B-C", "priority": 1},
        ]},
    },
})

response["status"]  # 'accepted'
```

`validate_payload` never raises on bad input: malformed payloads come back as an
`invalid_request` response, which makes it safe to expose directly as an HTTP
handler. `api_version` is checked strictly, so a stale client fails loudly
rather than being silently misinterpreted.

A working payload is in
[`examples/verifier/validate_request.json`](../examples/verifier/validate_request.json).

From the shell:

```bash
dnc-validate request.json                  # stdout
dnc-validate - --output response.json      # stdin
```

Exit code `0` means a decision was reached (accepted *or* rejected); `2` means
the request was invalid. Check `status` for the decision itself.

To convert a typed response instead of building payloads by hand:

```python
from verifier.api import response_to_dict

payload = response_to_dict(response)   # JSON-safe dict
```

## 12. Auditing your own state

The replay auditor is an independent check on your **state manager**, not on the
verifier. Give it only decision-independent facts — the flow contracts and their
paths — and it rebuilds the reservations from scratch:

```python
from verifier.api import (
    CommittedFlowSpec, DNCStateReplayAuditor, StateReplayAuditRequest,
)

auditor = DNCStateReplayAuditor(topology)

result = auditor.audit(
    StateReplayAuditRequest(
        committed_flows=tuple(
            CommittedFlowSpec(flow=flow, path=path)
            for flow, path in admitted
        ),
        claimed_state=state,          # optional; compared when supplied
        request_id="final-ledger",
    )
)

result.status      # 'passed' | 'failed'
result.failures    # duplicate_flow_id, invalid_path, state_mismatch, ...
```

Equality is exact binary64 on canonicalized aggregates, so a dropped, doubled,
extra, or slightly-shrunk reservation fails. This catches the class of bug where
a controller's bookkeeping quietly diverges from the guarantees it claims to
hold. Run it at the end of every experiment run before publishing any number
from it.

Two caveats. `result.reconstructed_state` keeps deadline-violating flows,
because they still consume the resources you claim to have reserved; it drops
duplicate identities and structurally invalid paths, whose meaning is ambiguous.
And the auditor deliberately reuses the same curve engine, so it proves your
*state* is consistent with your *decisions* — it is not a structurally
independent mathematical oracle.

## 13. Semantic profiles

```python
from verifier.api import DNCValidatorService, ValidatorSemanticProfile

standalone = DNCValidatorService(topology)  # theory_tight, the default
baseline = DNCValidatorService(
    topology,
    semantic_profile=ValidatorSemanticProfile.CHAMELEON_COMPAT,
)
```

`theory_tight` keeps the full piecewise leftover-service curve, models a
lower-priority non-preemptive blocker only where such a queue exists, and
permits safe mathematical equality. `chameleon_compat` reproduces the released
ECES-DNM Java choices, including its collapsed least-latency residual curves and
strict boundary rejections.

These are compatibility contracts, not accuracy rankings. Every response carries
its `semantic_profile`; use it to keep result sets apart. Mixing profiles inside
one experiment silently compares two different models.

## 14. Provenance and reproducibility

Every response is bound to the exact model and topology that produced it:

```python
response.api_version       # '1.2'   request/response schema
response.engine_version    # '0.4.2' mathematical engine
response.semantic_profile  # which DNC interpretation
response.topology_sha256   # canonical digest of the governing topology
service.topology_sha256    # the same digest, before any request
```

The topology digest is computed from canonically sorted links and queues with
floats in exact hexadecimal form, so it is stable across runs and platforms and
changes if any capacity, budget, or buffer changes. Store it with your results:
it is what lets you prove later that two runs were judged under identical
conditions.

Decisions are deterministic. The same inputs and the same versions give
bit-identical outputs, with no randomness or iteration-order dependence.

## 15. Integrating without coupling

Depend on the protocols in `verifier.api`, not on the concrete service class.
They are `runtime_checkable`, so your controller stays testable with a stub
validator:

```python
from verifier.api import AdmissionValidator

def admit(validator: AdmissionValidator, request):
    return validator.validate(request)
```

| Protocol | Capability |
|---|---|
| `AdmissionValidator` | `validate`, `validate_many` |
| `IncrementalAdmissionValidator` | `prepare_prefix_session` |
| `PrefixValidationSession` | `extend` |
| `QueueStateInspector` | `inspect_state` |

Practical guidance for a larger project:

- Keep one `DNCValidatorService` per topology and reuse it; construction does
  the hashing and per-link setup.
- The service is stateless and safe to share across threads for reads. Your
  snapshot is the thing needing concurrency control, and the natural design is a
  single owner that serializes commits.
- Never let anything but the verifier decide feasibility. If a controller can
  override a rejection, the guarantee is gone.

## 16. Troubleshooting

| Symptom | Cause |
|---|---|
| `ValueError` when constructing a spec | a field failed validation at construction; the message names it |
| `invalid_request`: `unknown state link` | an aggregate references a `link_id` absent from the topology |
| `invalid_request`: `does not enter the source of output link` | transit `input_link_id` is not adjacent to the output link's source |
| `invalid_request`: declares `is_local=...` but topology-derived is ... | `is_local` disagrees with `input_link_id == link_id` |
| `invalid_request`: declares capacity ..., topology defines ... | `input_link_rate_bps` does not match the topology |
| `invalid_request`: `queue priorities must be contiguous` | a link's priorities are not exactly `0..n-1` |
| `invalid_path` failure | the path is disconnected, reversed, looping, or misses the endpoints |
| `TypeError`: continuation from another session | a prefix continuation crossed sessions |
| `unsupported api_version` | the JSON payload targets a different schema version |
| everything rejected with `rate_instability` | the queue is oversubscribed; check `rate_excess_bps` |
| all delays equal regardless of load | expected: the promise is the sum of configured `delay_budget_s` (section 1) |

Before trusting a bound in a paper or a product, read
[`model-contract.md`](model-contract.md) for the assumptions and
[`validation-protocol.md`](validation-protocol.md) for which trust gates are
currently met.
