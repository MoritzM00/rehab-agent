# Structured plans and revisions

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · [Planned work](https://github.com/MoritzM00/rehab-agent/milestone/5)

storage/repos/plan_render.py validates phase names and card slugs but the prescription is a string. This limits validation, version comparisons and workload calculations. Keep save_rehab_plan and the deterministic Markdown renderer as the public entry points.

## Versioned input

An illustrative data fixture for a timed exercise follows. Values are synthetic.

~~~json
{"schema_version":2,"phase_id":"p1","goal":"Milestone A","entry":["baseline_recorded"],"exit":["goal_reviewed"],"review_date":null,"exercises":[{"id":"e1","exercise_slug":"sample","dose":{"mode":"timed","sets":2,"hold_seconds":15,"rest_seconds":30,"sessions_per_week":2},"constraint_ids":["c1"],"claim_ids":["k1"]}]}
~~~

Use a discriminated dose type for repetitions, holds, duration or distance. Include load with units, tempo, frequency, effort and symptom limits when relevant. Represent range constraints, stop rules, alternatives, clinician clearance, functional outcomes and hold or regression criteria explicitly. Keep free-text notes and card overrides.

~~~python
def validate_plan(plan: PlanV2, context: VerificationContext) -> list[Finding]: ...
def diff_plans(previous: PlanV2, proposed: PlanV2) -> list[PlanChange]: ...
~~~

## Implementation sequence

1. Extend phases_json with a schema version and stable IDs. Support legacy arrays and Markdown in all readers, including parse_plan_phases. Preserve original text and flag unknown dose fields. Round-trip before enabling new writes.
2. Validate positive quantities, compatible units, modality fields, resolved references, duplicate prescriptions and equipment. Ask for missing constraints. Render only validated values and feed the same snapshot to [verification](01-verification.md).
3. Store phase criteria with evidence or observation references, assessment dates and explicit clearance requirements. Return met, unmet or unknown. Elapsed time alone cannot satisfy a criterion.
4. Record added, removed, retained and changed prescriptions by stable ID with before/after values and rationale linked to check-ins and evidence. Keep prior versions readable.
5. Compose active plans and existing training into one weekly schedule. Track available days, session length, equipment, duplicate movements, overlapping demands and unresolved conflicts. Keep unlike units separate. Require review before combining prescriptions.

**Acceptance** — Legacy records render identically. Invalid units and missing required fields fail before inference. Reordering exercises produces no dose changes. An incompatible schedule reports the conflict. Include mixed-format database and cross-condition fixtures.

**Open decision** — Define the smallest set of modalities needed from real usage before expanding the schema.

## Delivery issues

| Issue | Prerequisites |
| --- | --- |
| [#99 Read versioned plan phases and preserve legacy prescriptions](https://github.com/MoritzM00/rehab-agent/issues/99) | Ready |
| [#100 Validate and save typed prescriptions against one verified snapshot](https://github.com/MoritzM00/rehab-agent/issues/100) | [#99](https://github.com/MoritzM00/rehab-agent/issues/99) |
| [#101 Model phase goals, review criteria and clinician clearance](https://github.com/MoritzM00/rehab-agent/issues/101) | [#100](https://github.com/MoritzM00/rehab-agent/issues/100) |
| [#102 Compare plan revisions by stable prescription ID](https://github.com/MoritzM00/rehab-agent/issues/102) | [#100](https://github.com/MoritzM00/rehab-agent/issues/100) |
| [#103 Protect exercise variants against batch mix-ups and concurrent edits](https://github.com/MoritzM00/rehab-agent/issues/103) | Ready |
| [#104 Link exercise alternatives and validate them against plan constraints](https://github.com/MoritzM00/rehab-agent/issues/104) | [#100](https://github.com/MoritzM00/rehab-agent/issues/100), [#103](https://github.com/MoritzM00/rehab-agent/issues/103) |
| [#105 Review a combined weekly schedule across active plans](https://github.com/MoritzM00/rehab-agent/issues/105) | [#100](https://github.com/MoritzM00/rehab-agent/issues/100) |
