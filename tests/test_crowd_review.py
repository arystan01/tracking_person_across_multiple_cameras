from datetime import datetime, timedelta, timezone
import math

import pytest

from javes_contracts import (
    Anchors, CameraDef, Candidate, EdgeDef, Hypothesis, HypothesisStatus, ProbeResult,
    ProbeStatus, SearchState, SiteGraph, Tracklet, Visit,
)
from javes_routing.core.params import RoutingParams
from javes_routing.core.step import step
from javes_routing.core.update import merge_tracklets_to_visits, recompute_hypothesis_score


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
T1 = T0 + timedelta(seconds=5)


def _site() -> SiteGraph:
    return SiteGraph(
        site="crowd-review", version="1",
        cameras={"A": CameraDef(id="A", appearance_floor=0.7)}, edges=[],
    )


def test_crowd_penalty_counts_distinct_other_tracklets_above_camera_floor() -> None:
    tracks = [
        Tracklet(tracklet_id=key, probe_id="probe", camera_id="A", t_start=T0, t_end=T1,
                 bbox_first=(0, 0, 10, 10), bbox_last=(0, 0, 10, 10))
        for key in ("target", "lookalike", "weak")
    ]
    candidates = [
        Candidate(candidate_id=key, tracklet_id=key, appearance_score=score)
        for key, score in (("target", 0.9), ("lookalike", 0.8), ("weak", 0.4))
    ]
    candidates.append(candidates[1].model_copy(update={"id": "duplicate-lookalike"}))
    later_start = T1 + timedelta(seconds=10)
    tracks.append(tracks[0].model_copy(update={
        "id": "later", "t_in": later_start, "t_out": later_start + timedelta(seconds=5),
    }))
    candidates.append(Candidate(candidate_id="later", tracklet_id="later", appearance_score=0.95))
    graph = _site()
    enabled = RoutingParams(crowd_review_enabled=True)
    disabled = RoutingParams()
    target = next(visit for visit in merge_tracklets_to_visits(tracks, candidates, graph, enabled, T1)
                  if visit.tracklet_ids == ["target"])
    assert target.competing_candidates == 1
    state = Hypothesis(id="hypothesis", visits=[target], current_node="A", status=HypothesisStatus.ALIVE)
    ordinary = recompute_hypothesis_score(state, graph, disabled, [], T1)
    penalized = recompute_hypothesis_score(state, graph, enabled, [], T1)
    assert ordinary - penalized == pytest.approx(enabled.crowd_penalty_k * math.log(2))
    assert Visit.model_validate_json(target.model_dump_json()) == target


def test_early_review_suggests_only_disputed_unconfirmed_evidence() -> None:
    common = Visit(visit_id="common", camera_id="A", t_in=T0, t_out=T0,
                   tracklet_ids=["common"], appearance_score=0.9)
    preferred = Visit(visit_id="preferred", camera_id="A", t_in=T1, t_out=T1,
                      tracklet_ids=["preferred"], appearance_score=0.82)
    other = preferred.model_copy(update={"id": "other", "tracklet_ids": ["other"], "score": 0.8})
    graph = _site()
    state = SearchState(case_id="case", site_version="1", params_version="1", hypotheses=[
        Hypothesis(id="best", visits=[common, preferred], current_node="A", status=HypothesisStatus.ALIVE),
        Hypothesis(id="alternative", visits=[common, other], current_node="A", status=HypothesisStatus.ALIVE),
    ])
    enabled = RoutingParams(crowd_review_enabled=True)
    result = step(state, [], graph, Anchors(review_only=True), enabled, T1)
    assert result.needs_review == ["preferred"]
    assert result.state.confirmed_tracklet_ids == []
    assert result.probes == []
    assert step(state, [], graph, Anchors(review_only=True), RoutingParams(), T1).needs_review == []
    reviewed = step(state, [], graph, Anchors(review_only=True, confirm=["preferred"]), enabled, T1)
    assert reviewed.needs_review == []


def _perception_result(tracklet_id: str, begins_s: float, ends_s: float, camera: str = "A") -> ProbeResult:
    return ProbeResult(
        probe_id=tracklet_id,
        status=ProbeStatus.DONE,
        tracklets=[Tracklet(
            tracklet_id=tracklet_id, camera_id=camera, probe_id=tracklet_id,
            t_start=T0 + timedelta(seconds=begins_s),
            t_end=T0 + timedelta(seconds=ends_s),
            bbox_first=(0, 0, 10, 10), bbox_last=(0, 0, 10, 10),
        )],
        candidates=[Candidate(tracklet_id=tracklet_id, appearance_score=0.99)],
    )


