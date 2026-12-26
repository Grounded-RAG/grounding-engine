# Generic grounded pipeline implementation plan

Goal: use one evidence-to-model pipeline without question/document-specific handlers.

User-authorized execution: implement directly, no agents, no model calls, no LoCoMo,
no staging or commits. Preserve existing user edits and free-only routing.

Architecture: bounded conversation and generic sparse/dense retrieval feed one shared
prompt/response contract. Provider adapters handle transport only. Runtime validation
checks schema, cited source identity and literal provenance, not question vocabulary.
Local mode is explicitly a source preview rather than a simulated reasoning model.

1. Preserve old failure inputs and semantic expectations as evaluation data. Add
   failing regressions proving all question forms reach the same provider path,
   conversation reaches the provider, and tailored prompt/selection rules are gone.
2. Replace query classifiers, type-based evidence policies, local answer handlers,
   and tailored provider prompts. Remove résumé/date handler modules and their
   verification shortcuts. Keep generic context, isolation, budgets and provenance.
3. Wire explicit insufficient-evidence status through shaping so model explanations
   survive without exact refusal wording. Keep free-only endpoint/pricing guards.
4. Migrate obsolete template/classifier assertions to generic pipeline regressions
   and saved-response replays. Do not claim local source previews prove reasoning.
5. Self-review, then run the full backend suite with the external-network guard,
   frontend checks if the public contract changes, Ruff and whitespace checks.
   Record actual results and limits in the existing diagnosis report.

Review focus: no model bypass by question text; bounded ordered conversation;
no cross-tenant evidence; unknown/invented citations rejected; refusal explanations
preserved; date anchors passed as context rather than interpreted by special code;
no paid routing or silent fallback; no broad test skips hiding semantic coverage loss.

Execution complete: 457 backend tests, 8 frontend tests and typecheck, 8 free-transport tests pass. Changed-file Ruff and whitespace checks pass. No model calls; readiness HTTP 200. Details and limitations are in backend/reports/diagnosis-current/diagnosis.md.
