from __future__ import annotations

from datetime import datetime, timedelta, timezone

from javes_contracts import (
    Anchors,
    BlindNodeDef,
    CameraDef,
    Candidate,
    CaseInfo,
    EdgeDef,
    OutsideDef,
    ProbeResult,
    ProbeRequest,
    ProbedWindow,
    SearchMode,
    SearchState,
    SiteGraph,
    Tracklet,
)
from javes_routing.core.params import RoutingParams
from javes_routing.core.step import init_state, step
from javes_routing.core.expand import _covered
from javes_routing.core.frontier import clamp_probe_to_shell


UTC = timezone.utc
T0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)


def test_case_window_still_bounds_probes_after_frontier_catchup():
    graph = outside_graph()
    params = RoutingParams()
    state = historical_state(graph, params, window_end=T0 + timedelta(seconds=20))
    state.search_frontier.reached_at = T0 + timedelta(seconds=20)
    state.search_frontier.shell_to = None
    after = ProbeRequest(probe_id="after", camera="B", t_from=T0 + timedelta(seconds=21), t_to=T0 + timedelta(seconds=25))
    assert clamp_probe_to_shell(after, state, T0 + timedelta(days=10)) is None
    partial = after.model_copy(update={"probe_id": "partial", "t_from": T0 + timedelta(seconds=19)})
    bounded = clamp_probe_to_shell(partial, state, T0 + timedelta(days=10))
    assert bounded.t_to == state.window_end
    open_probe = partial.model_copy(update={"t_to": None})
    assert clamp_probe_to_shell(open_probe, state, T0 + timedelta(days=10)).t_to == state.window_end
    future = historical_state(graph, params, window_end=T0 + timedelta(seconds=20))
    live = open_probe.model_copy(update={"t_from": T0 + timedelta(seconds=5)})
    assert clamp_probe_to_shell(live, future, T0 + timedelta(seconds=10)).t_to is None


def test_legacy_out_of_window_result_is_not_negative_case_evidence():
    from javes_routing.core.update import _process_probe_results

    graph = outside_graph()
    params = RoutingParams()
    state = historical_state(graph, params, window_end=T0 + timedelta(seconds=20))
    state.pending_probes = [ProbeRequest(
        probe_id="legacy-after", camera="B", t_from=T0 + timedelta(seconds=21),
        t_to=T0 + timedelta(seconds=25),
    )]
    state.search_frontier.required_probe_ids = ["legacy-after"]
    _process_probe_results(state, [ProbeResult(probe_id="legacy-after", status="UNAVAILABLE")], graph, params)
    assert state.pending_probes == []
    assert state.unobserved_windows == []
    assert state.probed_windows == []
    assert state.search_frontier.required_probe_ids == []


def test_terminal_partial_window_can_be_narrowed_without_reissuing_exact_attempt():
    state = historical_state(outside_graph(), RoutingParams())
    end = T0 + timedelta(seconds=20)
    state.probed_windows = [ProbedWindow(
        probe_id="partial", camera="B", t_from=T0, t_to=end,
        status="DONE", coverage_ratio=0.3, found=False,
    )]
    assert _covered(state, "B", T0, end)
    assert not _covered(state, "B", T0 + timedelta(seconds=1), end)


def outside_graph(*, two_destinations: bool = False) -> SiteGraph:
    cameras = {
        "A": CameraDef(id="A"),
        "B": CameraDef(id="B"),
    }
    edges = [
        EdgeDef(
            id="A-B",
            source="A",
            target="B",
            t_min=10,
            t_typ=20,
            t_max=60,
        )
    ]
    if two_destinations:
        cameras["C"] = CameraDef(id="C")
        edges.append(
            EdgeDef(
                id="A-C",
                source="A",
                target="C",
                t_min=15,
                t_typ=25,
                t_max=70,
            )
        )
    return SiteGraph(
        cameras=cameras,
        edges=edges,
        outside=OutsideDef(entrances={"A": 1.0}),
    )


