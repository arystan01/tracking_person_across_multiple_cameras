from __future__ import annotations

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from javes_contracts import (
    Anchors,
    ArtifactRef,
    Candidate,
    CaseCommandBody,
    CaseWindow,
    CreateCaseBody,
    CreateLegalHoldBody,
    CutClipCommand,
    LastKnown,
    MapPosition,
    ProbeRequest,
    ProbeResult,
    ProbeStatus,
    ReviewDecisionBody,
    Tracklet,
    RevokeDecisionBody,
    ReleaseLegalHoldBody,
)
from javes_main.application import MetricsService
from javes_main.application import ReplayEvidenceIncomplete
from javes_main.application import audit_case_replay_ledger
from javes_main.adapters import (
    FileArtifactStore,
    InMemoryLiveFeedStore,
    InMemorySiteConfig,
)
from javes_main.adapters.system import FixedClock
from javes_main.domain import CaseLifecycle, JobState, OutboxTopic, ProbeResultRecord
from javes_main.persistence import RevisionConflict
from javes_main.persistence.sqlalchemy import SqlAlchemyRepository
from javes_main.scheduler_cli import run_scheduler_once
from javes_contracts import CameraDef, EdgeDef, MapDef, MapFloor, SiteGraph
from javes_routing.core.params import RoutingParams
from tests.support.fake_workers import (
    FakeClipAdapter,
    FakePerceptionAdapter,
    FakeRetentionAdapter,
)
from tests.support.fakes import (
    FakeClipWorker,
    FakeObservation,
    FakePerceptionWorker,
    FakeRetentionWorker,
)
from tests.support.main_system import assemble_system, build_in_memory_system


UTC = timezone.utc
BASE = datetime(2026, 10, 16, 5, 0, tzinfo=UTC)


def graph() -> SiteGraph:
    return SiteGraph(
        site_id="site-1",
        version="v1",
        cameras={
            "A": CameraDef(id="A", zone="west", floor="1F", map_xy=(100, 200)),
            "B": CameraDef(id="B", zone="east", floor="1F", map_xy=(500, 200)),
        },
        edges=[
            EdgeDef(
                id="A-B",
                source="A",
                target="B",
                t_min=10,
                t_typ=20,
                t_max=60,
                map_path=[(100, 200), (300, 200), (500, 200)],
            )
        ],
        map=MapDef(floors=[MapFloor(id="1F", size_px=(800, 500))]),
    )


def create_body() -> CreateCaseBody:
    return CreateCaseBody(
        case_id="case-1",
        operator_id="operator-1",
        target_id="target-1",
        reference_image_ref=ArtifactRef(object_key="cases/case-1/reference.jpg"),
        last_known=LastKnown(camera_id="A", time=BASE),
        window=CaseWindow(start=BASE, end=BASE + timedelta(minutes=5)),
        site_id="site-1",
        site_version="v1",
    )


def system():
    return build_in_memory_system(
        graph=graph(),
        params=RoutingParams(K=4),
        now=BASE + timedelta(seconds=60),
        observations=[
            FakeObservation(
                observation_id="obs-B",
                camera_id="B",
                t_start=BASE + timedelta(seconds=20),
                t_end=BASE + timedelta(seconds=30),
                appearance_score=0.91,
                bbox_first=(10, 10, 20, 40),
                bbox_last=(50, 10, 20, 40),
                clip_ref=ArtifactRef(archive_id="archive-B"),
            )
        ],
    )


