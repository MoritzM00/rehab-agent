# Derive plan state from activation history

Accepted for [#55](https://github.com/MoritzM00/rehab-agent/issues/55).

An unavailable verifier must leave both the current prescription and its version number unchanged. Adding pending rows to `plans` would require every overview, history, count and verifier query to filter them out. Updating status fields on immutable drafts would also weaken the audit trail.

Keep drafts and attempts separate. A successful activation inserts a plan version and links its ID to one passing attempt in the same transaction. SQLite enforces one activation per draft. The highest version per condition is active and earlier versions are superseded. Views derive these labels so two competing state fields cannot drift apart.

Legacy plans retain their ordering and unknown audit status. We cannot infer a link from matching content alone. Retries identify a pending draft explicitly so an intentional new revision can reuse the same text.

## Snapshot activation (#56)

Rendering a second time during activation makes a successful review depend on the renderer and repeats work under the write lock. Use the immutable draft for all persisted content. Refresh only the patient, card and evidence inputs needed to check the original digest. Check for an existing activation inside the transaction first because the winning save itself changes the patient snapshot. This lets a concurrent retry recover the original version without allocating another one.
