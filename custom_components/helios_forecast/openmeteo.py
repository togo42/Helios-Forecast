"""Open-Meteo client.

Thin transport over ``/v1/forecast``, in two calls. The first carries the light
(``shortwave_radiation_instant``, ``diffuse_radiation_instant``) from four independent
global models, averaged: that is what decides the forecast, and four models are wrong
together less often than two. Their ``cloud_cover`` comes along to say how far they
disagree, a forecast-uncertainty signal. The second carries the rest, the cloud layers
(``cloud_cover_low/mid/high``, fused into one weighted cover), ``temperature_2m``,
``wind_speed_10m``, ``snow_depth``, ``snowfall``, as the per-hour median across
``pick_models_for_location`` (a regional high-resolution model paired with a global one).
Both are needed. Together they weigh what the two calls they replace did.

No unit parameters are sent, so Open-Meteo returns its defaults (W/m2 for
irradiance, degC, snow depth in metres, snowfall in centimetres). URL construction and parsing are pure
functions, testable without a network or aiohttp; the async fetchers take a
caller-provided session (HA's shared aiohttp client).
"""

from __future__ import annotations

import asyncio
import math
import random
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, List, Optional, TypeVar

from .weather_transport import coalesced_fetch
from .provenance import http_receipt

if TYPE_CHECKING:
    from aiohttp import ClientSession

try:
    from aiohttp import ContentTypeError
except ImportError:  # aiohttp is not installed in the pure-python test env; only used for isinstance checks

    class ContentTypeError(Exception):  # type: ignore[no-redef]
        pass


_BASE_URL = "https://api.open-meteo.com/v1/forecast"

_T = TypeVar("_T")

# Open-Meteo occasionally answers a valid request with a non-200 or an empty payload.
# Wider jittered retries can outlast a brief overload; bounded attempts still return
# to last-good reuse during a prolonged outage.
_RETRY_ATTEMPTS = 3
_RETRY_DELAYS_S = ((6.0, 12.0), (16.0, 24.0))
# Per-request timeout. Without it a stalled connection could hang a refresh indefinitely and leave a
# config entry's sensors unavailable until a manual update_entity; a timeout instead becomes a None
# result that the retry + last-good-reuse path recovers from.
_REQUEST_TIMEOUT_S = 30

# ReikanYsora/Helios-Forecast 1f7c9ca, adapted for paired transport and provenance.
WEATHER_HOURLY = "cloud_cover_low,cloud_cover_mid,cloud_cover_high,temperature_2m,wind_speed_10m,snow_depth,snowfall"
LIGHT_HOURLY = "shortwave_radiation_instant,diffuse_radiation_instant,cloud_cover"
LIGHT_MODELS = ("ecmwf_ifs025", "icon_seamless", "gem_seamless", "ukmo_seamless")


# Regional high-resolution model (paired with a global one for the median) and its coverage box, per
# area: (model, lat_min, lat_max, lon_min, lon_max).
_REGIONAL_MODELS: tuple[tuple[str, float, float, float, float], ...] = (
    ("meteofrance_seamless", 41.3, 51.2, -5.5, 8.5),  # France + Corsica (AROME 1.3 km)
    ("ukmo_seamless", 49.5, 61.0, -10.5, 2.0),  # UK & Ireland (UKMO 2 km)
    ("dwd_icon_seamless", 46.0, 56.0, 5.0, 22.0),  # Central Europe (ICON-D2 2 km)
    ("italia_meteo_arpae_icon_2i", 36.5, 47.0, 10.0, 18.5),  # Italy
    ("metno_seamless", 54.5, 71.5, 4.0, 32.0),  # Nordics (MET Nordic 1 km)
    ("gfs_seamless", 24.5, 49.5, -125.0, -66.5),  # CONUS (HRRR via gfs_seamless)
    ("kma_seamless", 33.0, 38.7, 125.0, 129.7),  # Korea (box enclosed by Japan), Jeju to the DMZ
    ("jma_seamless", 24.0, 46.0, 122.0, 146.0),  # Japan (JMA MSM 5 km)
    ("bom_access_global", -47.5, -10.0, 112.0, 179.0),  # Australia & NZ (BOM ACCESS-G)
)


def _encloses(outer: tuple, inner: tuple) -> bool:
    """Whether `outer`'s box wholly contains `inner`'s, the two being different boxes."""
    _, o_lat_min, o_lat_max, o_lon_min, o_lon_max = outer
    _, i_lat_min, i_lat_max, i_lon_min, i_lon_max = inner
    return outer is not inner and (
        o_lat_min <= i_lat_min and i_lat_max <= o_lat_max and o_lon_min <= i_lon_min and i_lon_max <= o_lon_max
    )