@pytest.mark.parametrize("operator_closes", [False, True])
def test_deferred_finite_sighting_gets_a_clip_on_batch_completion(operator_closes: bool) -> None:
    site = graph().model_copy(update={"edges": []})
    site.cameras["A"].overlap_camera_ids = ["B"]
    site.cameras["B"].overlap_camera_ids = ["A"]
    app = build_in_memory_system(graph=site, params=RoutingParams(K=2), now=BASE + timedelta(seconds=10))
    request = create_body().model_copy(update={"window": CaseWindow(start=BASE, end=BASE + timedelta(seconds=5))})
    app.manager.create_case(request, idempotency_key="finite-clip-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    jobs = {job.payload.probe.camera: job for job in app.repository.list_jobs(request.case_id)}
    first, other = jobs["A"], jobs["B"]
    sighting = Tracklet(id="finite-sighting", camera="A", t_in=BASE, t_out=BASE + timedelta(seconds=3),
                        bbox_first=(10, 10, 20, 40), bbox_last=(15, 10, 20, 40),
                        clip_ref=ArtifactRef(archive_id="archive-A").model_dump(exclude_none=True))
    result = ProbeResult(probe_id=first.payload.probe.probe_id, status="DONE", tracklets=[sighting],
                         candidates=[Candidate(id="finite-candidate", tracklet_id=sighting.id, score=0.95)])
    app.manager.submit_probe_result(first.job_id, result)
    app.routing_dispatcher.drain()
    assert app.repository.get(request.case_id).routing_state.deferred_finite_results == [result]
    assert not app.manager.get_view(request.case_id).clips

    if operator_closes:
        app.manager.command(request.case_id, CaseCommandBody(
            command_id="finite-clip-close", action="CLOSE", operator_id=request.operator_id,
            occurred_at=BASE + timedelta(seconds=10),
        ), idempotency_key="finite-clip-close")
    else:
        app.manager.submit_probe_result(other.job_id, ProbeResult(probe_id=other.payload.probe.probe_id, status="DONE"))
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    view = app.manager.get_view(request.case_id)
    clip, = view.clips
    assert clip["camera_id"] == "A" and clip["candidate_id"] == "finite-candidate"
    assert clip["status"] == "READY" and clip["state"] == "HOLD"
    assert not app.repository.get(request.case_id).routing_state.deferred_finite_results


def test_case_manager_end_to_end_with_all_fakes():
    app = system()
    initial = app.manager.create_case(create_body(), idempotency_key="create-1")
    assert initial.lifecycle == CaseLifecycle.PREPARING
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    jobs = app.repository.list_jobs("case-1", states={JobState.PENDING.value})
    assert [job.payload.probe.camera for job in jobs] == ["B"]

    assert app.manager.run_pending_jobs("case-1") == [jobs[0].job_id]
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    view = app.manager.get_view("case-1")
    assert view.best_hypothesis is not None
    assert [visit["camera_id"] for visit in view.best_hypothesis["visits"]] == ["A", "B"]
    assert len(view.rendered_route_maps) == 1
    assert view.rendered_route_maps[0].floor_id == "1F"
    assert view.route_presentation is not None
    assert view.estimate["zones_operator_display"] == "TECHNICAL_ONLY"
    svg = app.manager.get_route_svg("case-1", view.route_revision, "1F")
    assert b'data-role="best-route"' in svg
    assert b'data-role="estimate"' not in svg
    assert len(view.candidates) == 1
    assert len(view.clips) == 1
    assert view.clips[0]["state"] == "HOLD"
    assert view.candidates[0]["camera_id"] == "B"
    assert view.candidates[0]["clip_id"] == view.clips[0]["clip_id"]
    assert view.candidates[0]["review_state"] == "HOLD"

    candidate = view.candidates[0]
    confirmed = app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id="decision-1",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision="CONFIRM",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="decision-1",
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    confirmed = app.manager.get_view("case-1")
    assert confirmed.clips[0]["state"] == "CONFIRMED"
    with pytest.raises(ValueError, match="revoke"):
        app.manager.decide(
            "case-1",
            ReviewDecisionBody(
                decision_id="contradict-confirm",
                candidate_id=candidate["candidate_id"],
                tracklet_id=candidate["tracklet_id"],
                decision="REJECT",
                operator_id="operator-1",
                occurred_at=BASE + timedelta(seconds=72),
            ),
            idempotency_key="contradict-confirm",
        )

    with pytest.raises(ValueError, match="cannot export"):
        app.manager.command(
            "case-1",
            CaseCommandBody(
                command_id="premature-export",
                action="EXPORT",
                operator_id="operator-1",
                occurred_at=BASE + timedelta(seconds=75),
            ),
            idempotency_key="premature-export",
        )

    closed = app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="close-1",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=80),
        ),
        idempotency_key="close-1",
    )
    assert closed.lifecycle == CaseLifecycle.CLOSED
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()

    exported = app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="export-1",
            action="EXPORT",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=90),
        ),
        idempotency_key="export-1",
    )
    assert exported.lifecycle == CaseLifecycle.EXPORTING
    app.outbox_dispatcher.drain()
    exported = app.manager.get_view("case-1")
    assert exported.lifecycle == CaseLifecycle.SAVED
    assert app.repository.get("case-1").export_ref["status"] == "READY"

    still_saved = app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="close-again",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=100),
        ),
        idempotency_key="close-again",
    )
    assert still_saved.lifecycle == CaseLifecycle.SAVED

    kinds = {item.kind.value for item in app.repository.list_case_data("case-1")}
    assert {
        "ROUTING_STATE",
        "ROUTING_RUN",
        "ROUTE_REVISION",
        "PROBE_REQUEST",
        "TRACKLET",
        "CANDIDATE",
        "OPERATOR_DECISION",
        "ARTIFACT",
    } <= kinds

    deleted = app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="delete-1",
            action="DELETE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=110),
        ),
        idempotency_key="delete-1",
    )
    assert deleted.lifecycle == CaseLifecycle.DELETE_REQUESTED
    app.outbox_dispatcher.drain()
    deleted = app.manager.get_view("case-1")
    assert deleted.lifecycle == CaseLifecycle.DELETED
    events = app.manager.get_events("case-1")
    assert any(event["event_type"] == "CASE_DELETED" for event in events)
    decided_event = next(
        event for event in events if event["event_type"] == "CANDIDATE_DECIDED"
    )
    assert decided_event["actor_id"] == "operator-1"
    assert decided_event["payload"]["decision"] == "CONFIRM"
    assert decided_event["payload"]["candidate_id"] == candidate["candidate_id"]
    assert decided_event["payload"]["tracklet_id"] == candidate["tracklet_id"]
    redacted = app.repository.get("case-1")
    assert redacted.content_redacted is True
    assert redacted.request.target_id == "__deleted__"
    assert redacted.routing_state is None
    assert app.repository.list_case_data("case-1") == []
    assert app.repository.list_probe_results("case-1") == []


def test_deleted_case_redacts_last_known_geometry():
    app = system()
    body = create_body()
    body.last_known = LastKnown(
        camera_id="A",
        time=BASE,
        bbox_xywh=(10, 20, 20, 40),
        footpoint_px=(20, 60),
        map_position=MapPosition(x=100, y=200, floor_id="1F"),
    )
    app.manager.create_case(body, idempotency_key="create-geometry")
    app.manager.command(
        body.case_id,
        CaseCommandBody(
            command_id="delete-geometry",
            action="DELETE",
            operator_id=body.operator_id,
            occurred_at=BASE + timedelta(seconds=60),
        ),
        idempotency_key="delete-geometry",
    )
    app.outbox_dispatcher.drain()
    stored = app.repository.get(body.case_id)
    assert stored.lifecycle == CaseLifecycle.DELETED
    assert stored.request.last_known == LastKnown(camera_id="__deleted__", time=BASE)
    assert any(event["event_type"] == "CASE_DELETED" for event in app.manager.get_events(body.case_id))


def test_duplicate_worker_result_and_api_request_are_idempotent():
    app = system()
    first = app.manager.create_case(create_body(), idempotency_key="create-1")
    replay = app.manager.create_case(create_body(), idempotency_key="create-1")
    assert replay.revision == first.revision
    assert len([event for event in app.manager.get_events("case-1") if event["event_type"] == "CASE_CREATED"]) == 1

    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    job = app.repository.list_jobs("case-1", states={JobState.PENDING.value})[0]
    result = app.perception_worker.process_probe(job.payload, now=app.clock.now())
    app.manager.submit_probe_result(job.job_id, result)
    app.routing_dispatcher.drain()
    revision = app.manager.get_view("case-1").revision
    replay_view = app.manager.submit_probe_result(job.job_id, result)
    assert replay_view.revision == revision
    assert len(app.repository.list_probe_results("case-1")) == 1

    changed = create_body().model_copy(update={"target_id": "different"})
    with pytest.raises(ValueError, match="idempotency"):
        app.manager.create_case(changed, idempotency_key="create-1")


