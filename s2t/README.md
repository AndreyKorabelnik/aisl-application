# aisl-s2t 0.1.0a13 — pinned REST consumer

External deterministic application; no SDK, Framework imports, database, SQL parser,
LLM, source checkout or Knowledge Base writes. It consumes only published Datamart Processing
Table attribute catalogue pages, bounded Attribute batch first pages and individual Attribute lineage continuations (one contract, no view selectors) for an explicitly selected system/revision/table. No revision auto-selection. Only requested attributes receive detail reads; no legacy embedded Table batch or full Workflow is required. Batch reads at most 20 attributes and 50 groups each; individual continuations read up to 500 groups. Full attribute context occurs only on the first page.

```bash
python -m pip install .
aisl-s2t build --base-url http://127.0.0.1:8080 \
  --system-id SYSTEM --revision-id REVISION --table-id TABLE --output s2t.csv
```

Optional `--attribute-id` (repeatable), `--page-size` (1–100), `--timeout`.
`AISL_BASE_URL` and `AISL_API_TOKEN` can be set in the environment. The URL is the
server origin (or deployment prefix), not the full Knowledge API path.

The only output artifact is UTF-8 CSV with a single header and exactly seven columns:
`datamart_schema,datamart_table,datamart_column,replica_schema,replica_table,replica_column,calculation`.
The internal evidence composition is not an output contract. No JSON, sidecars,
Excel, Markdown, render command or direct-depth output. Intermediate relation names
may appear in calculation evidence but are never reported as replica endpoints.

Replica columns describe terminal external value sources identified by published
static evidence (not independent proof of a deployed replica). Only observed terminal field identities with confirmed external classification and
explicit projection value contribution or parser-proven CASE/IF predicate that
determines a projected value populate the table/column cells. The schema cell is
filled only when the schema is resolved; otherwise the known table/column are
retained and the unresolved schema is qualified in calculation. Unresolved/ambiguous/unsupported condition observations
retain their candidate names and qualifications in calculation; unknown endpoint cells
are blank. Schema placeholders are not guessed. Literal expressions have blank replica
cells and a CONSTANT marker. Relevant expressions, branch and scope conditions, JOINs,
and gap qualifications are retained from published facts, not reconstructed by parsing.
Local evidence is associated through exact published seed and field identities, including
propagated fields without a separate terminal usage. Conditional values and proven CASE/IF projection predicates are value
dependencies; row-set filter and JOIN predicates alone are not replica endpoints. JOINs follow the observed value path and
row-set constraints, not unrelated outer enrichments.
Exactly one row per combination of the first six columns. Multiple distinct
calculations for that key share one numbered evidence list; each alternative
references its original ordered fragments (not an executable SQL sequence).
Identical calculations and repeated evidence text are deduplicated. Branches,
conditions, statuses and gaps retain their variant membership. A single
calculation is unchanged. Grouping blank replica cells does not establish a
common physical source: unresolved candidate names remain in the alternatives.
Empty published tables produce a header-only CSV and a warning on stderr (no fake attribute).
Table-level warnings and revision identity are printed to stderr, not additional files.
Spreadsheet-formula prefixes are escaped in CSV. Full evidence remains accessible through
pinned Knowledge REST API; calculations are best-effort static descriptions, not an
assertion of complete runtime logic.

Run targeted tests with `python -m pytest -q tests`.
