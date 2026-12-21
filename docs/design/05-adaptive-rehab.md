# Workout tracking and adaptive follow-up

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · [Planned work](https://github.com/MoritzM00/rehab-agent/milestone/6)

Current check-ins in storage/repos/clinical.py belong to a condition. They capture pain scores, completion text, aggravating factors and notes. Exercise-level attribution requires stable prescription IDs from [structured planning](03-plan-building.md) and verified activation from [verification](01-verification.md).

## Data model

~~~mermaid
flowchart LR
  PlanVersion --> Session
  Session --> ExerciseLog
  ExerciseLog --> FollowUp
  FollowUp --> Proposal
  Proposal --> Verification
  Verification --> Confirmation
  Confirmation --> NewVersion
~~~

Add sessions with occurrence time, original plan version, phase and idempotency key. Reference each exercise log by session and prescription ID. Snapshot planned dose and record actual work, load and units, effort, symptoms, skipped work, obstacles and preferences. Link delayed reports to their originating session. Allow a general check-in without exercise attribution. Preserve historical notes and avoid guessing links for older rows.

~~~json
{"session_id":"s1","plan_version":3,"prescription_id":"e1","completion":"partial","actual_sets":1,"pain_24h":null,"follow_up":"pending"}
~~~

## Delivery sequence

1. Add log_session and record_follow_up alongside log_checkin. Validate timestamps, ownership, score ranges and units. Return existing receipts for duplicate requests. A delayed entry for an older version stays attached to it.
2. Summarize adherence, pain during activity and next-day response across comparable sessions and weeks. Show denominators, missing observations and dose changes. Track whether prior adjustments achieved their stated goals. Missing observations remain unknown.
3. Evaluate explicit phase criteria and restrictions. Report met, unmet and unknown with observation IDs. Ask for missing information or required clinician clearance. Keep interpretation non-diagnostic.
4. Propose a diff with supporting sessions and reasons for holding, progressing or regressing. Include user goals and schedule conflicts. Run all validation and verification before presenting the change.
5. Bind confirmation to the reviewed draft fingerprint. Recheck restrictions and current version before activation. Invalidate outdated proposals and request renewed confirmation after edits. Declining leaves the active plan intact.

~~~python
def assess_phase(plan: PlanV2, sessions: list[Session]) -> PhaseAssessment: ...
def propose_revision(plan: PlanV2, assessment: PhaseAssessment) -> PlanDiff: ...
~~~

**Acceptance** — Test skipped and partial sessions, a late follow-up, missing scores, conflicting trends, clinician restrictions, double submission and a plan changed during confirmation. No proposed adjustment activates without current verification and confirmation.

**Open decision** — Choose observation windows and minimum data requirements per goal. Avoid universal clinical thresholds.

## Delivery issues

| Issue | Prerequisites |
| --- | --- |
| [#106 Log workouts and delayed follow-ups against original prescriptions](https://github.com/MoritzM00/rehab-agent/issues/106) | [#100](https://github.com/MoritzM00/rehab-agent/issues/100) |
| [#107 Summarize adherence and symptom trends with explicit missing data](https://github.com/MoritzM00/rehab-agent/issues/107) | [#106](https://github.com/MoritzM00/rehab-agent/issues/106) |
| [#108 Assess phase readiness using recorded observations and restrictions](https://github.com/MoritzM00/rehab-agent/issues/108) | [#101](https://github.com/MoritzM00/rehab-agent/issues/101), [#107](https://github.com/MoritzM00/rehab-agent/issues/107) |
| [#109 Prepare verified adjustment proposals without activating them](https://github.com/MoritzM00/rehab-agent/issues/109) | [#102](https://github.com/MoritzM00/rehab-agent/issues/102), [#105](https://github.com/MoritzM00/rehab-agent/issues/105), [#108](https://github.com/MoritzM00/rehab-agent/issues/108) |
| [#110 Require confirmation of the current verified adjustment before activation](https://github.com/MoritzM00/rehab-agent/issues/110) | [#109](https://github.com/MoritzM00/rehab-agent/issues/109) |
