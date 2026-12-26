# Structured plans and revisions

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · [Planned work](https://github.com/MoritzM00/rehab-agent/milestone/5)

Use `save_rehab_plan` for verified prescriptions. The deterministic Markdown renderer supports structured doses and historical text.

## Versioned input

An illustrative data fixture for a timed exercise follows. Values are synthetic.

~~~json
{"schema_version":2,"phase_id":"p1","name":"Start","goal":"Milestone A","exercises":[{"id":"e1","exercise_slug":"sample","dose":{"mode":"timed","sets":2,"hold_seconds":15,"rest_seconds":30,"sessions_per_week":2}}]}
~~~

Use a discriminated dose type for repetitions, holds, duration or distance. Include load with units, tempo, frequency, effort and symptom limits when relevant. Represent range constraints, stop rules, alternatives, clinician clearance, functional outcomes and hold or regression criteria explicitly. Keep free-text notes and card overrides.

~~~python
def validate_plan(plan: PlanV2, context: VerificationContext) -> list[Finding]: ...
def diff_plans(previous: PlanRecord, proposed: PlanRecord) -> PlanComparison: ...
~~~

## Implementation sequence

1. Extend phases_json with a schema version and stable IDs. Support legacy arrays and Markdown in all readers, including parse_plan_phases. Preserve original text and flag unknown dose fields. Round-trip before enabling new writes.
2. Validate positive quantities, compatible units, modality fields, resolved references, duplicate prescriptions and equipment. Ask for missing constraints. Render only validated values and feed the same snapshot to [verification](01-verification.md).
3. Store phase criteria with evidence or observation references, assessment dates and explicit clearance requirements. Return met, unmet or unknown. Elapsed time alone cannot satisfy a criterion.
4. Record added, removed, retained and changed prescriptions by stable ID with before/after values and rationale linked to check-ins and evidence. Keep prior versions readable.
5. Compose active plans and existing training into one weekly schedule. Track available days, session length, equipment, duplicate movements, overlapping demands and unresolved conflicts. Keep unlike units separate. Require review before combining prescriptions.

**Acceptance** — Legacy records render identically. Invalid units and missing required fields fail before inference. Reordering exercises produces no dose changes. An incompatible schedule reports the conflict. Include mixed-format database and cross-condition fixtures.

## Reading stored plans

[The phase reader](../../src/rehab_agent/storage/repos/phases.py) recognizes version 2 per phase within the existing JSON array. Phase IDs and prescription IDs are unique within their respective sets across one plan. Two prescriptions may use the same card. The initial dose modes are `reps` for repeated movements and `timed` for holds, covering the [scripted Coach](../../evals/coach/scripts.py) and [isometric plan](../../tests/web/test_rehab.py) examples. Distance and continuous duration need separate use cases.

The reader keeps unfamiliar dose fields and modes and reports them through `phase_warnings` on affected plans. It skips malformed entries and unknown phase versions with warnings. Consumers should check these warnings before comparing prescriptions or computing workload. Markdown and unversioned arrays retain their original presentation without inferred quantities or IDs. Reading never rewrites storage. Frozen verification drafts continue to use their exact JSON for fingerprint checks.

## Saving typed prescriptions

All phases in a new v2 submission require a name and a stable phase ID. Keep prescription IDs across edits. Each dose requires positive integer sets and sessions_per_week plus exactly one mode-specific quantity, reps or hold_seconds. Optional fields include rest_seconds, a positive load paired with kg or lb in load_unit, and text for tempo, effort and symptom_limit. Omit the generated prescription when editing. Keep personal notes and overrides separate.

Supply additional equipment as a list. Card requirements still apply. Before verification, compare comma- or semicolon-separated labels with the target condition and ask about all missing items across phases together. [Resume the proposal](01-verification.md#equipment-clarification-before-verification) with its clarification ID after confirmation. Optional constraint_ids refer to recorded `precautions:<condition_id>` within the verifier context. Optional claim_ids must match canonical citations attached to the verified plan. The field map exposes dose for repairs. Activation copies the original frozen draft under the existing freshness checks. Direct unverified saves are limited to legacy formats.

`save_condition` appends confirmed equipment on update and preserves earlier entries. For a confirmed removal or correction, pass `replace_equipment=true` with the full remaining list (empty to clear). Plan validation, alternatives and weekly previews recognize singular and plural resistance band labels. A heavy resistance band satisfies a generic resistance band requirement. A generic band does not establish heavy resistance. Other labels still require an exact match after case and whitespace normalization.

## Phase criteria

A version 2 phase may include a review date and a list of criteria. Keep the descriptive goal in `goal`. Use a criterion of kind `goal` for a measurable outcome. Other kinds are `entry`, `exit`, `hold`, `regression` and `stop`.

~~~json
{"review_date":"2026-03-01","criteria":[{"id":"outcome","kind":"exit","description":"Recorded outcome reviewed","reference_ids":["checkin:1","precautions:1"],"requires_clearance":true}]}
~~~

Each criterion needs a unique ID within the phase and at least one reference. Use a check-in belonging to the target condition, an applicable precaution or a verified plan citation. References explain the criterion. They cannot establish that it has been met.

[Evaluation](../../src/rehab_agent/application/plans/criteria.py) accepts dated observations scoped by the caller to one plan version and returns each criterion’s status, supporting observations, missing information and the original restrictions. Supply separate, explicit clinician clearance when required. Conflicting reports or missing observations yield `unknown`. A review date only schedules reassessment. Hold, regression and stop rules describe protective triggers. Their status depends on the assessment alone. Any required clearance applies to resuming activity and cannot suppress a recorded trigger. No finding advances a phase or overrides restrictions.

## Comparing revisions

Use `compare_plan_versions(condition_id, previous_version, proposed_version)` or `db.plans.compare_versions` for two saved versions of one condition. The [comparison](../../src/rehab_agent/storage/repos/revisions.py) orders results by prescription ID and returns both snapshots. Each result is retained, changed, added or removed. The separate `dose_changed` flag compares typed doses directly, including units and frequency. It is null for additions and removals.

Preserve each ID on edits, even when two prescriptions share a card. Individual prescriptions can include a `rationale` and `checkin_ids` from the same condition alongside existing `constraint_ids` and `claim_ids`. The comparison preserves recorded links without reconstructing reasons from current patient records. If either plan lacks stable attribution or has a reader warning, the result explains why comparison is unavailable. Neither version changes.

## Weekly review

`preview_weekly_schedule` checks a proposed week against one snapshot of active plans for non-resolved conditions. Use one booking per exercise occurrence with the current plan ID, confirmed phase ID and prescription ID. Include existing training separately. A window uses a weekday such as `mon` and start and end minutes after midnight. Equipment is specific to each availability window.

The preview reports source versions, missing sessions, duplicate movement slugs, same-day body area overlaps, incompatible windows and equipment conflicts. Holds and rests set lower bounds on time. The tool leaves rep duration unknown and keeps unlike doses separate. Missing training doses and unreadable or legacy prescriptions remain unknown. The caller reviews the proposal with the user. No schedule is activated and any prescription edit still requires the normal verification path.

## Delivery issues

| Issue | Prerequisites |
| --- | --- |
| [#99 Read versioned plan phases and preserve legacy prescriptions](https://github.com/MoritzM00/rehab-agent/issues/99) | Implemented |
| [#100 Validate and save typed prescriptions against one verified snapshot](https://github.com/MoritzM00/rehab-agent/issues/100) | Implemented |
| [#101 Model phase goals, review criteria and clinician clearance](https://github.com/MoritzM00/rehab-agent/issues/101) | Implemented |
| [#102 Compare plan revisions by stable prescription ID](https://github.com/MoritzM00/rehab-agent/issues/102) | Implemented |
| [#103 Protect exercise variants against batch mix-ups and concurrent edits](https://github.com/MoritzM00/rehab-agent/issues/103) | Implemented |
| [#104 Link exercise alternatives and validate them against plan constraints](https://github.com/MoritzM00/rehab-agent/issues/104) | [Implemented](02-exercise-curator.md#directed-alternatives) |
| [#105 Review a combined weekly schedule across active plans](https://github.com/MoritzM00/rehab-agent/issues/105) | Implemented |