def test_uncorrelated_perception_evidence_is_persisted_raw_but_not_routed():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="bad-evidence-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    job = app.repository.list_jobs("case-1", states={JobState.PENDING.value})[0]
    result = app.perception_worker.process_probe(job.payload, now=app.clock.now())
    bad_tracklet = result.tracklets[0].model_copy(update={"camera": "UNKNOWN"})
    malformed = result.model_copy(update={"tracklets": [bad_tracklet]})
    app.manager.submit_probe_result(job.job_id, malformed)
    app.routing_dispatcher.drain()

    raw = app.repository.list_probe_results("case-1")[0].result
    assert raw.tracklets[0].camera == "UNKNOWN"
    case = app.repository.get("case-1")
    assert bad_tracklet.id not in case.tracklets
    assert case.candidates == {}


@pytest.mark.parametrize("abandoned", [False, True])
def test_scheduler_publishes_terminal_probe_result_without_a_worker(abandoned):
    app = system()
    app.manager.create_case(create_body(), idempotency_key="abandoned-probe-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    job, = app.repository.list_jobs("case-1", states={JobState.PENDING.value})
    if abandoned:
        app.repository.claim_jobs(
            worker_id="lost-worker", now=app.clock.now(),
            lease_expires_at=app.clock.now() + timedelta(seconds=2), limit=1,
        )
        leased = app.repository.get_job(job.job_id)
        leased.max_attempts = leased.attempt
        app.repository.save_job(leased)
        app.clock.set(app.clock.now() + timedelta(seconds=3))
        expected_status = ProbeStatus.UNAVAILABLE
        expected_error = "LEASE_ATTEMPTS_EXHAUSTED"
    else:
        app.clock.set(job.payload.deadline + timedelta(seconds=1))
        expected_status = ProbeStatus.TIMEOUT
        expected_error = "JOB_DEADLINE_EXPIRED"

    run_scheduler_once(app)
    run_scheduler_once(app)
    records = app.repository.list_probe_results("case-1")
    terminal, = [record.result for record in records if record.job_id == job.job_id]
    assert terminal.status == expected_status
    assert terminal.error_code == expected_error
    state = app.repository.get("case-1").routing_state
    assert job.payload.probe.probe_id not in {probe.probe_id for probe in state.pending_probes}
    assert any(window.probe_id == job.payload.probe.probe_id for window in state.probed_windows)


def test_reject_before_clip_cut_finishes_is_applied_after_hold_arrives():
    """An operator decision must not race and lose the asynchronous Clip cut."""

    app = system()
    app.manager.create_case(create_body(), idempotency_key="early-reject-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    app.manager.run_pending_jobs("case-1")
    app.routing_dispatcher.drain()

    # Routing has accepted the candidate and queued CLIP_CUT, but the Clip
    # worker has not returned the HOLD record yet.
    view = app.manager.get_view("case-1")
    assert len(view.candidates) == 1
    assert view.clips == []
    candidate = view.candidates[0]
    app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id="early-reject",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision="REJECT",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=65),
        ),
        idempotency_key="early-reject",
    )

    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    released = app.manager.get_view("case-1")
    # The released clip is removed from the active Dashboard view after the
    # delayed cut/state sequence settles; its retention bytes remain until TTL.
    assert released.clips == []
    assert app.repository.get("case-1").pending_reject_tracklet_ids == []


def test_review_hold_is_retained_until_case_ttl():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="post-close-review-create")
    app.scheduler.run_case_once("case-1")
    view = app.manager.get_view("case-1")
    clip_id = view.clips[0]["clip_id"]
    retention_resource_id = next(
        resource_id
        for resource_id, resource in app.retention_worker.resources.items()
        if resource.kind == "CLIP"
        and resource.artifact_ref is not None
        and clip_id in resource.artifact_ref.identity()
    )

    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="post-close",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="post-close",
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    assert app.retention_worker.resources[retention_resource_id].deleted is False


@pytest.mark.parametrize("decision", ["CONFIRM", "REJECT"])
def test_closed_case_review_recalculates_history_without_restarting_search(decision):
    app = system()
    app.manager.create_case(create_body(), idempotency_key=f"closed-review-{decision}")
    app.scheduler.run_case_once("case-1")
    before_close = app.manager.get_view("case-1")
    candidate = before_close.candidates[0]

    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id=f"close-{decision}",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key=f"close-{decision}",
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    closed = app.repository.get("case-1")
    assert closed.lifecycle == CaseLifecycle.CLOSED
    assert closed.latest_route is not None
    assert closed.latest_route.step_result.stop_reason.value == "OPERATOR_CLOSED"
    route_revision = closed.latest_route.revision
    closed_at = closed.closed_at
    retention_due_at = closed.retention_due_at
    job_ids = [item.job_id for item in app.repository.list_jobs("case-1")]
    gallery_messages = [
        item.message_id
        for item in app.repository.list_outbox(case_id="case-1")
        if item.topic == "TARGET_GALLERY"
    ]
    closed_view = app.manager.get_view("case-1")
    assert closed_view.candidates
    assert any(clip["state"] == "HOLD" for clip in closed_view.clips)

    body = ReviewDecisionBody(
        decision_id=f"closed-{decision}",
        candidate_id=candidate["candidate_id"],
        tracklet_id=candidate["tracklet_id"],
        decision=decision,
        operator_id="operator-1",
        occurred_at=BASE + timedelta(seconds=80),
    )
    app.manager.decide(
        "case-1", body, idempotency_key=f"closed-{decision}"
    )
    app.routing_dispatcher.drain()
    reviewed = app.repository.get("case-1")
    assert reviewed.lifecycle == CaseLifecycle.CLOSED
    assert reviewed.closed_at == closed_at
    assert reviewed.retention_due_at == retention_due_at
    assert reviewed.next_heartbeat_at is None
    assert reviewed.live_feed is None
    assert reviewed.latest_route is not None
    assert reviewed.latest_route.revision > route_revision
    assert reviewed.latest_route.step_result.done
    assert reviewed.latest_route.step_result.mode.value == "PAST_SUMMARY"
    assert reviewed.latest_route.step_result.stop_reason.value == "OPERATOR_CLOSED"
    assert reviewed.latest_route.step_result.probes == []
    assert [item.job_id for item in app.repository.list_jobs("case-1")] == job_ids
    assert [
        item.message_id
        for item in app.repository.list_outbox(case_id="case-1")
        if item.topic == "TARGET_GALLERY"
    ] == gallery_messages

    revision_after_review = reviewed.latest_route.revision
    app.manager.decide(
        "case-1", body, idempotency_key=f"closed-{decision}"
    )
    app.routing_dispatcher.drain()
    replay = app.repository.get("case-1")
    assert replay.latest_route is not None
    assert replay.latest_route.revision == revision_after_review