# The coverage boxes overlap: national borders are fuzzy, so eastern France also falls in the
# Central-Europe box and southern England in the France box, while Korea's box sits entirely inside
# Japan's. Two rules, in order. A box that wholly contains another candidate is dropped, because the
# narrower one is the more specific answer wherever both apply. Among what is left, keep the box the
# point sits most centrally inside, as a fraction of that box's own size, which settles a border
# overlap without depending on declaration order. Centrality alone could not do the enclosed case:
# near the small box's own edge the vast box around it scores higher, and Jeju, on the southern edge
# of the Korea box, was forecast from the Japanese model. Anywhere uncovered falls back to two
# independent global models, whose median beats either alone.
def pick_models_for_location(lat: float, lon: float) -> list[str]:
    """Model set for the weather request: the most central regional model plus a global one, or two globals."""
    GLOBAL = "ecmwf_ifs025"
    inside = [box for box in _REGIONAL_MODELS if box[1] <= lat <= box[2] and box[3] <= lon <= box[4]]
    candidates = [box for box in inside if not any(_encloses(box, other) for other in inside)]
    best: str | None = None
    best_score = float("-inf")
    for model, lat_min, lat_max, lon_min, lon_max in candidates:
        # Distance to the nearest edge as a fraction of the box's extent (0 on an edge, 0.5 dead centre).
        score = min(
            (lat - lat_min) / (lat_max - lat_min),
            (lat_max - lat) / (lat_max - lat_min),
            (lon - lon_min) / (lon_max - lon_min),
            (lon_max - lon) / (lon_max - lon_min),
        )
        if score > best_score:
            best_score = score
            best = model
    if best is not None:
        return [best, GLOBAL]
    return [GLOBAL, "gfs_seamless"]  # elsewhere: two globals


@dataclass(frozen=True)
class WeatherSeries:
    """Parallel hourly arrays, times are UTC-aware datetimes. Values are the
    per-hour mean across LIGHT_MODELS for the light, the per-hour median across
    pick_models_for_location for the rest."""

    times: list[datetime]
    cloud: list[float | None]  # weighted cover % (low + 0.6*mid + 0.2*high), unknown if all layers missing
    shortwave: list[float | None]  # GHI, W/m2 (instant)
    direct: list[float | None]  # W/m2 on the horizontal
    diffuse: list[float | None]  # W/m2 on the horizontal
    temp: list[float]  # degC
    wind: list[float]  # Open-Meteo default (km/h)
    snow: list[float]  # snow depth on the ground, metres
    # Per-hour standard deviation of cloud cover across LIGHT_MODELS (model disagreement). Read as a
    # forecast-uncertainty signal by the reliability index.
    # None where the models said nothing about an hour, never 0.0: a missing answer is not the
    # models agreeing perfectly, and the reliability index reads this as agreement.
    cloud_spread: list[Optional[float]] = field(default_factory=list)
    # The original successful HTTP receipt, retained across cache copies.
    received_at: datetime | None = None
    retrieval: str = "unknown"
    receipts: list[dict[str, Any]] = field(default_factory=list)
    # Snowfall during the hour ending at the timestamp, in cm (depth above is in metres).
    snowfall: list[float | None] = field(default_factory=list)


def build_weather_url(
    lat: float, lon: float, *, past_days: int = 0, forecast_days: int = 7, light: bool = False, ensemble: bool = False
) -> str:
    """Regional weather or four-model radiation. The old ensemble keyword selects the latter."""
    light = light or ensemble
    models = ",".join(LIGHT_MODELS if light else pick_models_for_location(lat, lon))
    hourly = LIGHT_HOURLY if light else WEATHER_HOURLY
    return (
        f"{_BASE_URL}"
        f"?latitude={lat:.4f}"
        f"&longitude={lon:.4f}"
        f"&hourly={hourly}"
        f"&models={models}"
        f"&past_days={past_days}&forecast_days={forecast_days}&timezone=UTC"
    )


def parse_times(time_strs: list[str]) -> list[datetime]:
    """Open-Meteo ``timezone=UTC`` stamps ('YYYY-MM-DDTHH:MM') to UTC datetimes.

    The stamps carry no offset and are wall-clock UTC, hence the explicit tzinfo.
    """
    times = [datetime.fromisoformat(s) for s in time_strs]
    if any(t.minute or t.second or t.microsecond or (t.tzinfo and t.utcoffset()) for t in times):
        raise ValueError("Weather timestamps must be whole UTC hours")
    times = [t.replace(tzinfo=timezone.utc) for t in times]
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("Weather timestamps must be strictly increasing")
    return times


