# Verifier examples

Both examples run from the repository root with no dependencies installed.

## Admission verification loop

A complete online admission controller: it offers a saturating sequence of
flows, verifies each one, commits the accepted deltas into its own snapshot,
prints the resulting queue headroom, and finally replays the committed ledger
to prove the snapshot matches the decisions.

```bash
PYTHONPATH=src python3 examples/verifier/admission_loop.py
```

Read [`admission_loop.py`](admission_loop.py) alongside
[section 7 of the usage guide](../../docs/usage-guide.md#7-traffic-admission-verification).

## JSON black-box request

One self-contained envelope carrying topology, state, flow, and path:

```bash
PYTHONPATH=src python3 -m verifier.interface.cli \
  examples/verifier/validate_request.json
```

After installing the package, the console script is equivalent:

```bash
dnc-validate examples/verifier/validate_request.json
```

The request declares API version 1.2 and an explicit `theory_tight` semantic
profile. Every response records the profile and a canonical topology SHA-256.
Use `chameleon_compat` only for baseline-replication requests.
