"""Tests for the Open-Meteo client.

Covers the four-model light and regional weather pair from upstream 1f7c9ca,
and the fork's bounded retries, caching, cancellation and original receipts.
Runnable with ``python3 tests/test_openmeteo.py`` or under pytest.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from copy import deepcopy
from unittest.mock import AsyncMock, call, patch


_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

import custom_components.helios_forecast.openmeteo as om  # noqa: E402
from custom_components.helios_forecast.openmeteo import (  # noqa: E402
    build_weather_url,
    cloud_effective,
    fetch_weather,
    parse_cloud_spread,
    parse_light,
    parse_times,
    parse_weather,
    pick_models_for_location,
)

_BASE = "https://api.open-meteo.com/v1/forecast"


def test_pick_models_for_location() -> None:
    # A regional high-res model paired with a global one, matching the card's picker.
    assert pick_models_for_location(48.8566, 2.3522) == ["meteofrance_seamless", "ecmwf_ifs025"]  # Paris
    assert pick_models_for_location(40.0, 140.0) == ["jma_seamless", "ecmwf_ifs025"]  # Japan
    assert pick_models_for_location(0.0, -30.0) == ["ecmwf_ifs025", "gfs_seamless"]  # open ocean fallback


def test_a_country_inside_another_box_keeps_its_own_model_to_its_own_edge() -> None:
    """Korea's box sits entirely inside Japan's. Ranked on centrality alone, the vast box around it
    wins wherever the small one is near its own edge, which is most of a small country: Jeju, on the
    southern edge, was forecast from the Japanese model."""
    for lat, lon in ((33.50, 126.53), (33.25, 126.56), (37.57, 126.98), (35.18, 129.08)):
        assert pick_models_for_location(lat, lon)[0] == "kma_seamless"
    # And the enclosing box still answers for the country it belongs to.
    for lat, lon in ((33.59, 130.40), (34.39, 132.46), (35.68, 139.69)):
        assert pick_models_for_location(lat, lon)[0] == "jma_seamless"


def test_pick_models_resolves_overlapping_boxes() -> None:
    # Korea's box sits entirely inside Japan's; the enclosed box still wins.
    assert pick_models_for_location(37.5665, 126.9780) == ["kma_seamless", "ecmwf_ifs025"]  # Seoul
    # Border overlaps resolve to whichever box the point sits most centrally inside.
    assert pick_models_for_location(50.9, -1.4) == ["ukmo_seamless", "ecmwf_ifs025"]  # Southampton
    assert pick_models_for_location(50.94, 6.96) == ["dwd_icon_seamless", "ecmwf_ifs025"]  # Cologne
    assert pick_models_for_location(47.24, 6.02) == ["meteofrance_seamless", "ecmwf_ifs025"]  # Besançon


def test_weather_url_uses_picker_and_layers() -> None:
    # Everything but the light: pick_models_for_location median, cloud layers.
    got = build_weather_url(48.8566, 2.3522, past_days=0, forecast_days=7)
    assert got == (
        f"{_BASE}?latitude=48.8566&longitude=2.3522"
        "&hourly=cloud_cover_low,cloud_cover_mid,cloud_cover_high,"
        "temperature_2m,wind_speed_10m,snow_depth,snowfall"
        "&models=meteofrance_seamless,ecmwf_ifs025"
        "&past_days=0&forecast_days=7&timezone=UTC"
    )


def test_light_query_and_backfill_have_the_same_bounds_as_the_regional_call():
    light = build_weather_url(48.8566, 2.3522, past_days=60, forecast_days=8, light=True)
    assert "&hourly=shortwave_radiation_instant,diffuse_radiation_instant,cloud_cover&" in light
    assert "&models=ecmwf_ifs025,icon_seamless,gem_seamless,ukmo_seamless&" in light
    assert light.endswith("&past_days=60&forecast_days=8&timezone=UTC")
    assert build_weather_url(48.8566, 2.3522, past_days=60, forecast_days=8, ensemble=True) == light


def test_parse_weather_fuses_models_and_weights_layers() -> None:
    # Two models per layer; each layer is median-fused, then combined into the weighted cover
    # (low + 0.6*mid + 0.2*high). Hour 0 exercises the weighting, hour 1 is low-only.
    payload = {
        "hourly": {
            "time": ["2026-06-11T00:00", "2026-06-11T01:00"],
            "cloud_cover_low_ecmwf_ifs025": [10, 80],
            "cloud_cover_low_gfs_seamless": [30, 100],  # median 20, 90
            "cloud_cover_mid_ecmwf_ifs025": [40, 0],
            "cloud_cover_mid_gfs_seamless": [40, 0],  # median 40, 0
            "cloud_cover_high_ecmwf_ifs025": [50, 0],
            "cloud_cover_high_gfs_seamless": [50, 0],  # median 50, 0
            "shortwave_radiation_instant_ecmwf_ifs025": [0, 100],
            "shortwave_radiation_instant_gfs_seamless": [0, 200],
        }
    }
    w = parse_weather(payload)
    assert w is not None
    assert w.cloud == [54.0, 90.0]  # 20 + 0.6*40 + 0.2*50 = 54 ; 90 + 0 + 0 = 90
    assert w.shortwave == [0.0, 150.0]
    assert w.cloud_spread == [None, None]  # unanswered until the ensemble call overlays a real spread


def test_cloud_effective_weights_and_clamps() -> None:
    # Plain weighted blend, well inside [0, 100].
    assert cloud_effective(20.0, 40.0, 50.0) == 54.0  # 20 + 0.6*40 + 0.2*50
    # Missing layers (None) count as clear, matching the docstring.
    assert cloud_effective(None, None, None) == 0.0
    assert cloud_effective(50.0, None, None) == 50.0
    # Out-of-range inputs are clamped to [0, 100] before weighting.
    assert cloud_effective(-10.0, 40.0, 50.0) == 34.0  # low clamped to 0
    assert cloud_effective(150.0, 0.0, 0.0) == 100.0  # low clamped to 100
    # The weighted sum itself is capped at 100 even if every layer is saturated.
    assert cloud_effective(100.0, 100.0, 100.0) == 100.0


def test_get_json_returns_none_on_timeout() -> None:
    # A stalled connection must not hang the refresh: _get_json degrades to None instead of raising.
    class _HangingResp:
        async def __aenter__(self):
            await asyncio.sleep(1.0)
            return self

        async def __aexit__(self, *exc):
            return False

    class _HangingSession:
        def get(self, url):
            return _HangingResp()

    original_timeout = om._REQUEST_TIMEOUT_S
    om._REQUEST_TIMEOUT_S = 0.01
    try:
        result = asyncio.run(om._get_json(_HangingSession(), "https://example.invalid"))
    finally:
        om._REQUEST_TIMEOUT_S = original_timeout
    assert result is None


def test_get_json_returns_none_on_malformed_body() -> None:
    # A 200 response with a non-JSON content-type (aiohttp raises ContentTypeError) must not raise
    # out of _get_json: it degrades to None like a non-200 or a timeout, so the retry loop recovers.
    class _BadContentTypeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def json(self):
            raise om.ContentTypeError(None, ())

    class _BadContentTypeSession:
        def get(self, url):
            return _BadContentTypeResp()

    result = asyncio.run(om._get_json(_BadContentTypeSession(), "https://example.invalid"))
    assert result is None


def test_get_json_returns_none_on_invalid_json() -> None:
    # A 200 response with a truncated/malformed JSON body (json.JSONDecodeError, a ValueError) must
    # also degrade to None rather than raise.
    class _BadJsonResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    class _BadJsonSession:
        def get(self, url):
            return _BadJsonResp()

    result = asyncio.run(om._get_json(_BadJsonSession(), "https://example.invalid"))
    assert result is None


@patch.object(om.asyncio, "sleep", new=AsyncMock())
def test_fetch_parsed_retries_after_malformed_body() -> None:
    # A malformed-but-200 first attempt must not escape _get_json as an uncaught exception: the
    # retry loop in _fetch_parsed keeps running and recovers on the next, good attempt.

    class _BadThenGoodResp:
        def __init__(self, raise_bad):
            self._raise_bad = raise_bad
            self.status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def json(self):
            if self._raise_bad:
                raise ValueError("bad json")
            return _GOOD_WEATHER

    class _Session:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            return _BadThenGoodResp(raise_bad=self.calls == 1)

    session = _Session()
    result = asyncio.run(om._fetch_parsed(session, "https://example.invalid", parse_weather))
    assert result is not None
    assert session.calls == 2  # first attempt malformed and swallowed, second attempt succeeds


def test_a_payload_carrying_both_cloud_key_families_is_refused() -> None:
    """The aggregate key is a string prefix of the per-layer ones, so a payload with both would be
    read from the wrong arrays. It must be refused, not asserted on: the only caller catches every
    exception, and "no spread this refresh" reads downstream as the models agreeing perfectly."""
    payload = {
        "hourly": {
            "time": ["2026-01-01T00:00"],
            "cloud_cover_member01": [40.0],
            "cloud_cover_low_member01": [10.0],
        }
    }
    assert parse_cloud_spread(payload) is None


def test_parse_cloud_spread() -> None:
    # From an ensemble payload: per-hour stdev of cloud across the models, with its own times.
    payload = {
        "hourly": {
            "time": ["2026-06-11T00:00", "2026-06-11T01:00"],
            "cloud_cover_ecmwf_ifs025": [10, 80],
            "cloud_cover_gfs_seamless": [30, 80],
        }
    }
    res = parse_cloud_spread(payload)
    assert res is not None
    times, spread = res
    assert len(times) == 2
    assert spread[0] > 0  # models disagree at hour 0
    assert spread[1] == 0.0  # models agree at hour 1
    assert parse_cloud_spread({"hourly": {"time": [], "cloud_cover": []}}) is None


def test_the_light_is_the_mean_of_the_models_that_answered() -> None:
    light = parse_light(
        {
            "hourly": {
                "time": ["2026-06-11T10:00", "2026-06-11T11:00", "2026-06-11T12:00", "2026-06-11T13:00"],
                "shortwave_radiation_instant_ecmwf_ifs025": [400.0, 500.0, 600.0, None],
                "shortwave_radiation_instant_icon_seamless": [200.0, 100.0, None, None],
                "diffuse_radiation_instant_ecmwf_ifs025": [100.0, 100.0, 50.0, None],
                "diffuse_radiation_instant_icon_seamless": [140.0, None, 80.0, None],
                "cloud_cover_ecmwf_ifs025": [40.0, 60.0, 10.0, None],
                "cloud_cover_icon_seamless": [60.0, 60.0, None, None],
            }
        }
    )
    assert light is not None
    # At 11 and 12 the second model gives one figure of the two: a total of one sky and the diffuse of another.
    assert light.shortwave == [300.0, 500.0, 600.0, None]
    assert light.diffuse == [120.0, 100.0, 50.0, None]
    # One model alone does not agree with anybody.
    assert light.cloud_spread == [10.0, 0.0, None, None]


def test_no_light_at_all_is_no_answer() -> None:
    assert parse_light({}) is None
    assert parse_light({"hourly": {"time": ["2026-06-11T10:00"], "shortwave_radiation_instant": [None]}}) is None


def test_parse_times_are_utc() -> None:
    times = parse_times(["2026-06-11T00:00", "2026-06-11T12:00"])
    assert times[0] == datetime(2026, 6, 11, 0, tzinfo=timezone.utc)
    assert times[1] == datetime(2026, 6, 11, 12, tzinfo=timezone.utc)


def test_parse_weather_maps_all_series() -> None:
    # Single-model response (bare keys): the weighted cover from the layers, instant irradiance passed through.
    payload = {
        "hourly": {
            "time": ["2026-06-11T00:00", "2026-06-11T01:00"],
            "cloud_cover_low": [10, 20],
            "cloud_cover_mid": [0, 0],
            "cloud_cover_high": [0, 0],
            "shortwave_radiation_instant": [0, 5],
            "direct_radiation_instant": [0, 3],
            "diffuse_radiation_instant": [0, 2],
            "temperature_2m": [12.0, 11.5],
            "wind_speed_10m": [8.0, 9.0],
            "snow_depth": [0.0, 0.0],
        }
    }
    w = parse_weather(payload)
    assert w is not None
    assert len(w.times) == 2
    assert w.cloud == [10.0, 20.0]  # low only, mid/high clear
    assert w.shortwave == [0, 5]
    assert w.direct == [0, 3]
    assert w.diffuse == [0, 2]
    assert w.temp == [12.0, 11.5]
    assert w.wind == [8.0, 9.0]
    assert w.snow == [0.0, 0.0]


def test_parse_weather_none_when_empty() -> None:
    assert parse_weather({}) is None
    assert parse_weather({"hourly": {"time": [], "cloud_cover_low": []}}) is None
    assert parse_weather({"hourly": {"time": ["2026-06-11T00:00"], "cloud_cover_low": []}}) is None


_GOOD_WEATHER = {
    "hourly": {
        "time": ["2026-06-11T10:00", "2026-06-11T11:00"],
        "cloud_cover_low": [50.0, 60.0],
        "temperature_2m": [15.0, 16.0],
        "wind_speed_10m": [3.0, 4.0],
        "snow_depth": [0.0, 0.0],
    }
}


class _FakeResp:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._payload


def _is_light_url(url: str) -> bool:
    return "&hourly=shortwave_radiation_instant," in url


class _FakeSession:
    """Serves two independent scripted response queues, one per request, routed by URL rather than by
    call order: both are fired together, so their calls can interleave in either order."""

    def __init__(self, rest_responses, light_responses):
        self._rest = list(rest_responses)
        self._light = list(light_responses)
        self.rest_calls = 0
        self.light_calls = 0

    def get(self, url):
        if _is_light_url(url):
            self.light_calls += 1
            return self._light.pop(0)
        self.rest_calls += 1
        return self._rest.pop(0)


_GOOD_LIGHT = {
    "hourly": {
        "time": ["2026-06-11T10:00", "2026-06-11T11:00"],
        "shortwave_radiation_instant_ecmwf_ifs025": [100.0, 200.0],
        "shortwave_radiation_instant_icon_seamless": [300.0, 400.0],
        "diffuse_radiation_instant_ecmwf_ifs025": [50.0, 60.0],
        "diffuse_radiation_instant_icon_seamless": [70.0, 80.0],
        "cloud_cover_ecmwf_ifs025": [40.0, 60.0],
        "cloud_cover_icon_seamless": [60.0, 60.0],
    }
}


def _refused():
    return [_FakeResp(500, None), _FakeResp(500, None), _FakeResp(500, None)]


@patch.object(om.asyncio, "sleep", new=AsyncMock())
def test_fetch_weather_lays_the_light_on_the_rest() -> None:
    # The rest: empty, non-200, then good. The light answers at once.
    session = _FakeSession(
        [_FakeResp(200, {"hourly": {}}), _FakeResp(429, None), _FakeResp(200, _GOOD_WEATHER)],
        [_FakeResp(200, _GOOD_LIGHT)],
    )
    result = asyncio.run(fetch_weather(session, 1.0, 2.0))
    assert result is not None
    assert result.cloud == [50.0, 60.0]  # weighted cover, low-only here
    assert result.shortwave == [200.0, 300.0]
    assert result.diffuse == [60.0, 70.0]
    assert result.direct == [140.0, 230.0]  # what is left of the total
    assert result.cloud_spread == [10.0, 0.0]
    assert (session.rest_calls, session.light_calls) == (3, 1)


@patch.object(om.asyncio, "sleep", new=AsyncMock())
def test_fetch_weather_is_none_when_either_half_is_missing() -> None:
    """The caller then stands in with the weather it holds. A forecast without its light would be the clear
    sky dimmed by a cloud cover, published as if nothing had happened."""
    for rest, light in (
        (_refused(), [_FakeResp(200, _GOOD_LIGHT)]),
        ([_FakeResp(200, _GOOD_WEATHER)], _refused()),
        (_refused(), _refused()),
    ):
        session = _FakeSession(rest, light)
        assert asyncio.run(fetch_weather(session, 1.0, 2.0)) is None
        assert max(session.rest_calls, session.light_calls) == 3  # _RETRY_ATTEMPTS


def test_hours_the_light_does_not_reach_have_none() -> None:
    weather, light = parse_weather(_GOOD_WEATHER), om.parse_light(_GOOD_LIGHT)
    assert weather is not None and light is not None
    late = om.Light(light.times[1:], light.shortwave[1:], light.diffuse[1:], light.cloud_spread[1:])
    joined = om.with_light(weather, late)
    assert (joined.shortwave, joined.direct, joined.cloud_spread) == ([None, 300.0], [None, 230.0], [None, 0.0])


def test_fetch_weather_sends_its_two_requests_together() -> None:
    # Both requests hit independent endpoints. Each response only unblocks once both requests have
    # started, so this deadlocks (and the wait_for below times out) if fetch_weather awaited them
    # one after another instead of concurrently.
    class _Gate:
        def __init__(self):
            self._arrivals = 0
            self._both_arrived = asyncio.Event()

        async def arrive(self):
            self._arrivals += 1
            if self._arrivals >= 2:
                self._both_arrived.set()
            await asyncio.wait_for(self._both_arrived.wait(), timeout=0.3)

    class _GatedResp:
        def __init__(self, gate, payload):
            self._gate = gate
            self._payload = payload
            self.status = 200

        async def __aenter__(self):
            await self._gate.arrive()
            return self

        async def __aexit__(self, *exc):
            return False

        async def json(self):
            return self._payload

    class _GatedSession:
        def __init__(self, gate):
            self._gate = gate

        def get(self, url):
            payload = _GOOD_LIGHT if _is_light_url(url) else _GOOD_WEATHER
            return _GatedResp(self._gate, payload)

    result = asyncio.run(fetch_weather(_GatedSession(_Gate()), 1.0, 2.0))
    assert result is not None
    assert result.cloud == [50.0, 60.0]
    assert result.cloud_spread == [10.0, 0.0]


def test_retry_spacing_is_widened_and_stops_after_three_attempts() -> None:
    sleeps = AsyncMock()
    fetch = AsyncMock(return_value=None)
    with (
        patch.object(om, "_get_json", fetch),
        patch.object(om.asyncio, "sleep", sleeps),
        patch.object(om.random, "uniform", side_effect=lambda low, high: low) as jitter,
    ):
        result = asyncio.run(om._fetch_parsed(object(), "https://example.invalid", lambda data: data))
    assert result is None
    assert fetch.await_count == 3
    assert jitter.call_args_list == [call(6.0, 12.0), call(16.0, 24.0)]
    assert sleeps.await_args_list == [call(6.0), call(16.0)]


def test_success_does_not_wait_and_cancellation_is_not_retried() -> None:
    for response in ({"valid": True}, asyncio.CancelledError()):
        fetch = (
            AsyncMock(side_effect=response) if isinstance(response, BaseException) else AsyncMock(return_value=response)
        )
        sleeps = AsyncMock()
        with patch.object(om, "_get_json", fetch), patch.object(om.asyncio, "sleep", sleeps):
            try:
                result = asyncio.run(om._fetch_parsed(object(), "https://example.invalid", lambda data: data))
            except asyncio.CancelledError:
                assert isinstance(response, asyncio.CancelledError)
            else:
                assert result is not None and result[0] == response
        assert fetch.await_count == 1
        sleeps.assert_not_awaited()


def test_weather_cache_preserves_original_receipt():
    async def run():
        session = _FakeSession([_FakeResp(200, _GOOD_WEATHER)], [_FakeResp(200, _GOOD_LIGHT)])
        first = await fetch_weather(session, 1.0, 2.0)
        second = await fetch_weather(session, 1.0, 2.0)
        assert first is not None and second is not None
        assert first.received_at is not None
        assert first.received_at == second.received_at
        assert first.retrieval == "network"
        assert second.retrieval == "cache"
        assert first.receipts == second.receipts
        assert len(first.receipts) == 2
        assert first is not second

    asyncio.run(run())


def test_only_same_model_valid_pairs_count_and_diffuse_is_clamped_per_model():
    h = deepcopy(_GOOD_LIGHT["hourly"])
    h.update(
        {
            "shortwave_radiation_instant_gem_seamless": [20, True],
            "diffuse_radiation_instant_gem_seamless": [40, 20],
            "shortwave_radiation_instant_ukmo_seamless": [60, 30],
            "diffuse_radiation_instant_ukmo_seamless": [10, None],
            "shortwave_radiation_instant_other": [900, 900],
            "diffuse_radiation_instant_other": [300, 300],
            "shortwave_radiation_instant": [600, 600],
            "diffuse_radiation_instant": [200, 200],
            "cloud_cover_high_ecmwf_ifs025": [100, 40],
        }
    )
    light = parse_light({"hourly": h})
    assert light is not None
    assert light.shortwave == [120, 300]
    assert light.diffuse == [37.5, 70]
    assert light.cloud_spread == [10, 0]


def test_snowfall_is_a_regional_median_and_missing_is_preserved():
    h = deepcopy(_GOOD_WEATHER["hourly"])
    h.update(
        {"snowfall_ecmwf_ifs025": [1, None], "snowfall_dwd_icon_seamless": [2, None], "cloud_cover_low": [0, None]}
    )
    w = parse_weather({"hourly": h})
    assert w is not None
    assert w.snowfall == [1.5, None]
    assert w.snow == [0, 0]
    assert w.cloud == [0, None]


@patch.object(om.asyncio, "sleep", new=AsyncMock())
def test_failed_pair_never_supplies_a_half_to_the_next_request():
    async def run():
        revised = deepcopy(_GOOD_WEATHER)
        revised["hourly"]["temperature_2m"][0] = 9
        session = _FakeSession(
            [_FakeResp(200, _GOOD_WEATHER), _FakeResp(200, revised)],
            [*_refused(), _FakeResp(200, _GOOD_LIGHT)],
        )
        assert await fetch_weather(session, 1, 2) is None
        result = await fetch_weather(session, 1, 2)
        assert result is not None and result.temp[0] == 9
        assert (session.rest_calls, session.light_calls) == (2, 4)

    asyncio.run(run())


def test_retry_across_midnight_cannot_bind_two_different_timelines():
    light = deepcopy(_GOOD_LIGHT)
    light["hourly"]["time"] = ["2026-06-11T11:00", "2026-06-11T12:00"]
    session = _FakeSession([_FakeResp(200, _GOOD_WEATHER)], [_FakeResp(200, light)])
    assert asyncio.run(fetch_weather(session, 1, 2)) is None


def test_pair_concurrency_provenance_and_independent_copies():
    from custom_components.helios_forecast.provenance import digest

    async def run():
        session = _FakeSession([_FakeResp(200, _GOOD_WEATHER)], [_FakeResp(200, _GOOD_LIGHT)])
        first, second = await asyncio.gather(fetch_weather(session, 1, 2), fetch_weather(session, 1, 2))
        assert first is not None and second is not None
        assert (session.rest_calls, session.light_calls) == (1, 1)
        assert {first.retrieval, second.retrieval} == {"network", "cache"}
        assert first.received_at == min(datetime.fromisoformat(r["received_at"]) for r in first.receipts)
        assert [(r["role"], r["payload_sha256"]) for r in first.receipts] == [
            ("regional", digest(_GOOD_WEATHER)),
            ("light", digest(_GOOD_LIGHT)),
        ]
        first.receipts.clear()
        first.snowfall[0] = 42
        assert len(second.receipts) == 2 and second.snowfall[0] is None

    asyncio.run(run())


def test_http_cache_cannot_promote_an_old_prediction_to_a_settled_hour():
    async def run():
        session = _FakeSession([_FakeResp(200, _GOOD_WEATHER)] * 2, [_FakeResp(200, _GOOD_LIGHT)] * 2)
        with patch.object(om, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = [
                datetime(2026, 6, 11, 10, 59, tzinfo=timezone.utc),
                datetime(2026, 6, 11, 11, 0, tzinfo=timezone.utc),
            ]
            for _ in range(2):
                result = await fetch_weather(session, 1, 2)
                assert result is not None and result.retrieval == "network"
        assert (session.rest_calls, session.light_calls) == (2, 2)

    asyncio.run(run())


@patch.object(om.asyncio, "sleep", new=AsyncMock())
def test_invalid_utc_grids_are_rejected_before_receipt_or_cache():
    duplicate = deepcopy(_GOOD_LIGHT)
    duplicate["hourly"]["time"] = ["2026-06-11T10:00"] * 2
    reversed_grid = deepcopy(_GOOD_LIGHT)
    reversed_grid["hourly"]["time"].reverse()
    session = _FakeSession(
        [_FakeResp(200, _GOOD_WEATHER)],
        [_FakeResp(200, body) for body in (duplicate, reversed_grid, dict(_GOOD_LIGHT, utc_offset_seconds=3600))],
    )
    assert asyncio.run(fetch_weather(session, 1, 2)) is None
    assert (session.rest_calls, session.light_calls) == (1, 3)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all openmeteo tests passed")
