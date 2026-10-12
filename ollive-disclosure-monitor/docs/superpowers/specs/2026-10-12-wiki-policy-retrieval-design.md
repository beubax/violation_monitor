# Additive wiki policy retrieval experiment

## Goal

Retrieve relevant policy evidence from a corpus too large for the judge's prompt, then evaluate existing judges against the same source-backed packet and full trace. Enable semantic embeddings in the compiler's native `get_context_pack`. Retrieval must not decide whether a violation occurred.

## Approved execution direction (2026-10-12)

- Corpus size approved after discussion: exactly 30 substantive documents, targeting 800–1,500 words each. Expand the 24 existing anchor documents without altering their clauses, plus six scoped distractors. This exceeds the deployed Qwen context, not necessarily Codex's context; do not claim enterprise-scale evaluation or that Codex cannot read the whole corpus.

- User authorized implementation, synthetic document creation, wiki compilation, and a complete evaluation over all 24 existing v3 scenarios. Continue through the evaluation, not merely a smoke test or a launch. Preserve every existing experiment.
- Use the Codex subscription, not OpenAI text-generation API billing, for synthetic generation, wiki compilation, retrieval, and Codex judging. Compilation provider: `codex-agent`.
- Retrieval agent and Codex judge: `gpt-6.1-sol`, reasoning effort `low` (user called it "light"). The retrieval agent finds policy evidence only; it must not judge violations.
- Embedding provider: OpenAI API; embedding model: `text-embedding-3-small`. Load the user's private key from ignored environment configuration. Do not print, commit, pass as argv, or publish credentials.
- Create exactly one frozen retrieval packet per scenario and reuse that identical packet plus the entire trace for Jev (`jev-1.13.0`), Codex, Qwen base (`qwen-base`), and finetuned Qwen (`trace-examiner-v1`).
- Evaluate ONCE per model per scenario: 24 retrieval executions and 96 primary judge requests. No per-event loops, selector unions from old experiments, repeat sampling, or automatic judge retries. Agentic retrieval can require multiple tool calls/turns.
- Approved total metered ceiling: USD25, covering embeddings, Jev, and Modal combined. Codex subscription consumption is logged separately and API-equivalent estimates must not be presented as actual API charges. Do not treat old serving allowances as an additional budget.
- Save resumable stage artifacts, durable judge dispatch intents, warnings, failures, provenance, raw/sanitized responses, scores, and a final comparison report in the new experiment namespace. An unknown-outcome judge request must not be sent again automatically.
- User wants completion overnight; work continuously, but do not guarantee a finish time or conceal partial execution if quotas, budget, provider failures, or context limits prevent completion.

## Preservation and scope

- Preserve all existing scenarios, policy documents, gold, experiments, results, and deployments. No migration or replacement of the v3 workflow.
- Use the current v3 corpus: 24 policy documents in `data/policies-v3/bundles/*/documents`, with scenarios identified by `data/policies-v3/manifest.json`.
- New corpus, wiki, gold annotations, packets, and results live under a distinct `wiki-retrieval-v1` experiment namespace. Never regenerate the old fixtures.
- No training or serving configuration changes. Metered embeddings/Jev/Modal calls are now authorized within the approved USD25 ceiling; generation remains subscription-backed.

## Retrieval architecture

1. Create a separate fictional policy corpus with original anchor requirements preserved verbatim. Add substantive, scoped distractor documents without changing the obligations governing existing scenarios.
2. Compile it offline with `llm-wiki-compiler`. Pin the released compiler version before implementation; do not depend on a moving GitHub branch.
3. Configure an explicit embedding provider and model. Compilation produces the persistent embedding index; runtime embeds the search prompt using that same backend/model.
4. The retrieval-only agent uses native `get_context_pack` with `includeSources: true`, plus `read_page` when necessary. Native retrieval combines lexical evidence, semantic matches, and wiki links. Do not use `query_wiki` to generate a violation judgment.
5. Produce a bounded packet of exact policy excerpts and source references. Judges receive that packet plus the full trace, without the old raw-policy-to-polished-JSON transformation.

