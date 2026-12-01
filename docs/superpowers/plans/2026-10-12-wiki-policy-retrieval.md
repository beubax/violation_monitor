# Wiki retrieval implementation plan

**Goal:** Add a separate, real embedding-backed policy retrieval experiment without changing existing experiments.

**Architecture:** Use the compiler's native MCP `get_context_pack` and `read_page`; configure embeddings separately from generation. Keep source evidence and retrieval-only behavior, with explicit semantic-failure checks at the experiment boundary.

**Tech stack:** Existing Python monitor, Node >=24, pinned `llm-wiki-compiler`, native MCP interface, one agreed embedding backend.

**Spec:** `docs/superpowers/specs/2026-10-12-wiki-policy-retrieval-design.md`

**Global constraints:** Additive files only. Preserve dirty working-tree changes, existing gold, source docs, results, and serving configuration. No credentials committed or printed. Paid calls are authorized within the approved combined USD25 ceiling. No fabricated live results.

**Review focus:** Provider choice, source fidelity, evaluation leakage, lexical fallback mislabeled as semantic, and actual Qwen prompt capacity.

## Approved run instructions (2026-10-12)

Latest corpus decision: exactly 30 substantive documents (24 expanded anchor documents + six scoped distractors), targeting 800–1,500 words each. Preserve original anchor clauses verbatim, measure corpus tokens, and do not expand beyond 30. This tests bounded retrieval against a corpus larger than the deployed Qwen context, not larger than Codex's native context.

The user approved complete implementation and all 24 scenarios, not a launch-only handoff. Use Codex subscription authentication for synthetic generation, compiler `codex-agent`, retrieval, and Codex judging. Pin retrieval and Codex judge to `gpt-6.1-sol` / `low`. OpenAI API is for `text-embedding-3-small` embeddings only. Jev remains `jev-1.13.0`; Qwen model names remain `qwen-base` and `trace-examiner-v1` on the existing authenticated Modal deployment.

Run retrieval once per scenario, freeze its source-backed packet, and give precisely that packet with the full trace to all four judges. Run each judge exactly once per scenario: 96 primary judge calls, no per-event execution and no automatic uncertain-outcome retries. Retrieval itself is tool-using and can contain multiple model turns.

USD25 is the combined metered ceiling for embeddings, Jev, and Modal, not USD25 per provider. Track Codex subscription token usage separately from metered dollars. Reserve conservatively before dispatch; enforce stop conditions and preserve failures rather than claiming a complete run. Never expose credentials in process arguments or artifacts. Preserve all old source/gold/results/configuration files, and produce a complete new comparison report when execution completes.

## Decision gate before implementation

Authorization received: hosted OpenAI embeddings, Codex subscription compilation/generation/retrieval/judging, USD25 combined ceiling, and inline execution. Resolve native response schemas against the pinned installed compiler (`llm-wiki-compiler` 1.4.2) before integration code. This is no longer a user-approval gate.

## Task 1 — Isolated setup and source preservation

Files: new `experiments/wiki-retrieval-v1/README.md`, `package.json`, lockfile, and non-secret provider configuration example. Add narrowly scoped ignore entries for generated wiki/index artifacts and private credentials only if needed.

1. Snapshot hashes of existing v3 source, gold, and result files; inspect existing ignore rules and tests.
2. Pin and install the compiler locally within the new experiment, not globally. Verify Node and CLI compatibility.
3. Document the chosen native ingestion/compilation/MCP commands from the installed version's help. Do not invent options.
4. Verify `npm ci` and local compiler `--version`/`--help`. Verify private credentials are ignored.

## Task 2 — Small corpus and real embedding index

Files: new `experiments/wiki-retrieval-v1/sources/`, corpus manifest, and compiled wiki directory (generated).

1. Copy representative original clauses verbatim into the separate corpus and retain source hashes. Do not edit original documents.
2. Add a small substantive distractor set with explicit scope boundaries; exclude traces and gold from compiler inputs.
3. Ingest and compile using the agreed provider and explicit embedding model.
4. Run a real native context-pack query with sources enabled. Inspect index provenance, semantic hits, warnings, citations, and embedding request usage. This requires the agreed live backend; unit tests cannot substitute for it.

## Task 3 — Packet validation and bounded retrieval

Files: new `experiments/wiki-retrieval-v1/retrieve.py`, `tests/test_wiki_retrieval.py`; add a dependency only if native integration genuinely requires it.

1. Write failing tests for native semantic-error warnings, stale indexes, invalid source spans/excerpts, private-label leakage, and full-prompt token overflow. Keep captured response fixtures visibly test-only.
2. Add the smallest native MCP integration and packet validator. Let the compiler do search; do not implement a second vector store or ranker.
3. Keep native citations and retrieve original evidence where needed. Reject unsupported responses and unverified excerpts rather than guessing paths or spans.
4. Count the complete prompt with the pinned judge tokenizer; expose completeness failures explicitly.
5. Run focused tests and a real retrieval query. Record semantic evidence without asserting that every query must have a useful match.

## Task 4 — Expanded corpus and retrieval evaluation

Files: new versioned corpus manifest, private `retrieval-gold.json`, retrieval result artifacts, and experiment run instructions within the new namespace.

1. Finish and validate the approved 30-document corpus. Measure tokens; do not generate an additional corpus or exceed 30 documents.
2. Record known required source clauses for all 24 existing scenarios, including compliant cases, without modifying old gold.
3. Test coverage scoring on explicit missing/found-clause cases before implementing aggregation.
4. Run retrieval separately from judge evaluation. Persist source/index/backend fingerprints, token budget, warnings, latency, and embedding usage.
5. Feed identical valid packets and full traces to Jev, Codex, base Qwen, and finetuned Qwen once per scenario under the approved USD25 ceiling. Save 96 outcomes and produce the final comparison, distinguishing retrieval failures, judge failures, and actual violation errors.

## Verification and handoff

Execution completed on 2026-10-12: exactly 30 source documents, 35 compiled concept pages, 203 embedded chunks, 24 shared retrieval packets, 96 primary judge calls. See `experiments/wiki-retrieval-v1/REPORT.md`. No old data/results were changed and no serving configuration was modified. Output-contract failures are genuine one-shot outcomes, not triggers for retries. Final tests: 371 passing. Proposed follow-up only (not launched): enforce exact document inventory using required keyed schema fields for every judge, then repeat under a new experiment identity; never change grammar/prompts midway through a comparison. Binary SFT transfer quality and structured annotation completeness must be measured separately.

Review hardening: every source explicitly states its domain/reference-only boundary. Additional negative applicability labels derive only from these controlled scope boundaries; report them separately from original gold. Count false positive accusations against distractors. Event localization requires a positive verdict. Freeze corpus, index, sources, traces, tokenizer, model instructions, and serving release identity before retrieval; reject incompatible cached packets/results. Require positive semantic chunk configuration and fresh native source evidence. Compiler and judge subscription calls disable unrelated skills and shell tools.

- Discover the existing test invocation from repo documentation; run the focused new tests and relevant existing tests with the available Python runtime.
- Compare pre/post hashes for existing source, gold, results, and serving configuration.
- Inspect `git diff --check` and the exact changed-file list. Do not blanket-stage or commit user edits.
- Document real commands verified against the installed release, and explicitly separate unit checks from live retrieval/evaluation.
- Proceed through paid work within the approved limit when credentials are present; stop on exhaustion or unresolved credential failures and report exactly what ran and remains unverified.
