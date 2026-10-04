# Legacy v1 archive index

The current application is the policy-driven v2 system described in README.md and policy-monitor-v2-spec.md. The following files are historical v1 materials, retained for provenance and comparison only:

- `disclosure-monitor-prototype-spec.md`, `implementation-plan.md` and `evals/review.md`.
- `data/manifest.json`, `data/directory.json`, `data/vocabulary.json`, `data/policy.json`, and `data/scenarios/`.
- `evals/protocol.json` and `evals/gold.json`.
- Existing ignored `runs/` artifacts with formats other than `policy-run-v2`, including v1 oracle, investigation, timing and evaluation output.

The v1 documents' commands, candidate vocabulary, seven-day window, timing schedule, cost estimates and draft gold are retired. They do not describe or validate v2. No old implementation is kept as executable compatibility code: Git retains it. The runtime rejects old scenarios/protocols and labels incompatible saved runs unsupported. There is no v1 playback, conversion or investigation endpoint.

User run archives and secrets remain in place. Do not delete or rewrite them to prepare v2. New v2 runs use a fresh directory and database. Legacy JSON is deliberately unchanged; this index identifies its status without editing historical evidence.
