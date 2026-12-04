# aisl-s2t 0.1.0a9 — pinned REST consumer

External deterministic application; no SDK, Framework imports, database, SQL parser,
LLM, source checkout or Knowledge Base writes. It consumes only published Datamart Processing
Table pages for an explicitly selected system/revision/table. No revision auto-selection.

```bash
python -m pip install .
```

```bash
aisl-s2t build --base-url http://127.0.0.1:8080 \
  --system-id SYSTEM --revision-id REVISION --table-id TABLE \
  --depth terminal --output s2t.json
```

Optional `--attribute-id` (repeatable), `--page-size` (1–100), `--timeout`.
`AISL_BASE_URL` and `AISL_API_TOKEN` can be set in the environment. The URL is the
server origin (or deployment prefix), not the full Knowledge API path.

Canonical output `aisl-s2t/v3` preserves revision and exact target identities,
observations and supporting IDs, SQL branch/role/identity and evidence, direct/local/physical/continued
facts, expressions, gaps and parameters, and linked workflow context. Shared processing
collections, including gap-code links, are stored once with exact per-attribute references.
Table processing and each linked workflow SQL context reference the same report-level
`processing.file_contexts` and `processing.parameters` collections through ordered
`file_contexts_refs` and `parameters_refs` lists. Each shared file context also uses
`parameters_refs` instead of inline parameters. Resolve IDs by `file_context_id` and
`sql_placeholder_binding_resolution_id` respectively, preserving list order and occurrences.
A conflicting payload for one identity is an explicit error. The report-level pool may
contain evidence referenced by the table or workflow but not by a selected attribute.
JSON uses compact deterministic serialization; the mapping and diagnostic content is unchanged. Source-span descriptors
remain but their raw `text` bodies are omitted. Enrichment is not used. No unknown source is
substituted with the target field name. Literal projections remain explicit even when the
published origin has an unresolved status. `direct` uses published direct edges and explicit
projection input references; a workflow-local recursive result is not claimed to be a direct edge.
`terminal` preserves origin and lineage observations distinctly; it does not claim their
semantic equivalence. Terminal lexical usage roles are preserved only from an exact published
usage ID, relation ID and column match. A projection usage is not proof of contribution to the
value. If a depth has no observations, report that explicitly, not absence of a source.
The original 26-column CSV layout is a presentation of the canonical JSON. A row audit
maps every visible row back to its exact attribute and mapping, including status, roles,
gap and join IDs. CSV cells with spreadsheet-formula prefixes are escaped; exact values
remain in JSON. Unknown fields are blank. Markdown displays status, source role and gaps.
All formats preserve target-only rows and do not collapse distinct evidence into one row.
The presentation audit, Markdown and Excel Info sheet explicitly expose table-level gaps
and the published/selected attribute counts, even when there are no mapping rows.
The historical CSV layout remains unchanged.

```bash
aisl-s2t render --input s2t.json --format csv --output s2t.csv
aisl-s2t render --input s2t.json --format markdown --output s2t.md
# Optional Excel support: python -m pip install .[excel]
aisl-s2t render --input s2t.json --format xlsx --output s2t.xlsx
```

Excel contains the same 26 columns, a Row audit sheet and revision information. It writes
literal text (no formulas); overlong cells fail explicitly instead of truncating. XLSX logical
content is deterministic; ZIP metadata bytes need not be identical. Full same-corpus semantic
parity and final delivery acceptance remain separate work.

Run targeted tests with `python -m pytest -q tests`. This stage is a bounded implementation candidate,
not an accepted release.