def historical_state(
    graph: SiteGraph,
    params: RoutingParams,
    *,
    window_end: datetime | None = None,
):
    return init_state(
        CaseInfo(
            case_id="historical-case",
            target_id="target",
            start_time=T0,
            last_known_camera="A",
            last_known_time=T0,
            window_start=T0,
            window_end=window_end,
        ),
        graph,
        params,
    )


def done(probe, *, coverage_ratio: float = 1.0) -> ProbeResult:
    duration = (
        None
        if probe.t_to is None
        else (probe.t_to - probe.t_from).total_seconds() * coverage_ratio
    )
    return ProbeResult(
        probe_id=probe.probe_id,
        status="DONE",
        coverage_ratio=coverage_ratio,
        processed_duration_s=duration,
    )


def test_cameras_for_one_finite_interval_update_the_beam_together() -> None:
    graph = outside_graph(two_destinations=True)
    params = RoutingParams(K=2, max_retries=0)
    end = T0 + timedelta(seconds=60)
    state = historical_state(graph, params, window_end=end)
    state.pending_probes = [
        ProbeRequest(probe_id=camera, camera=camera, t_from=T0, t_to=end)
        for camera in ("B", "C")
    ]
    detection = Tracklet(
        id="sighting", camera="B", probe_id="B",
        t_in=T0 + timedelta(seconds=25), t_out=T0 + timedelta(seconds=30),
        bbox_first=(0, 0, 20, 40), bbox_last=(0, 0, 20, 40),
    )
    found = ProbeResult(
        probe_id="B", status="DONE", tracklets=[detection],
        candidates=[Candidate(tracklet_id=detection.id, score=0.95)],
    )
    failed = ProbeResult(probe_id="C", status="TIMEOUT", coverage_ratio=0.0)

    def finish(first, second):
        intermediate = step(state, [first, first], graph, Anchors(), params, end)
        assert intermediate.state.deferred_finite_results == [first]
        assert intermediate.state.probed_windows == []
        assert intermediate.probes == []
        restored = SearchState.model_validate_json(intermediate.state.model_dump_json())
        return step(restored, [second], graph, Anchors(), params, end)

    result = finish(found, failed)
    assert result.model_dump_json() == finish(failed, found).model_dump_json()
    assert result.state.deferred_finite_results == []
    assert any(visit.tracklet_ids == [detection.id] for visit in result.best.visits)
    assert any(window["reason"] == "TIMEOUT" for window in result.state.unobserved_windows)
    assert state.deferred_finite_results == []

    buffered = step(state, [found], graph, Anchors(), params, end)
    closed = step(buffered.state, [], graph, Anchors(operator_closed=True), params, end)
    assert closed.done and not closed.state.pending_probes
    assert closed.state.deferred_finite_results == []
    assert any(visit.tracklet_ids == [detection.id] for visit in closed.best.visits)


def test_open_probe_results_are_applied_while_finite_cameras_wait() -> None:
    graph = outside_graph(two_destinations=True)
    params = RoutingParams(K=3)
    end = T0 + timedelta(seconds=60)
    state = historical_state(graph, params)
    state.pending_probes = [
        ProbeRequest(probe_id=camera, camera=camera, t_from=T0, t_to=end)
        for camera in ("B", "C")
    ] + [ProbeRequest(probe_id="live", camera="A", t_from=T0, t_to=None)]
    live = ProbeResult(probe_id="live", status="DONE", processed_duration_s=20)
    finite = done(state.pending_probes[0])
    result = step(state, [finite, live], graph, Anchors(), params, end)
    assert result.state.deferred_finite_results == [finite]
    assert {window.probe_id for window in result.state.probed_windows} == {"live"}

    budget_stop = step(
        state, [finite, live], graph, Anchors(),
        params.model_copy(update={"camera_minute_budget": 0.1}), end,
    )
    assert budget_stop.done
    assert budget_stop.stop_reason == "BUDGET_SPENT"
    assert not budget_stop.state.deferred_finite_results
    assert {window.probe_id for window in budget_stop.state.probed_windows} == {"B", "live"}


