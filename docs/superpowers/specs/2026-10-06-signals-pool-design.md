# Signals parallel submission and late results

## Purpose

Approved amendment (2026-10-06): support one through four distinct configured slots, with submission/cost caps independent of concurrency. All two-slot examples below remain examples, not a fixed maximum. Include a compact occupied/configured indicator. Disabled configuration may have no IDs. Four-slot live verification requires four supplied dedicated Signals and separate live approval.

Extend the existing monitor so two independent retrospective analyses can remain outstanding without sharing mutable Signal configuration. Represent every reported violation, collect delayed results without repeating paid work, and preserve the existing benchmark records. Jev and Codex selection and assessment remain unchanged.

This is a proposed extension to the approved v3 architecture. Implementation and review use GPT-6.1 Sol with medium reasoning. No new paid benchmark runs or cloud Signal creation are included.

## Multiple findings in one event

Laminar documents at most one emitted event per Signal per trace, with scalar structured-output fields. New requests use a versioned contract containing a string field named `findings_json`. Its value is a JSON array of objects with `policy_id`, `event_id`, `evidence_event_ids` and `reason`; evidence IDs are arrays within that encoded JSON. The prompt asks for all supported violations, including multiple policies on the same event, without selecting only the most specific policy.

Parse the complete array and validate every entry against the submitted policy set and the saved span-to-event map. Preserve the original remote event once and identify normalized entries by remote event ID and array index. Malformed JSON, missing evidence, unknown policy IDs and ambiguous span references remain explicit invalid output, never clean negatives. Invalid entries must not erase valid sibling findings or disappear from coverage diagnostics. No silent truncation.

A terminal successful remote run with no emitted events, or a valid empty findings array, means no findings. Merely seeing no event while processing does not. The existing legacy request builder and parser remain available only for reading frozen old contracts; rebuilding an old request must preserve its original hash. Do not reinterpret the smoke result as a new-contract evaluation.

## Two dedicated submission slots

The configured pool contains two distinct, explicitly supplied Signal UUIDs. A one-ID configuration continues to work serially; it must not pretend to provide two slots. New default configuration remains disabled until the IDs and execution authorization are supplied. Only the existing Policy probe has been authorized for reuse so far; the second Signal remains a live prerequisite.

Each outstanding job owns one slot from configuration intent through confirmed terminal outcome and safe pause. Persist the assignment before any remote write. A shared local ownership registry under the runs directory prevents separate run databases from assigning the same Signal simultaneously. Continue using one local coordinator and SQLite transactions; do not introduce distributed workers or a message broker.

Before configuration/upload, inspect all active automatic Signals. A peer Signal is allowed only when it is owned by a recorded outstanding job, its observed version and configuration match that job, and its exact unique trigger cannot match the new trace. Unknown or externally changed active Signals block submission. Membership in the configured UUID list alone is not sufficient.

Configure and upload through one free slot, then service the next free slot without waiting for analysis completion. Network requests may stay sequential and bounded; the remote jobs overlap. Never reconfigure an occupied slot. Distinct jobs still get separate trace identities and submissions even when the two selectors chose identical policies. Preserve run-count caps and persist reservations before upload so crashes cannot reset the budget.

## Submission and collection

Separate submission transitions from result collection in the existing engine. A collector polls all due outstanding jobs fairly, using persisted next-poll times rather than sleeping on one job. Default polling is 15 seconds. Requests retain a bounded network timeout. A configurable local wait budget defaults to 15 minutes; exhausting it returns an awaiting-result state, not a remote failure and not a released slot.

An explicit collection operation can run again later using saved Signal, trace, run and configuration identities. Collection performs only remote GET and SQL SELECT operations: it cannot configure Signals, upload spans, rerun classifiers or spend the unused second submission automatically. A subsequent authorized dispatch can handle pending jobs separately.

Unknown configuration or upload outcomes retain ownership and require reconciliation against saved intent. No automatic repeated PATCH or POST after an uncertain outcome. A remote failed analysis is terminal but is not a clean policy result.

Cleanup is a separate guarded transition: pause only the exact owned configuration, and release ownership only after its paused state is confirmed. If analysis is terminal but cleanup is uncertain, retain both the evidence and the lease. Other slots may continue. Support an already-paused Signal, such as the manually paused smoke Signal, by comparing configuration fields and recorded version history without treating a newer unrelated configuration as owned.

## Saved results and UI

Keep original completed-run artifacts immutable. Late collection writes an append-only reconciliation revision bound to the original manifest, job, request and remote identities. Store raw remote rows, validated normalized findings, observation time and revised scoring together. The UI may use the newest valid revision while exposing that late results arrived; original metrics remain inspectable. Reject conflicting or mismatched revisions rather than silently replacing evidence.

Run-level status must include retrospective lanes. Distinguish not submitted, awaiting remote result, remote completed, failed, invalid output and cleanup pending. The existing smoke run must no longer appear wholly complete merely because its Jev/Codex calls succeeded.

Measure successful completion turnaround separately from elapsed waiting or timeout duration. A timed-out wait is not a successful latency sample. Late collection gives an observed upper bound on turnaround; use server timestamps only when their meaning supports a more precise measure. Preserve raw usage, unknown dollar costs and shared-selector cost attribution. Retrospective findings never earn early-detection credit.

Replay continues to display one selected pipeline with event-level flags. Compare keeps the five primary metrics with coverage and contract-version context. Do not compare the old single-finding Signals contract as if it had exhaustive multi-policy output. Update Architecture to show two slots and asynchronous collection; GET viewing stays network-read-only and never triggers collection or dispatch.

## Verification and rollout

Use fake transport and clocks to prove: two uploads occur before either completes; a third waits; identical unions stay independent; a delayed first job does not block the second; crashes do not duplicate submissions; externally changed peers block unsafe work; separate run databases cannot share a live slot; late completion is collected without any new upload or classifier call; and malformed array members remain visible alongside valid findings.

Verify multiple violations across different policies and multiple events for one policy, empty completed output versus pending output, failed cleanup, unknown usage, append-only revision integrity, successful versus timeout latency, v2 compatibility, and unchanged original v3 request hashes and saved artifacts. Run the full Python and UI tests and independent review.

After offline acceptance, a separately approved live probe verifies the encoded-array format and two-slot behavior. A second dedicated paused Signal must be supplied before that two-slot probe; do not create or borrow an unrelated Signal implicitly.

## Alternatives

Keeping one slot avoids pool management but retains serial throughput. A fixed generic Signal reading policies from trace metadata could avoid reconfiguration entirely, but changes the policy trust boundary and needs its own capability probe. The two-slot pool retains policies in the Signal prompt and is the chosen extension.

## References

- [Laminar Signals guide](https://laminar.sh/docs/guides/signals): one emitted event per trace and scalar fields.
- [Signal update API](https://laminar.sh/docs/api-reference/signals/update-a-signal): server-managed configuration versions and trigger fields.

Laminar backend concurrency and latency guarantees remain unspecified; overlapping submission does not guarantee faster individual analyses.
