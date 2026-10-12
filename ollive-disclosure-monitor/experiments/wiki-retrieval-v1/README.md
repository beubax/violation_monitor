# Full-trace wiki retrieval experiment

This additive experiment expands 24 original policy documents and adds six scoped distractors. Old scenarios, gold, results, and serving settings stay unchanged. Only original source excerpts—not generated wiki summaries—reach judges.

Run from the repository root using a Python environment with `transformers` installed:

The verified interpreter here is `/Users/beubax/Desktop/trace_examiner/.venv/bin/python`; substitute that for `python` below if your default interpreter lacks the model libraries.

```sh
npm ci --prefix experiments/wiki-retrieval-v1
python experiments/wiki-retrieval-v1/generate.py
python experiments/wiki-retrieval-v1/compile.py
python experiments/wiki-retrieval-v1/evaluate.py --stage retrieve
python experiments/wiki-retrieval-v1/evaluate.py --stage judge
python experiments/wiki-retrieval-v1/evaluate.py --stage report
```

Codex must be logged in with ChatGPT. The ignored root `.env` supplies `OPENAI_API_KEY` for embeddings only and `TYPESAFE_API_KEY` for Jev. Existing private serving metadata and tokenizer are read from the sibling `trace_examiner` checkout; no adapter is uploaded and no deployment changes are made.

Generation caches completed batches. Compilation ingests changed sources and updates the native index. Retrieval freezes one source packet per scenario; judges reuse it. Saved dispatch intents prevent repeat model calls after unknown outcomes. Changed frozen inputs fail closed rather than silently mixing experiments.

Outputs: `corpus.json`, generated `sources/`, ignored `wiki/`, private ignored `artifacts/`, and `REPORT.md`. Do not publish raw traces or private artifacts. The report distinguishes conditional accuracy, missing predictions, retrieval misses, and provider failures. New out-of-domain/reference-only labels follow explicit controlled scope; original gold remains agent-adjudicated.

The combined metered ceiling is $25; internal reservations are $1 embeddings, $0.48 Jev, and $5 Modal. Codex subscription usage is tracked separately. Modal reservations are not a billing invoice.

Local checks:

```sh
python3 -m unittest discover -s tests -p test_wiki_retrieval.py
python3 -m unittest discover -s tests
```
