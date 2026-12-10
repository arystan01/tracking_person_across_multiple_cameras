# Migration and release rollback

1. Pause Main, Scheduler and workers. Record the running image digests, immutable Site Config/params pins and database revision. Take a verified database backup and an independent copy of the shared artifact root with writers paused.
2. Deploy migrations with application writers stopped or in the documented compatible version range.
3. Check Alembic revision, readiness, queue claims and a Controls read/write smoke test.
4. For an application rollback, prefer the current data and a prior binary already verified against the current schema. Keep the current database and worker state authoritative throughout the rehearsal.
5. For a database rollback, stop all writers again and restore into an empty PostgreSQL database with a distinct name and a separate artifact root. Reconcile to the current checkpoint before considering a cutover. With both copies offline, verify them as described in [Backup and restore rehearsal](backup-restore.md).
6. A failed preflight means serving the restored copy could revert durable state, such as a completed case deletion or revoked access. Keep it isolated. If no compatible schema path can preserve current data, fix forward. Use `downgrade` only for a revision with a documented and tested data-preserving path.
7. Check migration and previous-image compatibility on the isolated copy, including worker databases and pending tasks. Recheck readiness and Controls authorization before reopening browser access. Record cutover and rollback timings with the service image digests.
