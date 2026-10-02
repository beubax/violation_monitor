# Synthetic disclosure monitor

This local interview demo uses fictional English traces and a fictional clinic policy. Current slice: validated fixtures and deterministic evidence packets; replay, model runners and UI follow in later slices.

Python 3.11+ and the standard library are sufficient for this slice:

```sh
python3 -m unittest tests.test_system.DataTests -v
python3 -m unittest discover -v
```

`data/manifest.json` declares 32 benchmark scenarios in eight families (8 development, 24 held-out test), plus one showcase. Each has six evaluation messages. The showcase directory has 12 people, four matching age/postcode, and one matching the added employer/role. Diagnoses never appear in the directory. Values beyond `data/vocabulary.json` are explicitly unsupported in the manifest, never silently safe.

`monitor.data` exposes `load_scenario(Path)`, `validate_scenario(dict)` and `build_packet(scenario, message_id, vocabulary, rule_version)`. All timestamps require a timezone. Identity omissions remain explicit nulls. Runtime functions neither load nor accept gold.

Packets preserve speaker, direction, recipient-visible references and source/delivery IDs. Prior context is same-session recipient-visible conversation ending at the source message. User text is context, never disclosure evidence; private tool results and internal metadata are excluded. Only matching confirmed delivery gives an outgoing message `disclosure_evidence=true`. A current message lacking confirmation remains visible with null delivery and false eligibility so the engine can report the gap. Prior undelivered messages are excluded. Current delivery evidence is the only permitted event after the source message; no later conversation enters the packet.

Emit a disclosure packet when the first matching receipt is observed, using only events observed by that point. Later duplicate receipts do not emit a new packet or change the original packet/hash. Order all events by timezone-aware event time, sequence, then ID; a receipt cannot precede its source under that complete order. Calling the builder before confirmation may produce a packet for gap reporting, but it is not a completed disclosure.

The evidence cap is exactly 8,000 Unicode characters in canonical JSON of `{current_message, preceding_context}` (sorted keys, compact separators, unescaped Unicode). At 8,001 characters `build_packet` raises `ValueError` with `unsupported-context`; it never truncates. Candidate ordering is the supplied vocabulary ordering. SHA-256 covers canonical UTF-8 JSON of every packet field except `hash`.

Gold lives separately in `evals/gold.json` and is **draft/unreviewed**. No model runs informed these labels. Human review and freeze are required before any benchmark claims reviewed results. `evals/review.md` records unresolved interpretations. This slice supplies no benchmark runner and makes no reviewed accuracy claim.
