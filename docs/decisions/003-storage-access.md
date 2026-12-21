# Group database operations by domain

Proposed for [#89](https://github.com/MoritzM00/rehab-agent/issues/89).

RehabDatabase owns connection setup, transaction handling, migrations and file permissions. Its public methods grew with every feature. New callers use `db.clinical`, `db.plans`, `db.exercises` and `db.papers` for operations in those domains. Existing methods retain their signatures and delegate to these accessors so callers can migrate independently. Explicit forwarding keeps class methods available to callers and type checkers. It costs some repeated signatures for the existing API.

To add a new operation, put the SQL in the appropriate `storage/repos` module and expose it once through the corresponding `storage/access` class. For example, `db.plans.get_latest(condition_id)` opens a connection and calls `get_latest_plan_in_conn`. Use `_connect(immediate=True)` for writes. For a consistent multi-query read, start a read transaction as in `db.clinical.get_patient_snapshot`.

Giving application code direct access to repository functions would expose transaction management to every caller. Instead, a workflow that needs one atomic transaction should call the repository functions with the same connection inside storage. Calling several accessors would open separate transactions. Verified activation remains in AuditHistory as described in [ADR 001](001-plan-lifecycle.md).
