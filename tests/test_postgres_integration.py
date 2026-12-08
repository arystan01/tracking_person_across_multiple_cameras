from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from javes_contracts import PerceptionProbeJob, ProbeRequest
from javes_main.adapters.artifacts import InMemoryArtifactStore, InMemoryLiveFeedStore
from javes_main.adapters.remote_only import RemoteWorkerOnlyPort
from javes_main.adapters.site_config import InMemorySiteConfig
from javes_main.adapters.system import FixedClock
from javes_main.domain import JobRecord, JobState, OutboxRecord
from javes_main.persistence.migrate import downgrade_database, upgrade_database
from javes_main.persistence.backup import backup_database, restore_database
from javes_main.persistence.sqlalchemy import JobRow, SqlAlchemyRepository
from javes_routing.core.params import RoutingParams
from tests.support.main_system import assemble_system
from tests.test_persistence import assert_fifo_probe_priority, case_record


DATABASE_URL = os.environ.get("JAVES_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="JAVES_TEST_POSTGRES_URL is not set")


def test_postgres_migration_contention_lease_recovery_and_restore(tmp_path) -> None:
    assert DATABASE_URL is not None
    downgrade_database(DATABASE_URL, "base")
    upgrade_database(DATABASE_URL, "head")

    first = SqlAlchemyRepository.from_url(DATABASE_URL, pool_pre_ping=True)
    second = SqlAlchemyRepository.from_url(DATABASE_URL, pool_pre_ping=True)
    now = datetime.now(timezone.utc)
    for index in range(20):
        first.add_outbox(
            OutboxRecord(
                message_id=f"message-{index:02d}",
                case_id="case-contention",
                topic="RETENTION_COMMAND",
                dedupe_key=f"dedupe-{index:02d}",
                payload={"index": index},
                available_at=now,
                created_at=now,
                updated_at=now,
            )
        )

    def claim(repository, worker):
        return repository.claim_outbox(
            worker_id=worker,
            now=now,
            lease_expires_at=now + timedelta(seconds=5),
            limit=20,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = list(pool.map(lambda args: claim(*args), [(first, "one"), (second, "two")]))
    identifiers = [item.message_id for batch in batches for item in batch]
    assert len(identifiers) == 20
    assert len(set(identifiers)) == 20

    reclaimed = first.reclaim_expired_outbox(now=now + timedelta(seconds=6))
    assert {item.message_id for item in reclaimed} == set(identifiers)
    claimed_again = second.claim_outbox(
        worker_id="recovery",
        now=now + timedelta(seconds=6),
        lease_expires_at=now + timedelta(seconds=12),
        limit=20,
    )
    assert {item.message_id for item in claimed_again} == set(identifiers)

    backup = backup_database(DATABASE_URL, tmp_path / "postgres.dump")
    first.engine.dispose()
    second.engine.dispose()
    downgrade_database(DATABASE_URL, "base")
    restore_database(DATABASE_URL, backup)
    restored = SqlAlchemyRepository.from_url(DATABASE_URL, pool_pre_ping=True)
    assert {item.message_id for item in restored.list_outbox()} == set(identifiers)
    restored.engine.dispose()

    downgrade_database(DATABASE_URL, "base")
    upgrade_database(DATABASE_URL, "head")


def test_postgres_claims_highest_probe_priority_within_fifo_batch() -> None:
    assert DATABASE_URL is not None
    upgrade_database(DATABASE_URL, "head")
    repository = SqlAlchemyRepository.from_url(DATABASE_URL, pool_pre_ping=True)
    try:
        assert_fifo_probe_priority(repository)
    finally:
        with repository.engine.begin() as connection:
            connection.execute(delete(JobRow).where(JobRow.case_id == "case-priority-check"))
        repository.engine.dispose()


def test_postgres_schedulers_publish_one_terminal_receipt_per_probe() -> None:
    assert DATABASE_URL is not None
    upgrade_database(DATABASE_URL, "head")
    repositories = [SqlAlchemyRepository.from_url(DATABASE_URL) for _ in range(2)]
    case = case_record()
    case_id = case.request.case_id
    now = case.created_at + timedelta(seconds=120)
    store = InMemoryArtifactStore()
    live = InMemoryLiveFeedStore()
    sites = InMemorySiteConfig(RoutingParams())
    remote = RemoteWorkerOnlyPort("test")
    apps = [
        assemble_system(
            repository=repository, artifacts=store, live_feed=live, sites=sites,
            perception=remote, clip=remote, retention=remote, clock=FixedClock(now),
        )
        for repository in repositories
    ]
    first = repositories[0]
    first.add(case)
    for kind, state in [("deadline", JobState.PENDING), ("lease", JobState.LEASED)]:
        leased = state == JobState.LEASED
        first.add_job(JobRecord(
            job_id=kind, case_id=case_id, state=state,
            attempt=int(leased), max_attempts=1, dedupe_key=kind,
            lease_owner="old-worker" if leased else None,
            lease_expires_at=now - timedelta(seconds=1) if leased else None,
            created_at=case.created_at, updated_at=case.created_at,
            payload=PerceptionProbeJob(
                job_id=kind, case_id=case_id, target_gallery_ref="gallery",
                deadline=now + timedelta(seconds=20 if leased else -1),
                probe=ProbeRequest(
                    probe_id=kind, camera="A", t_from=case.created_at,
                    t_to=case.created_at + timedelta(seconds=20),
                ),
            ),
        ))

    def recover(app):
        app.manager.recover_expired_probe_leases()
        return app.manager.expire_due_probe_jobs(case_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sum(pool.map(recover, apps)) == 1
        receipts = first.list_probe_results(case_id)
        assert len(receipts) == 2
        assert {receipt.result.probe_id: receipt.result.status for receipt in receipts} == {
            "deadline": "TIMEOUT", "lease": "UNAVAILABLE",
        }
        assert len(first.list_routing_triggers(case_id=case_id)) == 2
    finally:
        for repository in repositories:
            repository.engine.dispose()
