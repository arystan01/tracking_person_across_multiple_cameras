from datetime import datetime, timedelta, timezone

from javes_contracts import Anchors, CameraDef, CaseInfo, EdgeDef, SearchState, SiteGraph
from javes_contracts.routing import ManualSighting
from javes_routing.core.params import RoutingParams
from javes_routing.core.step import init_state, step


def test_manual_sighting_seeds_finite_search_and_preserves_observed_frontier() -> None:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    now = start + timedelta(seconds=31)
    end = start + timedelta(minutes=3)
    graph = SiteGraph(site="witness-site", version="1", cameras={
        "A": CameraDef(id="A"), "B": CameraDef(id="B"),
    }, edges=[EdgeDef(id="A-B", source="A", target="B", t_min=15, t_typ=40, t_max=90)])
    params = RoutingParams()
    state = init_state(CaseInfo(
        case_id="case", target_id="target", start_time=start,
        window_start=start, window_end=end, last_known_camera="A", last_known_time=start,
    ), graph, params)
    expected = state.model_dump_json()
    report = ManualSighting(
        sighting_id="witness-report", camera_id="B", observed_at=now - timedelta(seconds=3),
        source="WITNESS", uncertainty_s=5.0, confidence=0.7,
    )
    anchors = Anchors(manual_sightings=[report])
    result = step(state, [], graph, anchors, params, now)
    assert result == step(state, [], graph, anchors, params, now)
    assert state.model_dump_json() == expected
    assert result.state.search_frontier is not None
    assert result.state.search_frontier.last_observed_at == start
    assert result.estimate is not None
    assert result.estimate.last_observed_camera == "A"
    assert any(item.requires_confirmation and item.visits[-1].source == "MANUAL" for item in result.hypotheses)
    requested = [probe for probe in result.probes if probe.reason == "MANUAL_SIGHTING"]
    assert len(requested) == 1
    probe = requested[0]
    assert probe.camera == "B"
    assert probe.t_from == report.observed_at - timedelta(seconds=5)
    assert probe.t_to == now
    round_trip = SearchState.model_validate_json(result.state.model_dump_json())
    assert round_trip.manual_sightings == [report]
    repeated = step(round_trip, [], graph, anchors, params, now)
    assert repeated.state.manual_sightings == [report]
    assert all(probe.reason != "MANUAL_SIGHTING" for probe in repeated.probes)