def test_closed_case_discards_probes_returned_by_routing_defence_in_depth(
    monkeypatch,
):
    app = system()
    app.manager.create_case(create_body(), idempotency_key="closed-probe-guard")
    app.scheduler.run_case_once("case-1")
    candidate = app.manager.get_view("case-1").candidates[0]
    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="close-before-malicious-probe",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="close-before-malicious-probe",
    )
    app.routing_dispatcher.drain()
    jobs_before = [item.job_id for item in app.repository.list_jobs("case-1")]
    real_advance = app.manager.routing.advance

    def advance_with_unexpected_probe(*args, **kwargs):
        result = real_advance(*args, **kwargs)
        unexpected = ProbeRequest(
            probe_id="unexpected-closed-probe",
            camera="B",
            t_from=BASE + timedelta(seconds=80),
            t_to=BASE + timedelta(seconds=90),
        )
        return result.model_copy(
            update={
                "step_result": result.step_result.model_copy(
                    update={"probes": [unexpected]}, deep=True
                )
            },
            deep=True,
        )

    monkeypatch.setattr(app.manager.routing, "advance", advance_with_unexpected_probe)
    app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id="closed-malicious-probe-decision",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision="CONFIRM",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=80),
        ),
        idempotency_key="closed-malicious-probe-decision",
    )
    app.routing_dispatcher.drain()

    reviewed = app.repository.get("case-1")
    assert reviewed.lifecycle == CaseLifecycle.CLOSED
    assert reviewed.latest_route is not None
    assert reviewed.latest_route.step_result.probes == []
    assert [item.job_id for item in app.repository.list_jobs("case-1")] == jobs_before


@pytest.mark.parametrize("beam", [1, 5])
@pytest.mark.parametrize("closed", [False, True])
def test_review_rebuilds_confirmed_prefix_after_rejecting_later_false_hit(beam, closed):
    app = build_in_memory_system(
        graph=graph(), params=RoutingParams(B=beam, cands_per_probe=1),
        now=BASE + timedelta(seconds=60),
        observations=[
            FakeObservation(
                observation_id="good", camera_id="B", appearance_score=0.6,
                t_start=BASE + timedelta(seconds=20),
                t_end=BASE + timedelta(seconds=25),
                clip_ref=ArtifactRef(archive_id="archive-B"),
            ),
            FakeObservation(
                observation_id="false", camera_id="B", appearance_score=0.99,
                t_start=BASE + timedelta(seconds=40),
                t_end=BASE + timedelta(seconds=45),
                clip_ref=ArtifactRef(archive_id="archive-B"),
            ),
        ],
    )
    app.manager.create_case(create_body(), idempotency_key="prefix-create")
    app.scheduler.run_case_once("case-1")
    candidates = sorted(app.manager.get_view("case-1").candidates, key=lambda c: c["t_start"])
    good, false = candidates
    if closed:
        app.manager.command("case-1", CaseCommandBody(
            command_id="prefix-close", action="CLOSE", operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=65),
        ), idempotency_key="prefix-close")
        app.routing_dispatcher.drain()
    before = app.repository.get("case-1")
    jobs_before = [job.job_id for job in app.repository.list_jobs("case-1")]
    for candidate, decision in [(good, "CONFIRM"), (false, "REJECT")]:
        body = ReviewDecisionBody(
            decision_id=f"prefix-{decision}", candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"], decision=decision,
            operator_id="operator-1", occurred_at=BASE + timedelta(seconds=70),
        )
        app.manager.decide("case-1", body, idempotency_key=body.decision_id)
        app.routing_dispatcher.drain()
        app.outbox_dispatcher.drain()
    view = app.manager.get_view("case-1")
    assert view.best_hypothesis is not None
    route_ids = {t for visit in view.best_hypothesis["visits"] for t in visit["tracklet_ids"]}
    assert good["tracklet_id"] in route_ids
    assert false["tracklet_id"] not in route_ids
    assert any(c["tracklet_id"] == good["tracklet_id"] and c["state"] == "CONFIRMED" for c in view.clips)
    assert all(d.resulting_route_revision is not None for d in app.manager.list_decisions("case-1"))
    assert audit_case_replay_ledger(app.repository, app.repository.get("case-1"))["complete"]
    reviewed = app.repository.get("case-1")
    assert reviewed.routing_state.state_version == view.route_revision
    if not closed:
        app.manager.heartbeat("case-1")
        app.routing_dispatcher.drain()
        resumed = app.manager.get_view("case-1")
        assert resumed.route_revision > view.route_revision
        assert not [t for t in app.repository.list_routing_triggers(case_id="case-1") if t.state.value == "FAILED"]
    if closed:
        after = app.repository.get("case-1")
        assert after.lifecycle == CaseLifecycle.CLOSED
        assert (after.closed_at, after.retention_due_at) == (before.closed_at, before.retention_due_at)
        assert after.latest_route.step_result.probes == []
        assert [job.job_id for job in app.repository.list_jobs("case-1")] == jobs_before
        app.manager.command("case-1", CaseCommandBody(
            command_id="prefix-export", action="EXPORT", operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=80),
        ), idempotency_key="prefix-export")
        app.outbox_dispatcher.drain()
        exported = app.manager.get_view("case-1")
        assert exported.export["status"] == "READY"
        assert len(exported.export["ordered_clip_ids"]) == 1


