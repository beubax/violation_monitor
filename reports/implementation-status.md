# Local implementation decisions and execution gates

As of 2026-10-10, data normalization, reviewed-evidence readiness regeneration, shared prompts/scoring, bounded smoke/pilot/main training, durable private tracking, lazy Modal controls, frozen PolicyGuardBench evaluation and independent case validation/projection are implemented locally. Real experiment completion still requires approved source review and GPU runs. The experiment report records current measurements as pending.

The focused `tracking.py` owns bounded W&B workers and authoritative local records. Offline restarts use separate SDK segments with a shared logical run ID and optimizer-step axis; checkpoint recovery records rolled-back observed steps. These decisions preserve checkpoint/metrics progress when tracking fails, without claiming SDK-native offline resume.

Modal uses ordinary Python with lazy `App.run(detach=True)` and `Function.spawn()`, so help, staging and configuration checks precede resource/image construction. Existing resources are referenced only after approvals; uploads are separately scoped. The start ledger caps three starts and is not a distributed lock. The operator serializes one paid job and one writer, including across Apps. Real fresh-container durability is pending.

Readiness consumes supplied human attestations bound to raw/source/original normalized-pair identity, then hashes evidence and regenerates mapped-group partitions. It never fabricates review or changes flags in place. Cached actual tokenizer measurements determine both-label 2,048-token coverage; policy-family identity remains unresolved. Explicit config copies resolve identity while retaining every launch/privacy/budget setting.

`configs/main.json` uses explicit `max_train_examples: null` to select all eligible training pairs for one epoch. Pilot remains capped at 5,000, smoke at 256/20 steps. Main execution needs pilot quality, fit, measured cost and separate approval; unchanged 30-minute/three-start limits are not proof that a full epoch fits.

Frozen comparison binds the original training manifest/partitions, saved adapter integrity and completed validation calibration/selection bundle before test access. The independent 20 constructed cases remain provisional, with 0 human-reviewed/locked cases. Custom transfer inference is not implemented; it must preserve both adapter training identity and independent target identity without relaxing PolicyGuardBench comparison checks. vLLM, APIs, persistent serving and evidence-generation training remain later work.

No source acquisition, real human-review claim, image build, upload, cloud resource creation, online tracking, paid GPU job or benchmark result was performed in this local implementation.

Task 7 local verification: the actual cached-tokenizer/training/scoring/cloud suite passed 269 checks with three explicit real-GPU skips. `uv lock --check`, wheel/sdist build and `git diff --check` passed. These are implementation checks, not detection quality or hardware measurements.
