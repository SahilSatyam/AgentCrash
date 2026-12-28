# Agent instructions pointer

Canonical docs live in `docs/`. New agent sessions, read in this order:

1. [`docs/PRD.md`](docs/PRD.md): what 0.5.0 is and is not.
2. [`docs/plans/0.5.0-core-implementation-plan.md`](docs/plans/0.5.0-core-implementation-plan.md): phases, work packages and exit evidence. The owner replied `go` on this plan.
3. [`docs/adlc/README.md`](docs/adlc/README.md): index of the lifecycle documents.

The core package must stay domain-free: `tests/test_generic_core.py` enforces it.