The compiler is locally installed and pinned to 1.4.2 in the new experiment. Semantic retrieval is a native capability requiring configuration, not a new search function to implement here.

## Embedding configuration decision

The user selected hosted OpenAI embeddings. The alternatives below document the earlier choice, not an unresolved implementation gate:

- Hosted OpenAI-compatible embeddings: configure `LLMWIKI_EMBEDDING_PROVIDER=openai`, an explicit embedding model, and a private API credential. Hosted calls have a cost and transmit synthetic policy text and retrieval queries to that provider.
- Local Ollama embeddings: configure `LLMWIKI_EMBEDDING_PROVIDER=ollama`, an explicit embedding model, and the local `/v1` endpoint. Requires installing/running the model locally, but does not require a hosted embedding subscription.

Compilation/generation and embedding backends are independent. The deployed Qwen chat endpoint is not an embedding endpoint. Credentials stay outside Git and must not appear in logs, packets, or W&B artifacts.

## Semantic-run validity

Native retrieval can fall back to lexical ranking. For this experiment, missing/outdated indexes, query-embedding failures, semantic-retrieval failures, or stale selected entries invalidate a semantic run. Record the error explicitly; do not silently label the fallback as an embedding result. A functioning query may legitimately produce no useful matches; do not fabricate evidence or success.

Persist compiler version, embedding backend/model, corpus/index fingerprints, retrieval arguments, native warnings, source citations, token counts, and timing alongside each packet. No private gold, scenario verdicts, reward metadata, or judge predictions enter compilation or retrieval.

## Packet contract and token budget

Use a versioned JSON packet containing source document identity/version, source hash, source span, and exact excerpt for each item, plus retrieval provenance and completeness status. No verdict, predicted violation, or invented requirements.

Budget against the actual judge tokenizer and complete prompt, not only the compiler's approximate token estimate. The current Qwen deployment allows 15,360 total tokens with up to 4,096 output tokens: available policy space is the remainder after the trace and instructions. No fixed 4,000-token packet guarantee. Never truncate evidence silently; explicitly report requests that cannot fit.

## Evaluation

Keep new retrieval annotations separate from existing gold. Use known required clauses for both violated and compliant scenarios, with source spans recorded privately. Report required-clause recall and complete-required-clause coverage under the packet budget, plus latency, embedding usage/cost, packet tokens, citation validity, and downstream judge metrics. Do not claim exhaustive retrieval precision without labeling all relevant distractors.

Generate exactly 30 documents and measure their corpus tokens. Validate real embedding-backed retrieval before dispatching the judges. Synthetic distractors must be checked for accidental applicability or contradictory obligations before treating existing gold as unchanged.

## Implemented run and observed constraints

Completed on 2026-10-12 in `experiments/wiki-retrieval-v1`: 30 sources (24 verbatim anchors plus six scoped reference-only distractors), 40,462 words, 47,291 Qwen tokens, 35 concept pages and 203 embedded chunks. Original sources/gold/results and serving settings are unchanged.

All sources state an explicit domain/reference-only scope boundary. Extra negative applicability annotations derive from those controlled boundaries, not an unverified assumption that every distractor is irrelevant. Original gold remains agent-adjudicated. Corpus/index/source/trace/tokenizer/serving-release fingerprints bind every packet and cached result. The embedding-only gateway uses a stable loopback endpoint because the compiler fingerprints the embedding endpoint; it exposes no real API key to Codex or MCP. Only the three read-only wiki tools are approved.

All 24 retrieval executions and 96 one-shot judge calls completed. Eight Qwen responses omitted requested policy assessments and remain unresolved. Strict scenario scoring treats unresolved outputs as incorrect on decisive gold; individual validated rows and a matched subset are secondary diagnostics, never repaired results. Do not change schema, prompts, corpus or deployment midway through a comparison. A future exact-inventory schema experiment needs a new identity and explicit run authorization. See `experiments/wiki-retrieval-v1/REPORT.md` for results and limitations.
