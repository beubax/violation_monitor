# violation_monitor

Policy-violation research: QLoRA training and serving, paired with agent-trace evaluation and wiki-based policy retrieval.

| Project | Purpose |
|---|---|
| [trace_examiner](trace_examiner/README.md) | Dataset preparation, training, validation, Modal/vLLM serving, inference benchmarks, and W&B reporting |
| [ollive-disclosure-monitor](ollive-disclosure-monitor/README.md) | Trace evaluation, provider integrations, scoring, and saved-run inspection |
| [Wiki experiment](ollive-disclosure-monitor/experiments/wiki-retrieval-v1/README.md) | Compile policy documents, retrieve original source excerpts, and compare four judges |

Run each project's commands from its own directory. They retain separate dependencies and environments; there is no combined installation step.

Both original Git histories are retained unchanged. The staged consolidation is a merge of their existing tips; committing it records both histories without rewriting timestamps.

Private artifacts, credentials, checkpoints, environments, generated wiki storage, and saved runs are not copied into this repository. Original repositories and their private local files remain untouched. Some experiment scripts retain machine-specific paths to the original sibling repositories; this consolidation is not a portability refactor. Configure those paths and provide the required private artifacts before running cloud experiments from a new checkout.

## Commit the prepared consolidation

```sh
git status
git commit -m "Combine training and trace evaluation in violation_monitor"
```

No new commit or GitHub repository is created automatically by this prepared working tree.