@pytest.mark.parametrize("decision", ["confirm", "reject"])
def test_same_camera_reacquisition_is_review_only_until_operator_decision(decision: str) -> None:
    graph = _site()
    state = SearchState(case_id="case")
    anchors = Anchors(last_known_camera="A", last_known_time=T0, review_only=True)
    params = RoutingParams(review_same_camera_reacquisition=True)
    first = _perception_result("tracked", 1, 2)
    second = _perception_result("distinct", 8, 9)
    third = _perception_result("further-fragment", 9.5, 10)
    now = T0 + timedelta(seconds=11)

    original = step(state, [first, second, third], graph, anchors, RoutingParams(), now)
    assert original.best is not None and isinstance(original.best, Hypothesis)
    assert any("distinct" in visit.tracklet_ids for visit in original.best.visits)

    protected = step(state, [first, second, third], graph, anchors, params, now)
    assert isinstance(protected.best, Hypothesis)
    assert [item for visit in protected.best.visits for item in visit.tracklet_ids] == ["tracked"]
    assert protected.needs_review == ["distinct", "further-fragment"]
    assert protected.estimate is not None and protected.estimate.last_observed_time == T0 + timedelta(seconds=2)
    assert all(
        "distinct" not in visit.tracklet_ids
        for hypothesis in protected.hypotheses for visit in hypothesis.visits
    )

    restored = SearchState.model_validate_json(protected.state.model_dump_json())
    reviewed = step(restored, [], graph, Anchors(review_only=True, **{decision: ["distinct"]}), params, now)
    assert reviewed.done and reviewed.probes == []
    assert reviewed.stop_reason == protected.stop_reason
    assert reviewed.needs_review == ["further-fragment"]
    assert isinstance(reviewed.best, Hypothesis)
    assert any("distinct" in visit.tracklet_ids for visit in reviewed.best.visits) == (decision == "confirm")


def test_short_same_camera_gap_is_not_held_for_reacquisition_review() -> None:
    first = _perception_result("tracked", 1, 2)
    next_piece = _perception_result("continuation", 3, 4)
    result = step(
        SearchState(case_id="case"), [first, next_piece], _site(), Anchors(review_only=True),
        RoutingParams(review_same_camera_reacquisition=True), T1,
    )
    assert result.needs_review == []
    assert isinstance(result.best, Hypothesis)
    assert [item for visit in result.best.visits for item in visit.tracklet_ids] == ["tracked", "continuation"]


def test_same_probe_tracklet_split_keeps_existing_gap_rules() -> None:
    parts = [_perception_result("tracked", 1, 2), _perception_result("continuation", 7, 8)]
    result = step(
        SearchState(case_id="case"), [ProbeResult(
            probe_id="same-tracker", status=ProbeStatus.DONE,
            tracklets=[
                tracklet.model_copy(update={"probe_id": "same-tracker"})
                for part in parts for tracklet in part.tracklets
            ],
            candidates=[candidate for part in parts for candidate in part.candidates],
        )], _site(), Anchors(review_only=True),
        RoutingParams(review_same_camera_reacquisition=True), T0 + timedelta(seconds=9),
    )
    assert result.needs_review == []
    assert isinstance(result.best, Hypothesis)
    assert [item for visit in result.best.visits for item in visit.tracklet_ids] == ["tracked", "continuation"]


def test_delayed_corroborating_camera_can_resolve_reacquisition() -> None:
    graph = SiteGraph(
        site="two-cameras", version="1", cameras={key: CameraDef(id=key) for key in ("A", "B")},
        edges=[
            EdgeDef(id="a-b", source="A", target="B", t_min=1, t_typ=3, t_max=6),
            EdgeDef(id="b-a", source="B", target="A", t_min=1, t_typ=2, t_max=6),
        ],
    )
    params = RoutingParams(review_same_camera_reacquisition=True)
    state = SearchState(case_id="case")
    anchors = Anchors(review_only=True)
    now = T0 + timedelta(seconds=11)

    pending = step(state, [
        _perception_result("tracked", 1, 2), _perception_result("possible-return", 8, 9),
    ], graph, anchors, params, now)
    assert pending.needs_review == ["possible-return"]
    resolved = step(pending.state, [
        _perception_result("other-camera", 5, 6, camera="B"),
    ], graph, anchors, params, now)
    assert resolved.needs_review == []
    assert isinstance(resolved.best, Hypothesis)
    assert [item for visit in resolved.best.visits for item in visit.tracklet_ids] == [
        "tracked", "other-camera", "possible-return",
    ]
