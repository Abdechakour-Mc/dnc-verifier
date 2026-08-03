# DNC referee audit

## Bottom line

The inherited verifier was not suitable as an unquestioned referee. It mixed
Chameleon-specific conventions with general DNC, trusted aggregate metadata,
and contained three unsafe underestimation cases. The unsafe cases are fixed and
the Chameleon choices are isolated behind an explicit compatibility profile.

The corrected default is a defensible conservative, standalone and
controller-independent DNC referee under the model contract. It is still not a
packet-level model or a structurally independent second implementation.

This report covers the verifier only. The audit originally also examined the
surrounding controller, state manager, and experiment harness; those components
are not part of this package, and their findings are omitted here.

## Findings

| Severity | Finding | Resolution |
|---|---|---|
| unsafe | Positive-rate, zero-burst traffic could receive zero delay at a flat service origin | Horizontal deviation now evaluates the right-hand service inverse |
| unsafe | Delay used packetized service while backlog used unpacketized service | Both delay and backlog use packetized service |
| unsafe | Transit shaping used output MTU instead of ingress MTU | Ingress MTU is topology-derived and carried per aggregate |
| integrity | Aggregate ingress identity/rate/local flag were caller-trusted | Unknown, non-adjacent, contradictory, and capacity-mismatched groups are rejected |
| coupling | Released Chameleon residual/packet/rate rules were implicit | `theory_tight` and `chameleon_compat` are separate explicit contracts |
| boundary | Mathematical equality inherited strict legacy rejection | Standalone theory accepts safe equality; compatibility mode stays strict |
| unsafe | Absolute epsilons could round tiny positive traffic/service requirements to zero | Acceptance-side curve inverses, zero tests, and topology identities now use exact fail-closed comparisons |
| integrity | Replay tolerated a slightly smaller claimed reservation | Deterministically reconstructed rates and bursts now require exact binary64 equality |
| integrity | A prefix continuation from one flow/state session could be supplied to another | Continuations are opaque handles bound to their originating session |
| provenance | Aggregate state could not prove which admitted path produced it | Flow-level replay reconstructs ingress identities and bursts |
| integrity | Replay could pass a claimed aggregate with omitted or extra rows | Replay now requires exact aggregate equality |
| integrity | Incremental prefix handles were not bound to one validator session | Continuations now reject foreign-session handles |
| metric | Empty queues reported zero service, making headroom look like starvation | Empty queues now report their actual residual service rate while retaining zero delay/backlog |

## Equations and conservatism

For \(\alpha(t)=b+rt\) and a valid delay cap \(D\),
\(\alpha_{\mathrm{out}}(t)\leq\alpha(t+D)\), so:

\[
b_{\mathrm{out}}=b+rD.
\]

The implementation uses the fixed queue budget \(D_q\). This is conservative
but protects a flow after later admissions increase the queue's current bound.
Replacing \(D_q\) with the smaller admission-time bound without updating older
downstream reservations would be unsafe.

PBOO can tighten tandem bounds, but it is not a license to freeze burst at its
source value. A PBOO result should be a separately implemented end-to-end
oracle.

## Remaining limitations

1. Per-flow maximum packet size is absent, so the link MTU is used safely but
   pessimistically for packet service and lower-priority blocking.
2. The replay auditor is independent of controller/state claims but reuses the
   same curve engine; it is an integrity check, not a structurally independent
   mathematical implementation.
3. `chameleon_compat` encodes released semantic choices but still needs a
   randomized, numerical differential against the released Java/DiscoDNC
   stack.
4. Replay audits the ledger it is given. It detects omission, duplication, and
   drift within the recorded committed flows, but cannot prove that a caller's
   workload generator supplied every intended request in the first place.
5. Hardware effects, packet activity, headers, policing precision, and
   reconfiguration disruption require simulation or testbed evidence.

Conservatism is a property of this model, not only of a caller's search. If an
admission count stops improving, the fixed \(D_q\) burst growth, the chosen
queue-delay allocation, and the link-wide maximum packet size are all candidate
explanations before any claim of an algorithmic maximum.

See [model-contract.md](model-contract.md),
[validation-protocol.md](validation-protocol.md), and
[references.md](references.md).
