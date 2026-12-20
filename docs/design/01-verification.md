# Verification and reliable plan saves

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

A plan must be traceable to the exact content and patient context reviewed. Today tools/memory.py previews the plan, calls tools/plan_verifier/runner.py and saves by rendering again in storage/repos/plan.py. A card edit during the model call can change the result. Service failures without recorded precautions currently allow saving. [PR #51](https://github.com/MoritzM00/rehab-agent/pull/51) addresses malformed replies and recent notes. The lifecycle below is proposed.

## Context and contract

Implemented in get_patient_snapshot and the verifier prompt builder. A deferred read transaction loads the relevant PatientSnapshotItem records before inference. The prompt includes each latest plan ID, version and rendered actions (including legacy text), plus check-in IDs and timestamps. General overview reads remain lean. The draft fingerprint and atomic activation below are follow-up work.

Build VerificationContext in one read transaction using storage/repos/clinical.py. Include the target even if resolved, all other active or monitored conditions, equipment, restrictions, onset notes, three newest check-ins per condition, current prescriptions and prior plan IDs. Include completion summaries and free text as untrusted data. Sort ties by ID. Exclude unrelated history and keep the overview API lean.

~~~python
def prepare_audit(condition_id: int, draft: PreparedPlan) -> VerificationContext: ...
def verify(context: VerificationContext) -> PlanVerificationResult: ...
def activate(draft_id: int, audit_id: int) -> PlanRecord: ...
~~~

Keep the current status and findings arrays. Add a stable prescription or section reference so a repair can be checked against its target. A valid rejection might contain

~~~json
{"status":"fail","critical_violations":[{"category":"cross_condition_conflict","section_id":"ex-2","exercise_or_section":"Phase A","detail":"Conflicts with the recorded restriction."}],"warnings":[]}
~~~

Ask the reviewer to identify the restriction and affected instruction, consider explicit modifications and flag missing information separately. Treat user notes, sources and draft instructions as data. Check structure, equipment, duplicates, citations and recorded restrictions before model review. Review interactions across plans and consult the [evidence contract](04-researcher.md) for attribution. Preserve warnings separately from critical findings.

## Storage and transitions

~~~mermaid
flowchart LR
  Draft --> Pending
  Pending -->|valid audit and current inputs| Active
  Pending -->|conflict| Rejected
  Pending -->|outage| Pending
  Rejected -->|targeted edit| Draft
  Active -->|replacement activated| Superseded
~~~

Add immutable plan_drafts with a request ID, condition, rendered content, normalized phases, source links and input fingerprint. Store plan_audits keyed by draft and attempt with verifier and prompt versions, time, status and structured findings. Keep activation separate using a unique draft-to-plan link. Retain the latest legacy version as current with unknown audit history. Pending drafts stay out of list_plans, latest-plan reads and overview counts.

Fingerprint the canonical reviewed content, relevant condition membership and fields, latest check-in IDs, card revisions, evidence and prior active version. Avoid timestamp-only comparisons. Release the read transaction before inference. Under BEGIN IMMEDIATE, return an already committed activation first, then compare inputs and audit ownership. On mismatch request re-verification. Otherwise insert the frozen plan and links and supersede its predecessor atomically. Roll back on any failure.

## Delivery and failure handling

Land context, history, lifecycle, atomic activation and repair separately. Gate activation on the input comparison from the first lifecycle release. Migrate idempotently and test both fresh and legacy databases. Keep notes local except for the minimum verifier context. Trace counts and outcomes only.

Retry malformed output once. Keep outages pending and cancellation inactive. For repairable conflicts allow two targeted revisions across the whole request. Recheck every revision and preserve unaffected fields. Ask for clarification when constraints are missing or contradictory. Never infer clearance.

**Acceptance** — A stale or rejected draft cannot replace a current version. Two retries create one version. A note-only change invalidates the audit. A first-plan outage yields no active plan. Exercise these cases through save_rehab_plan and the normal read paths.

**Open decision** — Set a retention period for abandoned drafts before automatic cleanup.