def test_export_waits_for_decision_recalculation():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="pending-export-create")
    app.scheduler.run_case_once("case-1")
    candidate = app.manager.get_view("case-1").candidates[0]
    app.manager.command("case-1", CaseCommandBody(
        command_id="pending-export-close", action="CLOSE", operator_id="operator-1",
        occurred_at=BASE + timedelta(seconds=70),
    ), idempotency_key="pending-export-close")
    app.routing_dispatcher.drain()
    app.manager.decide("case-1", ReviewDecisionBody(
        decision_id="pending-confirm", candidate_id=candidate["candidate_id"],
        tracklet_id=candidate["tracklet_id"], decision="CONFIRM", operator_id="operator-1",
        occurred_at=BASE + timedelta(seconds=80),
    ), idempotency_key="pending-confirm")
    with pytest.raises(ValueError, match="recalculation must complete"):
        app.manager.command("case-1", CaseCommandBody(
            command_id="pending-export", action="EXPORT", operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=81),
        ), idempotency_key="pending-export")
    assert app.repository.get("case-1").lifecycle == CaseLifecycle.CLOSED


def test_stale_gallery_rebuild_does_not_resurrect_revoked_sources():
    from javes_contracts import TargetGalleryCommand, TargetGalleryResult
    from javes_main.domain import OutboxRecord

    app = system()
    app.manager.create_case(create_body(), idempotency_key="stale-gallery-create")
    app.scheduler.run_case_once("case-1")
    case = app.repository.get("case-1")
    command = TargetGalleryCommand(
        command_id="stale-gallery", case_id="case-1", source="rebuild",
        image_ref=case.request.reference_image_ref, tracklet_ids=["revoked"],
    )
    message = OutboxRecord(
        message_id="stale", case_id="case-1", topic="TARGET_GALLERY", dedupe_key="stale",
        payload={"command": command.model_dump(mode="json")},
        created_at=BASE, updated_at=BASE, available_at=BASE,
    )
    result = TargetGalleryResult(
        command_id=command.command_id, case_id="case-1", source_count=2,
        gallery_ref="revoked-gallery", model_version=command.model_version,
    )
    app.manager.apply_outbox_result(message, result.model_dump(mode="json"))
    assert app.repository.get("case-1").gallery_ref == case.gallery_ref


@pytest.mark.parametrize("decision", ["CONFIRM", "REJECT"])
def test_decision_revoke_replays_immutable_evidence_and_allows_new_decision(decision):
    app = system()
    app.manager.create_case(create_body(), idempotency_key=f"revoke-{decision}-create")
    app.scheduler.run_case_once("case-1")
    view = app.manager.get_view("case-1")
    candidate = view.candidates[0]
    original = ReviewDecisionBody(
        decision_id=f"original-{decision}",
        candidate_id=candidate["candidate_id"],
        tracklet_id=candidate["tracklet_id"],
        decision=decision,
        operator_id="operator-1",
        occurred_at=BASE + timedelta(seconds=70),
    )
    app.manager.decide(
        "case-1", original, idempotency_key=f"original-{decision}"
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    route_before = app.manager.get_view("case-1").route_revision

    revocation = RevokeDecisionBody(
        revocation_id=f"revoke-{decision}",
        decision_id=original.decision_id,
        operator_id="operator-1",
        reason="operator corrected the review",
        occurred_at=BASE + timedelta(seconds=75),
        expected_case_revision=app.repository.get("case-1").revision,
    )
    app.manager.revoke_decision(
        "case-1", revocation, idempotency_key=f"revoke-{decision}"
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()

    replayed = app.manager.get_view("case-1")
    assert replayed.route_revision > route_before
    history = app.manager.list_decisions("case-1")
    assert len(history) == 1
    assert history[0].active is False
    assert history[0].revocation_id == revocation.revocation_id
    assert history[0].revocation_reason == revocation.reason
    assert any(
        item["event_type"] == "ROUTING_REPLAYED"
        for item in app.manager.get_events("case-1")
    )
    replay_runs = [
        item
        for item in app.repository.list_case_data(
            "case-1", kinds={"ROUTING_RUN"}
        )
        if item.payload.get("trigger_type") == "DECISION_REVOKE"
    ]
    assert len(replay_runs) == 1

    opposite = "REJECT" if decision == "CONFIRM" else "CONFIRM"
    app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id=f"replacement-{opposite}",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision=opposite,
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=80),
        ),
        idempotency_key=f"replacement-{opposite}",
    )
    assert [item.active for item in app.manager.list_decisions("case-1")] == [
        False,
        True,
    ]


def test_closed_decision_revoke_preserves_terminal_state_and_has_no_new_jobs():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="closed-revoke-create")
    app.scheduler.run_case_once("case-1")
    candidate = app.manager.get_view("case-1").candidates[0]
    app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id="closed-confirm",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision="CONFIRM",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=65),
        ),
        idempotency_key="closed-confirm",
    )
    app.routing_dispatcher.drain()
    app.outbox_dispatcher.drain()
    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="close-before-revoke",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="close-before-revoke",
    )
    app.routing_dispatcher.drain()
    before = app.repository.get("case-1")
    closed_at = before.closed_at
    retention_due_at = before.retention_due_at
    job_ids = [item.job_id for item in app.repository.list_jobs("case-1")]
    gallery_messages = [
        item.message_id
        for item in app.repository.list_outbox(case_id="case-1")
        if item.topic == OutboxTopic.TARGET_GALLERY.value
    ]

    app.manager.revoke_decision(
        "case-1",
        RevokeDecisionBody(
            revocation_id="closed-revoke",
            decision_id="closed-confirm",
            operator_id="operator-1",
            reason="closed-case correction",
            occurred_at=BASE + timedelta(seconds=80),
            expected_case_revision=before.revision,
        ),
        idempotency_key="closed-revoke",
    )
    app.routing_dispatcher.drain()
    after = app.repository.get("case-1")
    assert after.lifecycle == CaseLifecycle.CLOSED
    assert after.closed_at == closed_at
    assert after.retention_due_at == retention_due_at
    assert after.next_heartbeat_at is None
    assert after.live_feed is None
    assert after.latest_route is not None
    assert after.latest_route.step_result.mode.value == "PAST_SUMMARY"
    assert after.latest_route.step_result.probes == []
    assert [item.job_id for item in app.repository.list_jobs("case-1")] == job_ids
    assert [
        item.message_id
        for item in app.repository.list_outbox(case_id="case-1")
        if item.topic == OutboxTopic.TARGET_GALLERY.value
    ] == gallery_messages


