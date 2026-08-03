# Mathematical and baseline references

- Jean-Yves Le Boudec and Patrick Thiran,
  [*Network Calculus: A Theory of Deterministic Queuing Systems for the Internet*](https://leboudec.github.io/netcal/latex/netCalBook.pdf).
  The output-arrival, service-curve, backlog/delay, packetization, and
  concatenation results are the primary mathematical reference.
- Amaury Van Bemten et al.,
  [*Chameleon: Predictable Latency and High Utilization with Queue-Aware and Adaptive Source Routing*](https://schmiste.github.io/conext20chameleon.pdf),
  CoNEXT 2020. This is the source of the `chameleon_compat` semantics and of
  the queue-delay-allocation design the verifier assumes.
- The released
  [ECES-DNM implementation at audited commit `aee38e2`](https://github.com/AmoVanB/eces-dnm/tree/aee38e2b5d5b5ebf923c2517ad387852aa6a8838)
  is the compatibility-code reference. The current golden sequence is ported
  from that tree; a randomized Java/DiscoDNC differential is still required.
- IETF RFC 9320,
  [*Deterministic Networking (DetNet) Bounded Latency*](https://www.rfc-editor.org/rfc/rfc9320.html).
  Section 4 describes deterministic delay analysis and explicitly notes the
  \(rV\) burst increase caused by delay jitter.
- [*Exploiting Queue Information for Scalable Delay-Constrained Routing in
  Deterministic Networks*](https://doi.org/10.1109/TNSM.2024.3435769),
  IEEE TNSM 2024. Equations 3–4 state the practical
  \(\alpha'(t)=\alpha(t+D)\) and \(b'=b+rD\) propagation used here.
- Amaury Van Bemten,
  [*Design, Implementation, and Evaluation of Mechanisms for Predictable
  Latency in Programmable Networks*](https://mediatum.ub.tum.de/doc/1543366/1543366.pdf).
  This provides additional implementation and evaluation context for
  Chameleon.
- Amaury Van Bemten,
  [*DetServ: Network Models for Real-Time QoS Provisioning in SDN-based
  Industrial Environments*](https://mediatum.ub.tum.de/doc/1420159/document.pdf).
  Section V-C explains why admission must preserve earlier lifetime
  guarantees; equations 30–32 derive state-independent burst propagation from
  a fixed queue-delay allocation.
- Giuseppe Rizzo and Jean-Yves Le Boudec,
  [*Pay Bursts Only Once Does Not Hold for Non-FIFO Guaranteed Rate
  Nodes*](https://infoscience.epfl.ch/bitstreams/b60912e3-47d3-4529-9e04-3197ec19b5d4/download).
  This defines an important FIFO boundary for any future PBOO oracle.

References justify equations only under their stated assumptions. They do not
replace differential tests, flow-level replay, or packet-level validation.
