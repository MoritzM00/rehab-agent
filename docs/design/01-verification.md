# Verification and reliable plan saves

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

The save tool records each verification attempt and only activates a reviewed draft after a passing audit and a fresh input comparison. Issues #55 and #56 implement the lifecycle, frozen snapshot activation and concurrent replay.

## Context and contract

Implemented in get_patient_snapshot and the verifier prompt builder. A deferred read transaction loads the relevant PatientSnapshotItem records before inference. The prompt includes each latest plan ID, version and rendered actions (including legacy text), plus check-in IDs and timestamps. General overview reads remain lean.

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

Schema v10 stores one immutable `plan_drafts` row per verification request with rendered Markdown, normalized phases, citations and source keys. Its SHA-256 fingerprint covers canonical JSON of the prepared plan (including cards and evidence) and patient snapshot (including recent notes and prior versions). The snapshot itself stays out of the history tables.

Each `plan_audits` row records a numbered attempt, model, verifier and prompt versions, time, outcome and separate redacted critical findings and warnings. An invalid first reply and its retry have distinct rows. Cancellation and service failures never confer a pass. Identical writes are idempotent and conflicting replays fail. Clinical reset cascades through both tables. Traces omit raw replies, prompts and provider errors.

Schema v11 adds [activation history](../decisions/001-plan-lifecycle.md). The `plan_versions` view labels each condition’s newest version active and its older versions superseded. Each activation links one version to the passing attempt. Legacy and unlinked versions retain `audit_status: unknown`. Drafts stay outside plan reads and counts.

The `draft_states` view derives state from the latest attempt and any activation. A provider outage returns `pending` and a `draft_id` regardless of precautions. Retry with identical inputs and `retry_draft_id` to append attempts. A completed retry returns `already_activated` with the original plan ID and current state. Changed inputs and rejected drafts require a new submission. Cancellation and repeated malformed responses still return errors.

The tool releases read locks before inference. Under `BEGIN IMMEDIATE`, a replay of the same draft and attempt returns the linked version, even if a newer plan has superseded it. Otherwise activation requires the latest attempt to have passed. It reads Markdown, normalized phases, citations and source keys from the immutable draft. It reloads cards by canonical slug, resolves explicit and inline references against the current caches and reads the current patient snapshot. A fingerprint mismatch requires a new submission and fresh verification. The version, source links and activation commit together.

## Delivery and failure handling

Land context, history, lifecycle, atomic activation and repair separately. Gate activation on the input comparison from the first lifecycle release. Migrate idempotently and test both fresh and legacy databases. Keep notes local except for the minimum verifier context. Trace counts and outcomes only.

Retry malformed output once. Keep outages pending and cancellation inactive. For repairable conflicts allow two targeted revisions across the whole request. Recheck every revision and preserve unaffected fields. Ask for clarification when constraints are missing or contradictory. Never infer clearance.

**Acceptance** — A stale or rejected draft cannot replace a current version. Two retries create one version. A note-only change invalidates the audit. A first-plan outage yields no active plan. Exercise these cases through save_rehab_plan and the normal read paths.

**Open decision** — Set a retention period for abandoned drafts before automatic cleanup.