def test_decision_revoke_fails_closed_without_complete_replay_ledger():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="legacy-revoke-create")
    app.scheduler.run_case_once("case-1")
    candidate = app.manager.get_view("case-1").candidates[0]
    app.manager.decide(
        "case-1",
        ReviewDecisionBody(
            decision_id="legacy-decision",
            candidate_id=candidate["candidate_id"],
            tracklet_id=candidate["tracklet_id"],
            decision="REJECT",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="legacy-decision",
    )
    case = app.repository.get("case-1")
    expected = case.revision
    case.replay_capability = "INCOMPLETE"
    app.repository.save(case, expected)
    revision = app.repository.get("case-1").revision
    with pytest.raises(ReplayEvidenceIncomplete, match="replay_evidence_incomplete"):
        app.manager.revoke_decision(
            "case-1",
            RevokeDecisionBody(
                revocation_id="unsafe-revoke",
                decision_id="legacy-decision",
                operator_id="operator-1",
                reason="must not guess",
                occurred_at=BASE + timedelta(seconds=75),
                expected_case_revision=revision,
            ),
            idempotency_key="unsafe-revoke",
        )
    assert app.repository.get("case-1").revision == revision
    assert app.manager.list_decisions("case-1")[0].active is True


def test_legacy_replay_ledger_backfill_requires_complete_persisted_triggers():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="ledger-backfill-create")
    app.scheduler.run_case_once("case-1")
    for key in list(app.repository._case_data):
        if key[0] == "case-1" and key[1] == "ROUTING_INPUT":
            del app.repository._case_data[key]
    case = app.repository.get("case-1")
    expected = case.revision
    case.replay_capability = "INCOMPLETE"
    app.repository.save(case, expected)

    dry_run = audit_case_replay_ledger(
        app.repository, app.repository.get("case-1"), migrate=False
    )
    assert dry_run["complete"] is True
    assert dry_run["backfillable"] == dry_run["routing_runs"] > 0
    assert dry_run["migrated"] == 0

    migrated = audit_case_replay_ledger(
        app.repository, app.repository.get("case-1"), migrate=True
    )
    assert migrated["migrated"] == migrated["routing_runs"]
    assert app.repository.get("case-1").replay_capability == "COMPLETE"


def test_case_delete_waits_for_all_legal_holds_and_resumes_after_last_release():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="legal-hold-create")
    app.scheduler.run_case_once("case-1")
    for index in (1, 2):
        revision = app.repository.get("case-1").revision
        app.manager.set_legal_hold(
            "case-1",
            CreateLegalHoldBody(
                hold_id=f"hold-{index}",
                external_ticket_id=f"LEGAL-{index}",
                reason="preserve evidence for investigation",
                operator_id="root-1",
                occurred_at=BASE + timedelta(seconds=70 + index),
                expected_case_revision=revision,
            ),
            idempotency_key=f"hold-{index}",
        )
        app.outbox_dispatcher.drain()
    assert app.retention_worker.active_holds["case-1"] == {"hold-1", "hold-2"}

    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="delete-under-hold",
            action="DELETE",
            operator_id="root-1",
            occurred_at=BASE + timedelta(seconds=80),
        ),
        idempotency_key="delete-under-hold",
    )
    app.outbox_dispatcher.drain()
    blocked = app.repository.get("case-1")
    assert blocked.lifecycle == CaseLifecycle.DELETE_REQUESTED
    assert blocked.content_redacted is False
    assert blocked.pending_retention_action == "DELETE_CASE"
    assert not any(
        item.topic == OutboxTopic.RETENTION_COMMAND.value
        and item.payload.get("command", {}).get("action") == "DELETE_CASE"
        for item in app.repository.list_outbox(case_id="case-1")
    )
    assert any(
        event["event_type"] == "CASE_DELETE_BLOCKED_BY_LEGAL_HOLD"
        for event in app.manager.get_events("case-1")
    )

    for index in (1, 2):
        current = app.repository.get("case-1")
        app.manager.release_legal_hold(
            "case-1",
            ReleaseLegalHoldBody(
                release_id=f"release-{index}",
                hold_id=f"hold-{index}",
                external_ticket_id=f"LEGAL-{index}",
                reason="legal approved release",
                operator_id="root-1",
                occurred_at=BASE + timedelta(seconds=90 + index),
                expected_case_revision=current.revision,
            ),
            idempotency_key=f"release-{index}",
        )
        app.outbox_dispatcher.drain()
        if index == 1:
            assert app.repository.get("case-1").lifecycle == CaseLifecycle.DELETE_REQUESTED

    deleted = app.repository.get("case-1")
    assert deleted.lifecycle == CaseLifecycle.DELETED
    assert deleted.content_redacted is True
    holds = app.manager.list_legal_holds("case-1")
    assert [item.active for item in holds] == [False, False]
    assert all(not item.release_pending for item in holds)
    events = app.manager.get_events("case-1")
    assert sum(item["event_type"] == "LEGAL_HOLD_SET" for item in events) == 2
    assert sum(item["event_type"] == "LEGAL_HOLD_RELEASED" for item in events) == 2


def test_legal_hold_cannot_race_an_existing_delete_request():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="delete-race-create")
    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="delete-before-hold",
            action="DELETE",
            operator_id="root-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="delete-before-hold",
    )
    revision = app.repository.get("case-1").revision

    with pytest.raises(ValueError, match="after deletion was requested"):
        app.manager.set_legal_hold(
            "case-1",
            CreateLegalHoldBody(
                hold_id="too-late-hold",
                external_ticket_id="LEGAL-LATE",
                reason="request arrived after destructive workflow started",
                operator_id="root-1",
                occurred_at=BASE + timedelta(seconds=71),
                expected_case_revision=revision,
            ),
            idempotency_key="too-late-hold",
        )

    assert any(
        event["event_type"] == "LEGAL_HOLD_SET_DENIED"
        and event["payload"]["reason"] == "deletion_requested"
        for event in app.manager.get_events("case-1")
    )


