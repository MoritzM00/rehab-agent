# Derive plan state from activation history

Accepted for [#55](https://github.com/MoritzM00/rehab-agent/issues/55).

An unavailable verifier must leave both the current prescription and its version number unchanged. Adding pending rows to `plans` would require every overview, history, count and verifier query to filter them out. Updating status fields on immutable drafts would also weaken the audit trail.

Keep drafts and attempts separate. A successful activation inserts a plan version and links its ID to one passing attempt in the same transaction. SQLite enforces one activation per draft. The highest version per condition is active and earlier versions are superseded. Views derive these labels so two competing state fields cannot drift apart.

Legacy plans retain their ordering and unknown audit status. We cannot infer a link from matching content alone. Retries identify a pending draft explicitly so an intentional new revision can reuse the same text.

## Snapshot activation (#56)

Rendering a second time during activation makes a successful review depend on the renderer and repeats work under the write lock. Use the immutable draft for all persisted content. Refresh only the patient, card and evidence inputs needed to check the original digest. Check for an existing activation inside the transaction first because the winning save itself changes the patient snapshot. This lets a concurrent retry recover the original version without allocating another one.

## Request-scoped repairs (#57)

Keep revision proposals in the main agent, which already has the original inputs and exercise tools. A separate generator would need another copy of that context. The save tool enforces the edit boundaries and shared budget independently of the prompt. A Strands invocation hook clears the in-memory state between requests. A lock serializes saves within that agent so concurrent tool calls see the last rejection and remaining attempts. Direct callers without a hook use one tool set per request.

Fixed positions identify sections within a repair sequence. This avoids assigning permanent IDs before the prescription schema is settled. Reordering or changing the number of exercises requires a new request.

## Submission boundary (#88)

`application.plans.save.submit_plan` owns the request lock, revision checks, verification and activation. Direct callers pass a single `PlanRepairs` instance for the entire request, including retries. The memory tool supplies that state and formats the result as compact JSON. This keeps other interfaces from having to build a Strands tool or parse its receipt to use the same safeguards. Storage continues to enforce freshness inside the activation transaction.

## Equipment confirmation before audit

Keep one unverified proposal per condition in `plan_clarifications`. Conversation compaction can discard large tool inputs, and a pending audit requires identical patient context. Confirming equipment changes that context. Storing the caller's inputs separately lets the Coach resume after a restart without creating an audit or exposing an inactive plan in history.

A fresh clarification replaces the previous one for that condition. A plan insert clears it in the same transaction, and deleting the condition cascades to it. Partial answers retain the token. Once preview and revision checks succeed, a conditional delete claims the token before inference so competing resumes cannot both start verification. After that point, the usual verification lifecycle applies, including the separate pending receipt for an outage. A crash after claiming and before freezing requires a fresh submission.
