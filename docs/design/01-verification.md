# Verification and reliable plan saves

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Implemented through #57

The save tool records each verification attempt and only activates a reviewed draft after a passing audit and a fresh input comparison. Issues #55 and #56 implement the lifecycle, frozen snapshot activation and concurrent replay.

## Equipment clarification before verification

For structured plans with missing equipment, `save_rehab_plan` returns `status=needs_clarification`, `reason=missing_equipment`, `next_action=ask_patient`, the full `missing_equipment` list, `condition_id` and `clarification_id`. No verifier call, audit or plan activation occurs. The previous plan stays current.

Ask about all missing items together and record only confirmed equipment with `save_condition`. Resume with just `condition_id` and `clarification_id`. The tool reloads the original inputs, checks current cards, citations and constraints, and sends the proposal through normal verification. Partial answers return the remaining items. An audit retry with missing equipment fails as stale and leaves any outstanding clarification intact. If the patient lacks an item, submit a revised plan instead. See the [retention and replay rules](../decisions/001-plan-lifecycle.md#equipment-confirmation-before-audit).

## Context and contract

Implemented in get_patient_snapshot and the verifier prompt builder. A deferred read transaction loads the relevant PatientSnapshotItem records before inference. The prompt includes each latest plan ID, version and rendered actions (including legacy text), plus check-in IDs and timestamps. General overview reads remain lean.

Build VerificationContext in one read transaction using storage/repos/clinical.py. Include the target even if resolved, all other active or monitored conditions, equipment, restrictions, onset notes, three newest check-ins per condition, current prescriptions and prior plan IDs. Include completion summaries and free text as untrusted data. Sort ties by ID. Exclude unrelated history and keep the overview API lean.

~~~python
def prepare_audit(condition_id: int, draft: PreparedPlan) -> VerificationContext: ...
def verify(context: VerificationContext) -> PlanVerificationResult: ...
def activate(draft_id: int, audit_id: int) -> PlanRecord: ...
~~~

The verifier returns a zero-based tool input path in each finding. For example, a rejection can target a single prescription.

~~~json
{"status":"fail","critical_violations":[{"category":"cross_condition_conflict","section_id":"phases.0.exercises.1.prescription","exercise_or_section":"Phase A","detail":"Conflicts with the recorded restriction."}],"warnings":[]}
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

The main agent proposes edits after a rejection with `next_action=repair`. It submits the full plan again without a retry ID. The tool compares normalized fields, explicit citations and caller-supplied action text with the last rejected input. A whole exercise reference such as `phases.0.exercises.1` permits replacing that slot. Field references permit only the named changes. Phase and exercise counts stay fixed. Freeform actions or supplemental notes use `action_plan_md`.

Each request has two repair attempts across all conditions, including invalid edits. Valid changes get a new immutable draft and a fresh audit. A malformed audit can retry once. An unchanged pending retry uses its draft ID and consumes no additional repair. If its inputs become stale, a fresh submission without the ID uses a remaining repair and must still satisfy the original edit boundaries. Cancellation stops saves for the request. Missing or contradictory patient information (`missing_information`), unrecognized or absent targets, a repeated conflict category on the same exercise or prose section, or an exhausted budget return `next_action=ask_for_clarification` on rejection. Never infer clearance.

**Acceptance** — A stale or rejected draft cannot replace a current version. Two retries create one version. A note-only change invalidates the audit. A first-plan outage yields no active plan. Exercise these cases through save_rehab_plan and the normal read paths.

**Open decision** — Set a retention period for abandoned drafts before automatic cleanup.