def test_repository_optimistic_revision_check():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="create-1")
    stale = app.repository.get("case-1")
    current = app.repository.get("case-1")
    app.repository.save(current, current.revision)
    with pytest.raises(RevisionConflict):
        app.repository.save(stale, stale.revision)


def test_stale_routing_cas_does_not_publish_immutable_svg(monkeypatch):
    app = system()
    app.manager.create_case(create_body(), idempotency_key="stale-svg-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    old_revision = app.manager.get_view("case-1").route_revision
    old_keys = app.artifacts.keys()
    original_save = app.repository.save

    def concurrent_callback(case, expected_revision):
        current = app.repository.get("case-1")
        original_save(current, current.revision)
        return original_save(case, expected_revision)

    with monkeypatch.context() as patch:
        patch.setattr(app.repository, "save", concurrent_callback)
        with pytest.raises(RevisionConflict):
            app.manager._routing_tick("case-1", probe_results=[], anchors=Anchors())

    assert app.artifacts.keys() == old_keys
    assert app.manager.get_view("case-1").route_revision == old_revision
    # A recomputation at a later time can produce different SVG bytes. It must
    # still be able to publish the unoccupied revision after a callback race.
    app.clock.set(app.clock.now() + timedelta(seconds=1))
    app.manager._routing_tick("case-1", probe_results=[], anchors=Anchors())
    view = app.manager.get_view("case-1")
    assert view.route_revision > old_revision
    assert app.manager.get_route_svg("case-1", view.route_revision, "1F")


def test_routing_cas_conflict_does_not_exhaust_delivery_budget(monkeypatch):
    app = system()
    app.manager.create_case(create_body(), idempotency_key="routing-contention")
    app.outbox_dispatcher.drain()
    trigger = app.repository.list_routing_triggers()[0]
    trigger.max_attempts = 1
    app.repository.save_routing_trigger(trigger)

    def stale_result(_trigger):
        raise RevisionConflict("concurrent Clip callback advanced the case")

    with monkeypatch.context() as patch:
        patch.setattr(app.manager, "process_routing_trigger", stale_result)
        report = app.routing_dispatcher.run_once(limit=1)
    assert report.retried == 1
    assert report.failed == 0
    pending = app.repository.get_routing_trigger(trigger.trigger_id)
    assert pending.state.value == "PENDING"
    assert pending.attempt == 0
    assert app.routing_dispatcher.run_once(limit=1).completed == 1


@pytest.mark.parametrize(
    "window_start_s,window_end_s,expected_from_s,expected_to_s,before_s,after_s",
    [(0, 35, 18, 32, 2, 2), (19, 31, 19, 31, 1, 1)],
)
def test_new_clip_uses_two_second_context_bounded_by_case_window(
    window_start_s, window_end_s, expected_from_s, expected_to_s, before_s, after_s
):
    app = system()
    body = create_body().model_copy(update={
        "window": CaseWindow(
            start=BASE + timedelta(seconds=window_start_s),
            end=BASE + timedelta(seconds=window_end_s),
        )
    })
    app.manager.create_case(body, idempotency_key="two-second-context")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    app.manager.run_pending_jobs("case-1")
    app.routing_dispatcher.drain()
    commands = [
        CutClipCommand.model_validate(item.payload["command"])
        for item in app.repository.list_outbox()
        if item.topic == OutboxTopic.CLIP_CUT.value
    ]
    assert len(commands) == 1
    command = commands[0]
    assert command.t_from == BASE + timedelta(seconds=expected_from_s)
    assert command.t_to == BASE + timedelta(seconds=expected_to_s)
    assert command.padding_before_s == before_s
    assert command.padding_after_s == after_s


def test_clip_padding_is_bounded_by_recorded_case_window():
    app = system()
    app.manager.clip_padding_s = 30
    body = create_body().model_copy(update={
        "window": CaseWindow(start=BASE, end=BASE + timedelta(seconds=35))
    })
    app.manager.create_case(body, idempotency_key="bounded-clip")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    app.manager.run_pending_jobs("case-1")
    app.routing_dispatcher.drain()
    commands = [
        CutClipCommand.model_validate(item.payload["command"])
        for item in app.repository.list_outbox()
        if item.topic == OutboxTopic.CLIP_CUT.value
    ]
    assert len(commands) == 1
    command = commands[0]
    assert command.t_from == BASE
    assert command.t_to == BASE + timedelta(seconds=35)
    assert command.padding_before_s == 20
    assert command.padding_after_s == 5


def test_case_keeps_pinned_routing_params_after_site_config_advances():
    app = system()
    original = app.sites.get_params()
    app.manager.create_case(create_body(), idempotency_key="pinned-params-create")
    app.sites.add_params(
        original.model_copy(update={"version": "next", "K": 1}),
        make_current=True,
    )
    assert app.repository.get("case-1").params_version == original.version
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    assert app.manager.get_view("case-1").route_revision == 1
    with pytest.raises(ValueError, match="immutable"):
        app.sites.add_params(original.model_copy(update={"K": original.K + 1}))
    with pytest.raises(ValueError, match="assets.*immutable"):
        app.sites.add(graph(), floor_assets={"1F": b"changed-plan"})


def test_processed_camera_seconds_use_cumulative_probe_maximum():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="camera-seconds-create")
    for fingerprint, duration in (("result-a", 10.0), ("result-b", 25.0)):
        assert app.repository.add_probe_result(
            ProbeResultRecord(
                fingerprint=fingerprint,
                job_id="open-job",
                case_id="case-1",
                result=ProbeResult(
                    probe_id="open-probe",
                    status=ProbeStatus.DONE,
                    processed_duration_s=duration,
                ),
                accepted_at=app.clock.now(),
            )
        )
    assert app.manager.get_view("case-1").search_progress[
        "processed_camera_seconds"
    ] == 25.0
    assert MetricsService(app.repository, app.clock).snapshot()[
        "camera_seconds_processed"
    ] == 25.0