def test_ten_day_old_last_known_searches_finite_shells_before_max_gap() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    now = T0 + timedelta(days=10)
    current = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    emitted = list(current.probes)
    assert emitted and all(probe.t_to is not None for probe in emitted)
    assert not current.done

    for _ in range(8):
        current = step(
            current.state,
            [done(probe) for probe in current.probes],
            graph,
            Anchors(),
            params,
            now,
        )
        emitted.extend(current.probes)
        if current.done:
            break

    assert current.done
    assert current.stop_reason is not None
    assert current.stop_reason.value == "MAX_GAP"
    assert emitted and all(probe.t_to is not None for probe in emitted)
    assert current.state.search_frontier is not None
    assert current.state.search_frontier.reached_at == T0 + timedelta(seconds=900)


def test_frontier_waits_for_every_required_probe_in_shell() -> None:
    graph = outside_graph(two_destinations=True)
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    now = T0 + timedelta(days=1)
    issued = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    assert len(issued.probes) == 2
    frontier = issued.state.search_frontier
    assert frontier is not None
    assert len(frontier.required_probe_ids) == 2

    first_only = step(
        issued.state,
        [done(issued.probes[0])],
        graph,
        Anchors(),
        params,
        now,
    )
    assert first_only.state.search_frontier is not None
    assert first_only.state.search_frontier.reached_at == T0
    assert first_only.state.search_frontier.required_probe_ids

    completed = first_only
    for _ in range(4):
        completed = step(
            completed.state,
            [done(probe) for probe in completed.state.pending_probes],
            graph,
            Anchors(),
            params,
            now,
        )
        if (
            completed.state.search_frontier is not None
            and completed.state.search_frontier.reached_at >= T0 + timedelta(seconds=300)
        ):
            break
    assert completed.state.search_frontier is not None
    assert completed.state.search_frontier.reached_at >= T0 + timedelta(seconds=300)


def test_retry_exhaustion_advances_as_unobserved_without_looping() -> None:
    graph = outside_graph()
    params = RoutingParams(
        max_gap_s=600,
        historical_shell_s=300,
        max_retries=1,
    )
    now = T0 + timedelta(days=1)
    issued = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    failed = step(
        issued.state,
        [ProbeResult(probe_id=issued.probes[0].probe_id, status="FAILED")],
        graph,
        Anchors(),
        params,
        now,
    )
    retry = next(probe for probe in failed.probes if probe.retry_count == 1)
    exhausted = step(
        failed.state,
        [ProbeResult(probe_id=retry.probe_id, status="TIMEOUT")],
        graph,
        Anchors(),
        params,
        now,
    )
    assert any(
        item["reason"] == "TIMEOUT"
        for item in exhausted.state.unobserved_windows
    )
    assert exhausted.state.search_frontier is not None
    assert exhausted.state.search_frontier.reached_at > T0

    current = exhausted
    for _ in range(5):
        if current.done:
            break
        current = step(
            current.state,
            [done(probe) for probe in current.probes],
            graph,
            Anchors(),
            params,
            now,
        )
    assert current.done
    assert current.stop_reason is not None
    assert current.stop_reason.value == "MAX_GAP"


def test_partial_coverage_is_unobserved_not_full_negative_evidence() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=600, historical_shell_s=300)
    now = T0 + timedelta(days=1)
    issued = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    partial = step(
        issued.state,
        [done(issued.probes[0], coverage_ratio=0.75)],
        graph,
        Anchors(),
        params,
        now,
    )
    assert any(
        item["reason"] == "PARTIAL_COVERAGE"
        for item in partial.state.unobserved_windows
    )
    assert partial.hypotheses[0].miss_count == 0


def test_frame_clock_rounding_counts_as_full_coverage() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=600, historical_shell_s=300)
    now = T0 + timedelta(days=1)
    issued = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    original = issued.probes[0]
    completed = step(
        issued.state,
        [done(original, coverage_ratio=0.9999)],
        graph,
        Anchors(),
        params,
        now,
    )

    assert not any(
        probe.probe_id == original.probe_id
        for probe in completed.state.pending_probes
    )
    assert not any(
        item["reason"] == "PARTIAL_COVERAGE"
        for item in completed.state.unobserved_windows
    )
    assert completed.state.search_frontier is not None
    assert completed.state.search_frontier.reached_at >= T0 + timedelta(seconds=300)