def _model_arrays(hourly: dict[str, Any], base: str) -> List[list]:
    """Every per-model array for ``base``: the bare key (single-model response) and any
    ``base_<model>`` variants (multi-model response)."""
    out: List[list] = []
    prefix = base + "_"
    for key, val in hourly.items():
        if (key == base or key.startswith(prefix)) and isinstance(val, list):
            out.append(val)
    return out


def _finite_at(arrays: List[list], i: int) -> List[float]:
    vals: List[float] = []
    for a in arrays:
        if i < len(a):
            v = a[i]
            if type(v) in (int, float) and math.isfinite(v):
                vals.append(float(v))
    return vals


def _median(vals: List[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    m = n // 2
    return s[m] if n % 2 else (s[m - 1] + s[m]) / 2.0


def _stdev(vals: List[float]) -> Optional[float]:
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    return (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5


def _clamp_pct(v: Optional[float]) -> float:
    """A cloud-layer percentage clamped to [0, 100]; missing / non-finite reads as 0 (clear)."""
    if v is None or not math.isfinite(v):
        return 0.0
    return max(0.0, min(100.0, v))


def cloud_effective(low: Optional[float], mid: Optional[float], high: Optional[float]) -> float:
    """One weighted cover from the three layers: low cloud attenuates far more than high cirrus. Each layer is clamped to [0, 100] first; missing layers count as clear."""
    return min(100.0, _clamp_pct(low) + 0.6 * _clamp_pct(mid) + 0.2 * _clamp_pct(high))


def parse_weather(payload: dict[str, Any]) -> WeatherSeries | None:
    """Build a WeatherSeries from an Open-Meteo payload, fusing the picker models to the per-hour
    median and the three cloud layers into one weighted cover. Returns None when there are no
    timestamps or no cloud layers. Works for a single-model response too (median of one = the value)."""
    hourly = payload.get("hourly") or {}
    time_strs = hourly.get("time") or []
    low_arrays = _model_arrays(hourly, "cloud_cover_low")
    if not time_strs or not any(low_arrays):
        return None
    n = len(time_strs)

    def fuse(base: str) -> list:
        arrays = _model_arrays(hourly, base)
        return [_median(_finite_at(arrays, i)) for i in range(n)]

    # Median each layer across models first, then combine into the weighted cover.
    # Never present a completely missing cloud observation as a clear sky.
    low, mid, high = fuse("cloud_cover_low"), fuse("cloud_cover_mid"), fuse("cloud_cover_high")
    cloud = [cloud_effective(a, b, c) if (a, b, c) != (None, None, None) else None for a, b, c in zip(low, mid, high)]
    if not any(v is not None for v in cloud):
        return None

    return WeatherSeries(
        times=parse_times(time_strs),
        cloud=cloud,
        shortwave=fuse("shortwave_radiation_instant"),
        direct=fuse("direct_radiation_instant"),
        diffuse=fuse("diffuse_radiation_instant"),
        temp=fuse("temperature_2m"),
        wind=fuse("wind_speed_10m"),
        snow=fuse("snow_depth"),
        snowfall=fuse("snowfall"),
        cloud_spread=[None] * n,
    )


def parse_cloud_spread(payload: dict[str, Any]) -> tuple[list[datetime], list[float | None]] | None:
    """Standard deviation over aggregate clouds, undefined with fewer than two observations."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time")
    if not times or any(k.startswith(("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")) for k in hourly):
        return None
    arrays = _model_arrays(hourly, "cloud_cover")
    if not any(arrays):
        return None
    return parse_times(times), [_stdev(_finite_at(arrays, i)) for i in range(len(times))]


@dataclass(frozen=True)
class Light:
    """The first request, read: the light and how far the models disagree on the cloud, hour by hour."""

    times: list[datetime]
    shortwave: list[float | None]
    diffuse: list[float | None]
    cloud_spread: list[float | None]


def parse_light(payload: dict[str, Any]) -> Light | None:
    """The light from its payload, averaged over the models that answered each hour, or None when unusable.

    A model counts for an hour only with both of its figures: its total set against another one's diffuse would
    be a sky nobody forecast. The spread is the standard deviation of the cloud cover across the models, None
    where fewer than two spoke.
    """
    hourly = payload.get("hourly") or {}
    time_strs = hourly.get("time") or []
    # Accept a standalone single-model capture, but never count an unsuffixed
    # aggregate as an additional model in a multi-model response.
    suffixes = [f"_{m}" for m in LIGHT_MODELS]
    if not any(k.startswith("shortwave_radiation_instant_") for k in hourly):
        suffixes = [""]
    pairs = []
    clouds = []
    for suffix in suffixes:
        total = hourly.get("shortwave_radiation_instant" + suffix)
        scattered = hourly.get("diffuse_radiation_instant" + suffix)
        cloud = hourly.get("cloud_cover" + suffix)
        if isinstance(total, list) and isinstance(scattered, list):
            pairs.append((total, scattered))
        if isinstance(cloud, list):
            clouds.append(cloud)
    shortwave: list[float | None] = []
    diffuse: list[float | None] = []
    for i in range(len(time_strs)):
        both = [
            v for v in (_finite_at([total, scattered], i) for total, scattered in pairs) if len(v) == 2 and min(v) >= 0
        ]
        shortwave.append(sum(v[0] for v in both) / len(both) if both else None)
        diffuse.append(sum(min(v) for v in both) / len(both) if both else None)
    if not any(v is not None for v in shortwave):
        return None
    spread = [_stdev(_finite_at(clouds, i)) for i in range(len(time_strs))]
    return Light(times=parse_times(time_strs), shortwave=shortwave, diffuse=diffuse, cloud_spread=spread)


def with_light(series: WeatherSeries, light: Light) -> WeatherSeries:
    """``series`` with the light laid on its own hours, None where the light says nothing."""
    at = {t: i for i, t in enumerate(light.times)}
    rows = [at.get(t) for t in series.times]
    shortwave = [None if i is None else light.shortwave[i] for i in rows]
    diffuse = [None if i is None else light.diffuse[i] for i in rows]
    return replace(
        series,
        shortwave=shortwave,
        diffuse=diffuse,
        direct=[None if g is None or d is None else g - d for g, d in zip(shortwave, diffuse)],
        cloud_spread=[None if i is None else light.cloud_spread[i] for i in rows],
    )


async def _get_json(session: ClientSession, url: str) -> Optional[dict]:
    """GET ``url`` as JSON once. None on a non-200, a timeout, or a malformed/non-JSON 200 body, so
    the caller's retry + last-good-reuse path recovers instead of a stalled or garbled response
    hanging or failing the whole refresh. Other transport errors propagate and become an
    UpdateFailed, retried on the next cycle."""
    try:
        async with asyncio.timeout(_REQUEST_TIMEOUT_S):
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                try:
                    return await resp.json()
                except (ContentTypeError, ValueError):
                    return None
    except TimeoutError:
        return None


async def _fetch_parsed(
    session: ClientSession, url: str, parser: Callable[[dict[str, Any]], Optional[_T]]
) -> tuple[_T, dict[str, Any]] | None:
    """Retry each missing or malformed response independently within its original budget."""
    for attempt in range(_RETRY_ATTEMPTS):
        payload = await _get_json(session, url)
        if isinstance(payload, dict) and payload.get("utc_offset_seconds", 0) == 0:
            try:
                result = parser(payload)
            except (TypeError, AttributeError, ValueError, OverflowError):
                result = None
            if result is not None:
                return result, http_receipt(payload)
        if attempt + 1 < _RETRY_ATTEMPTS:
            await asyncio.sleep(random.uniform(*_RETRY_DELAYS_S[attempt]))
    return None


async def _fetch_pair(session: ClientSession, regional_url: str, light_url: str) -> WeatherSeries | None:
    """Settle both requests even if one raises. Never publish or cache just one response."""
    regional, light = await asyncio.gather(
        _fetch_parsed(session, regional_url, parse_weather),
        _fetch_parsed(session, light_url, parse_light),
        return_exceptions=True,
    )
    if isinstance(regional, BaseException):
        raise regional
    if isinstance(light, BaseException):
        raise light
    if regional is None or light is None:
        return None
    series, regional_receipt = regional
    radiation, light_receipt = light
    if series.times != radiation.times:
        # A retry crossing UTC midnight can put the two requests on different days.
        # Binding both receipts to a row returned by only one would misstate history.
        return None
    receipts = [dict(regional_receipt, role="regional"), dict(light_receipt, role="light")]
    return replace(
        with_light(series, radiation),
        received_at=min(datetime.fromisoformat(r["received_at"]) for r in receipts),
        receipts=receipts,
        retrieval="network",
    )


async def fetch_weather(
    session: ClientSession,
    lat: float,
    lon: float,
    *,
    past_days: int = 0,
    forecast_days: int = 7,
) -> WeatherSeries | None:
    """Coalesce a complete weather pair. A failed half cannot become a later pair's input."""
    regional_url = build_weather_url(lat, lon, past_days=past_days, forecast_days=forecast_days)
    light_url = build_weather_url(lat, lon, past_days=past_days, forecast_days=forecast_days, light=True)
    # A cached forecast must not be reclassified as history at an hour boundary.
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return await coalesced_fetch(
        session,
        (regional_url, light_url),
        (parse_weather, parse_light, hour),
        lambda: _fetch_pair(session, regional_url, light_url),
        on_reuse=lambda value: replace(value, retrieval="cache"),
    )