def test_concurrent_duplicate_worker_delivery_advances_routing_once():
    app = system()
    app.manager.create_case(create_body(), idempotency_key="concurrent-create")
    app.outbox_dispatcher.drain()
    app.routing_dispatcher.drain()
    job = app.repository.list_jobs("case-1", states={JobState.PENDING.value})[0]
    result = app.perception_worker.process_probe(job.payload, now=app.clock.now())
    barrier = Barrier(2)

    def submit():
        barrier.wait()
        return app.manager.submit_probe_result(job.job_id, result).route_revision

    with ThreadPoolExecutor(max_workers=2) as pool:
        revisions = list(pool.map(lambda _: submit(), range(2)))
    assert revisions == [1, 1]
    assert len(app.repository.list_probe_results("case-1")) == 1
    app.routing_dispatcher.drain()
    assert app.manager.get_view("case-1").route_revision == 2
    runs = app.repository.list_case_data("case-1", kinds={"ROUTING_RUN"})
    assert len(runs) == 2  # initial gallery-ready tick plus one accepted result


def test_concurrent_duplicate_create_request_is_serialised_by_idempotency_key():
    app = system()
    barrier = Barrier(2)

    def create():
        barrier.wait()
        return app.manager.create_case(
            create_body(), idempotency_key="same-concurrent-create"
        ).case_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        case_ids = list(pool.map(lambda _: create(), range(2)))
    assert case_ids == ["case-1", "case-1"]
    assert len(app.repository.list_cases()) == 1
    assert len(
        [
            event
            for event in app.repository.list_events("case-1")
            if event.event_type == "CASE_CREATED"
        ]
    ) == 1


def test_sql_process_restart_preserves_case_auth_audit_and_svg(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'main.sqlite'}"
    artifact_path = tmp_path / "artifacts"
    sites = InMemorySiteConfig(RoutingParams(K=4))
    sites.add(graph())
    observations = [
        FakeObservation(
            observation_id="restart-B",
            camera_id="B",
            t_start=BASE + timedelta(seconds=20),
            t_end=BASE + timedelta(seconds=30),
            appearance_score=0.93,
            clip_ref=ArtifactRef(archive_id="archive-restart-B"),
        )
    ]

    repository = SqlAlchemyRepository.from_url(database_url)
    repository.create_schema()
    first = assemble_system(
        repository=repository,
        artifacts=FileArtifactStore(artifact_path),
        live_feed=InMemoryLiveFeedStore(),
        sites=sites,
        perception=FakePerceptionAdapter(FakePerceptionWorker(observations)),
        clip=FakeClipAdapter(FakeClipWorker()),
        retention=FakeRetentionAdapter(FakeRetentionWorker()),
        clock=FixedClock(BASE + timedelta(seconds=60)),
    )
    root = first.auth.bootstrap_root("root", "root-password-123")
    request = create_body().model_copy(update={"operator_id": root.user_id})
    first.manager.create_case(request, idempotency_key="restart-create")
    first.scheduler.run_case_once("case-1")
    before = first.manager.get_view("case-1")
    assert before.best_hypothesis is not None
    assert before.rendered_route_maps

    restarted_repository = SqlAlchemyRepository.from_url(database_url)
    restarted = assemble_system(
        repository=restarted_repository,
        artifacts=FileArtifactStore(artifact_path),
        live_feed=InMemoryLiveFeedStore(),
        sites=sites,
        perception=FakePerceptionAdapter(FakePerceptionWorker(observations)),
        clip=FakeClipAdapter(FakeClipWorker()),
        retention=FakeRetentionAdapter(FakeRetentionWorker()),
        clock=FixedClock(BASE + timedelta(seconds=61)),
    )
    after = restarted.manager.get_view("case-1")
    assert after.model_dump(mode="json") == before.model_dump(mode="json")
    route = after.rendered_route_maps[0]
    assert b'data-role="best-route"' in restarted.manager.get_route_svg(
        "case-1", after.route_revision, route.floor_id
    )
    assert restarted.auth.authenticate("root", "root-password-123").actor.user_id == root.user_id
    assert any(
        event["event_type"] == "ROUTING_ADVANCED"
        for event in restarted.manager.get_events("case-1")
    )


def test_sql_close_retains_search_payloads_and_operational_metrics(tmp_path):
    repository = SqlAlchemyRepository.from_url(
        f"sqlite:///{tmp_path / 'close-redaction.sqlite'}"
    )
    repository.create_schema()
    sites = InMemorySiteConfig(RoutingParams(K=4))
    sites.add(graph())
    app = assemble_system(
        repository=repository,
        artifacts=FileArtifactStore(tmp_path / "artifacts"),
        live_feed=InMemoryLiveFeedStore(),
        sites=sites,
        perception=FakePerceptionAdapter(
            FakePerceptionWorker(
                [
                    FakeObservation(
                        observation_id="sql-close-B",
                        camera_id="B",
                        t_start=BASE + timedelta(seconds=20),
                        t_end=BASE + timedelta(seconds=30),
                        appearance_score=0.93,
                        clip_ref=ArtifactRef(archive_id="archive-sql-close-B"),
                    )
                ]
            )
        ),
        clip=FakeClipAdapter(FakeClipWorker()),
        retention=FakeRetentionAdapter(FakeRetentionWorker()),
        clock=FixedClock(BASE + timedelta(seconds=60)),
    )
    app.manager.create_case(create_body(), idempotency_key="sql-close-create")
    app.scheduler.run_case_once("case-1")
    app.manager.command(
        "case-1",
        CaseCommandBody(
            command_id="sql-close",
            action="CLOSE",
            operator_id="operator-1",
            occurred_at=BASE + timedelta(seconds=70),
        ),
        idempotency_key="sql-close",
    )
    app.outbox_dispatcher.drain()

    assert all(
        job.payload.target_gallery_ref != "__deleted__"
        and job.payload.probe.camera != "__deleted__"
        for job in repository.list_jobs("case-1")
    )
    assert any(
        record.result.tracklets or record.result.candidates
        for record in repository.list_probe_results("case-1")
    )
    metrics = MetricsService(repository, app.clock).snapshot()
    assert metrics["camera_seconds_processed"] > 0
    assert metrics["job_completion_latency"]["count"] >= 1
