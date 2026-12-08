# Backup and restore rehearsal

1. Create an encrypted destination outside the shared artifact mount. Run `javes-main-backup backup PATH` with `JAVES_DATABASE_URL` supplied by the secret manager.
2. Copy the backup and adjacent `.manifest.json`; verify restricted permissions and off-host retention.
3. Restore only into an isolated database first: `javes-main-backup restore PATH`.
4. Run `javes-main-migrate current`, `/health/ready`, case/audit counts and one read-only Controls query.
5. For a planned rollback, pause all writers, including workers, and keep the authoritative database and filesystem intact. Take a final consistent checkpoint. Use an independent copy of the shared artifact root and an isolated restored database with a distinct name. Use existing policy for independent worker state and the immutable site/params registry.
6. Verify the restored copy with both data sources offline. Inject the two database URLs from the secret manager as `JAVES_DATABASE_URL` (restored) and `JAVES_AUTHORITATIVE_DATABASE_URL` (current).

   ```sh
   javes-main-backup rollback-preflight /private/reports/rollback.json \
      --restored-artifact-root /private/restored-artifacts \
      --authoritative-artifact-root /private/current-artifacts
   ```

   Exit `1` identifies differing tables or artifact checksums. Keep the copy isolated. Use a fresh matching checkpoint or reconcile to the authoritative data and repeat the comparison. The preflight verifies the Main table contents and shared files. Check database permissions, independent worker state, immutable site/params pins and previous-image compatibility separately before cutover.
7. If the authoritative checkpoint is lost, retain the backup offline until later deletions, holds and access changes can be reconciled from an independent record. Verify permissions, current schema and readiness, then start one scheduler before scaling out.
8. RPO is 24 hours and RTO is 4 hours for the NVIDIA deployment. Record measured values after every rehearsal.