def test_window_end_before_gap_horizon_finishes_all_ended() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    window_end = T0 + timedelta(seconds=450)
    now = T0 + timedelta(days=1)
    current = step(
        historical_state(graph, params, window_end=window_end),
        [],
        graph,
        Anchors(),
        params,
        now,
    )
    for _ in range(6):
        current = step(
            current.state,
            [done(probe) for probe in current.probes],
            graph,
            Anchors(),
            params,
            now,
        )
        if current.done:
            break
    assert current.done
    assert current.stop_reason is not None
    assert current.stop_reason.value == "ALL_ENDED"
    assert current.state.search_frontier is not None
    assert current.state.search_frontier.reached_at == window_end


def test_historical_finite_probe_transitions_to_open_and_tracks_duration() -> None:
    graph = SiteGraph(
        cameras={"A": CameraDef(id="A")},
        edges=[],
        blind_nodes=[BlindNodeDef(id="room", borders=["A"])],
    )
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    state = init_state(
        CaseInfo(
            case_id="blind-history",
            target_id="target",
            start_time=T0,
            last_known_zone="room",
            last_known_time=T0,
        ),
        graph,
        params,
    )
    now = T0 + timedelta(seconds=100)
    finite = step(state, [], graph, Anchors(), params, now)
    assert finite.mode == SearchMode.CATCHING_UP
    assert finite.probes and all(probe.t_to is not None for probe in finite.probes)

    live = step(
        finite.state,
        [done(finite.probes[0])],
        graph,
        Anchors(),
        params,
        now,
    )
    assert live.probes and all(probe.t_to is None for probe in live.probes)
    assert all(probe.t_from == now for probe in live.probes)
    assert live.mode == SearchMode.WAITING

    progressed = step(
        live.state,
        [
            ProbeResult(
                probe_id=live.probes[0].probe_id,
                status="DONE",
                processed_duration_s=50,
            )
        ],
        graph,
        Anchors(),
        params,
        now + timedelta(seconds=50),
    )
    assert progressed.state.search_frontier is not None
    assert progressed.state.search_frontier.reached_at == now + timedelta(seconds=50)


def test_new_sighting_resets_frontier_from_observation_time() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    now = T0 + timedelta(days=1)
    issued = step(
        historical_state(graph, params), [], graph, Anchors(), params, now
    )
    sighting_start = T0 + timedelta(seconds=500)
    sighting_end = sighting_start + timedelta(seconds=10)
    sighting = ProbeResult(
        probe_id=issued.probes[0].probe_id,
        status="DONE",
        coverage_ratio=1.0,
        processed_duration_s=(
            issued.probes[0].t_to - issued.probes[0].t_from
        ).total_seconds(),
        tracklets=[
            Tracklet(
                id="new-sighting",
                camera="B",
                t_in=sighting_start,
                t_out=sighting_end,
                bbox_first=(0, 0, 10, 20),
                bbox_last=(5, 0, 10, 20),
            )
        ],
        candidates=[
            Candidate(
                id="new-sighting-candidate",
                tracklet_id="new-sighting",
                score=0.95,
            )
        ],
    )
    updated = step(
        issued.state,
        [sighting],
        graph,
        Anchors(),
        params,
        now,
    )
    assert updated.state.search_frontier is not None
    assert updated.state.search_frontier.last_observed_at == sighting_end
    assert updated.state.search_frontier.reached_at >= sighting_end
    assert updated.state.search_frontier.reached_at <= sighting_end + timedelta(
        seconds=params.historical_shell_s
    )


def test_frontier_json_round_trip_and_step_are_deterministic() -> None:
    graph = outside_graph()
    params = RoutingParams(max_gap_s=900, historical_shell_s=300)
    now = T0 + timedelta(days=1)
    state = historical_state(graph, params)
    before = state.model_dump_json()
    first = step(state, [], graph, Anchors(), params, now)
    second = step(state, [], graph, Anchors(), params, now)
    assert first.model_dump_json() == second.model_dump_json()
    assert state.model_dump_json() == before
    restored = type(first.state).model_validate_json(first.state.model_dump_json())
    assert restored == first.state
