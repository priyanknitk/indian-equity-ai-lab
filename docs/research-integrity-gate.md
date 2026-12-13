# Research integrity gate

Run all repository and local-data integrity checks in one fail-closed command:

```bash
uv run ieal verify-research-integrity
```

The command runs Ruff and pytest, then audits NSE CM source provenance and
identity conflicts. It rebuilds the point-in-time EQ research panel twice in
temporary directories, compares the output hashes, checks a known KMEW
split/bonus boundary in the `2025-12-18` through `2025-12-22` sample, and
verifies that the all-series corporate-action provider does not regress the
TejHQ baseline. Temporary audit outputs are removed after the run.

The verdict is:

- `PASS`: every check passed without data-quality warnings.
- `PASS_WITH_WARNINGS`: every invariant passed, but the NSE source has warning
  rows. Warnings are evidence for review, not a failed invariant.
- `FAIL`: any command, provenance check, identity conflict, panel invariant,
  repeatability check, action-boundary assertion, or provider regression failed.

The command exits nonzero only for `FAIL`. It always writes
`data/research_integrity/summary.json` with input hashes, failed and warning
check names, and evidence for every check. Raw market data and canonical inputs
are never modified.

Use another representative sample explicitly when needed:

```bash
uv run ieal verify-research-integrity \
  --start 2025-12-18 \
  --end 2025-12-22 \
  --output-dir /tmp/research-integrity
```

The defaults expect the repository's local canonical reference files and raw
NSE archives. Unit tests can establish code correctness, but this gate is the
stronger check because it validates the actual local evidence and rebuilds
derived research inputs from that evidence.
