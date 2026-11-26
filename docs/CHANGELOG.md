# Changelog

## Unreleased — Ross knowledge integration

- Pin and build Verilator 5.054 and the Yosys v0.70 release archive with built-in Slang;
  retain Icarus 11.0 and rebuild the VPI probe. Preserve the previous local EDA image.
- Reuse lint evidence for quality evaluation only when all source hashes match;
  handle Slang file lists and Yosys JSON statistics while retaining legacy image support.

- Replace hard-coded static score admission with v2 risk gates, capped advisory deductions,
  contract/dependency provenance, source-bound reviews and evidence-based repair progress.
- Fall back to Yosys latch cells when the installed Verilator lacks the LATCH warning;
  expose unavailable checks and record the active policy in new batch reports.

- Render console synthesis results as deduplicated line-by-line summaries; preserve raw evidence files.

- Persist explicit menu output-limit overrides across env resolution; restore role limits with `env`.

- Show live bounded Ross research and Memory retrieval summaries before generation.
- Display candidate lineage/budgets and EDA/Vivado start/end activity.
- Restrict Debugger JSON Schema to current actions; reject and retry invalid selections before safe repair fallback.
- Add control-only VPI simulation progress evidence and an explicit inner simulation wall-clock budget.

- Simplify console events/configuration, deduplicate artifacts by content and explain score rejection.
- Add configurable task output directories and per-session time/token summaries with unknown-usage flags.

- Read runtime/Memory/EDA/Vivado/Ross settings from the selected env profile before confirmation.
- Add independent role model settings with global inheritance; isolate temporary output limits.
- Expand the annotated env template and save sanitized effective role settings in run evidence.

- Place release/community/reference notices under docs; keep README and LICENSE at root.
- Add optional AMD Doc Search over Streamable HTTP MCP, with query and response evidence.
- Index pinned Ross Skills and Design Examples across all domains; load references on demand.
- Let Planner, Generator and Debugger select bounded research actions using current providers.
- Keep external examples unverified; cite eligible references only in verified candidate memories.
- Add console switches and setup/diagnostic commands. No new HLS or board execution backend.
- This section describes the local working branch, not the v0.3.0 release.

## 0.3.0 — 2026-10-28

Step-by-step dates, before/after behavior and evidence windows are preserved in
[the development history](CHANGE_HISTORY_ZH.md).

Research preview of the complete RTL generation-to-synthesis engineering loop.

- Rename product/package to RTLForge; add the Windows console launcher source.
- Add clarified clock/reset/handshake contracts and bounded Planner validation retry.
- Prioritize remaining repairs after repair-introduced compile errors; preserve evidence.
- Continue an existing candidate with additional repair budget, without re-planning.
- Prompt on provider output truncation and retry with a user-selected larger limit.
- Store five typed Memory categories with scoped Debugger retrieval.
- Integrate official AMD Vivado MCP, source-bound synthesis constraints/results and repair feedback.
- Add generic module reuse, frozen contracts/sources, transitive dependencies and top-only generation.
- Update the handbook, MIT license, public examples, clean-checkout tests and release boundaries.

The local full BM decoder passed 160 independent frames and real Vivado OOC synthesis:
7,825 LUT, 4,586 FF, WNS +2.475 ns at 10 ns. Private task artifacts/RTL are not bundled.
This is one engineering case, not a benchmark-wide effectiveness or performance claim.

Not delivered: Compose deployment, asynchronous consolidation, external-document RAG,
dedicated waveform-summary tool, or controlled scoring/Memory effectiveness ablations.
