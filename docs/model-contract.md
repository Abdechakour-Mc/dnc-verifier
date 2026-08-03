# Standalone DNC model contract

This document states what the verifier proves. It is a deterministic network
calculus model, not a packet-level digital twin of a switch.

## Traffic and topology assumptions

- Every admitted flow has a source token-bucket envelope
  \(\alpha_f(t)=b_f+r_ft\).
- Paths are unsplittable, directed, connected, loop-free queue-level paths.
- Priority 0 is the highest strict-priority class.
- Packets are FIFO within one priority class.
- Links are work-conserving, constant-rate servers with configured processing
  overhead and maximum packet size.
- Each transit ingress \(i\) is shaped by its own physical-link envelope
  \(\min(b_i+r_it,\;L_i+C_it)\), where both capacity \(C_i\) and maximum
  packet size \(L_i\) are derived from that ingress link in the topology.
  The output port's packet size is not substituted for \(L_i\). Local traffic
  is not input-link shaped.
- All configured arrival curves and service curves are deterministic upper and
  lower bounds. Correlation, clock error, switch implementation details, and
  stochastic multiplexing are outside this proof.
- No untracked best-effort or control traffic shares a queue used by guaranteed
  flows. Such traffic needs its own arrival envelope or hardware isolation.

## Burst propagation

If a flow entering a system is constrained by
\(\alpha(t)=b+rt\), and that system provides a valid delay bound \(D\), then a
safe output envelope is:

\[
\alpha_{\mathrm{out}}(t)\leq\alpha(t+D)
  =(b+rD)+rt.
\]

Therefore the implemented recurrence

\[
b_{i+1}=b_i+r_fD_i
\]

is a valid delay-bound propagation rule. The verifier uses the configured
queue budget \(D_i\), but only after proving that the queue's calculated delay
bound is within that budget. This is deliberately conservative when the
calculated bound is much smaller than the configured budget.

Using the queue's smaller *current* calculated bound would not be a safe
drop-in optimization. A later same- or higher-priority admission can increase
an older flow's delay while still remaining below \(D_i\). Its already
committed downstream burst envelope would then be too small. Tightening this
requires either immutable per-flow delay contracts that all future admissions
must preserve, or an atomic fixed-point recomputation of every affected flow's
downstream reservations.

The recurrence does not add the source burst again at every hop; it carries the
existing burst forward and adds only delay-induced jitter. It is nevertheless
more pessimistic than a tandem, end-to-end service-curve analysis.

## “Pay bursts only once”

Pay-bursts-only-once (PBOO) is a tandem service-composition result. It warns
against independently charging the same burst at every node when an end-to-end
min-plus analysis can retain correlations. It does **not** justify replacing
the recurrence above with \(b_{i+1}=b_i\) in a per-hop admission algorithm.

The standalone `theory_tight` profile applies two relevant safeguards:

1. at one output port, it aggregates all higher-priority shaped traffic and
   subtracts that aggregate once from the base service curve;
2. it retains the complete piecewise residual curve instead of recursively
   collapsing it after each priority.

A future PBOO/tandem oracle should be implemented as a second analysis and
compared against the per-hop oracle. It must not be introduced as an
unreviewed shortcut in burst propagation.

## Strict-priority and packetization model

For a target priority, the standalone profile starts from a rate-latency link
service:

- processing overhead is always included;
- one maximum-size lower-priority packet is included only when a lower-priority
  queue exists, representing non-preemptive blocking;
- one maximum-size packet-service correction is applied to the service used
  for both delay and backlog; this accounts for traffic arriving while packet
  service is unavailable and avoids understating near-full buffer occupancy.

The higher-priority aggregate is removed using
\(\left[\beta-\alpha_{\mathrm{higher}}\right]^+\). The target queue is then
checked for long-term stability, horizontal delay deviation, and vertical
backlog deviation. Adding a higher-priority candidate also rechecks every
affected lower-priority queue.

## Semantic profiles

`theory_tight` is the default scientific referee:

- full piecewise leftover service;
- priority-aware non-preemptive blocking and packet service;
- finite equal-rate deviations are permitted, although they have zero
  robustness margin;
- a bound exactly equal to its mathematical delay or buffer limit is feasible.

Here “equal” means equality in the verifier's finite binary64 computation.
Acceptance never uses a positive tolerance to hide an excess, but an
exact-rational differential remains a separate validation gate.

`chameleon_compat` is a replication profile:

- recursive higher-priority subtraction;
- `LEAST_LATENCY` collapse after each subtraction;
- the released blanket \(2L_{\max}/C\) latency convention;
- strict positive rate margin and strict legacy resource-boundary decisions.

Compatibility mode is evidence about fidelity to Chameleon. It is not the
standalone, controller-independent profile that decisions should be based on,
and neither profile is a structurally independent second oracle.

## Deliberate conservative packet-size fallback

The public flow contract does not yet declare a per-flow maximum packet size.
A burst value is not automatically a packet-size declaration. The standalone
verifier therefore uses the link-wide maximum packet size for the target
packet and for a possible lower-priority blocker. This is safe, but can be
materially pessimistic for workloads made only of smaller packets.

A tighter contract should add an enforced per-flow `max_packet_bits`, require
a packetized token-bucket convention such as \(b_f\geq L_f\), retain the
maximum packet size in every queue aggregate, and keep the link MTU as a
fallback for untracked or best-effort traffic. Inferring packet size from the
workload's burst field would not be sound.

## Bit layer and omitted physical delay

Rates, bursts, packet sizes, buffers, and link capacities must refer to the same
bit layer. The verifier treats them as abstract, mutually consistent bits and
does not know which layer you meant.
A hardware certificate must account for Ethernet framing, tags, FCS,
preamble/inter-frame gap, and other wire overhead, either by transforming flow
contracts or reducing usable service capacity.

The topology has bounded processing overhead but no explicit propagation, NIC,
tagger, shaper, or control-update delay fields. The returned end-to-end value
is therefore the modeled sum of queue budgets, not a full physical latency
certificate until those omitted constants are calibrated and included.

## Known proof boundary

An aggregate queue snapshot cannot by itself prove that an input-link identity
was derived from a real admitted path. The black-box service verifies topology
adjacency, local/transit convention, and declared capacity, but two parallel
links with the same endpoint and capacity can remain indistinguishable without
flow-level provenance.

The flow-level replay auditor closes this gap for any caller that retains its
admitted flow/path records, by reconstructing the aggregates from them.
Packet-level
simulation or emulation is still required to test whether the model assumptions
represent the target hardware.

See [references.md](references.md) for the mathematical and baseline sources
used in this contract.
