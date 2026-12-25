# Shared weather requests

## Paired inputs in 2026.12.0rc1

The fork uses the weather model from [Helios 2026.12.0](https://github.com/ReikanYsora/Helios-Forecast/blob/1f7c9ca0e3ca74e215e12a352dedf7c8a4b32d5b/custom_components/helios_forecast/openmeteo.py).
Each update runs two concurrent Open-Meteo requests over the same UTC window.

- Regional and global picker models supply low, middle and high cloud layers,
  air temperature (°C), wind (km/h), ground snow depth (m) and snowfall in the
  hour ending at each timestamp (cm). Each field takes the median of available
  values. A completely missing cloud observation stays unknown.
- ECMWF IFS, ICON, GEM and UKMO supply instantaneous global and diffuse
  horizontal irradiance (W/m²) and total cloud cover. A model contributes to an
  hour's radiation only with both finite, nonnegative readings. Diffuse is capped
  at total within that model, then each component is averaged across contributing
  models. Direct horizontal irradiance is the difference of the means. With no
  pairs, all three values are absent. Cloud spread needs at least two cloud
  readings. Zero spread means agreement.

Both responses must succeed and have identical, ordered UTC hour stamps.
A whole missing light request, exhausted retry or mismatched window cannot
produce a partial cache entry. The previous spread-only request is replaced.
The regional request contains seven variables over two models, the light request
three variables over four. No extra call is made for snow or spread.

The same running event loop, session object, URL pair and parsers share one
operation, including each half's bounded retries. Successful parsed values are
reused for at most 300 monotonic seconds within the same UTC hour. This prevents
a cached forecast from becoming an observation across the hour boundary.
Each consumer receives a deep copy. None, errors and cancellation are not cached.
Cancelling one waiter preserves another; cancelling the last waiter cancels and
awaits owned work. Completed cache entries are bounded to 32, independent of live
requests. The existing HA service response and seven weather statistic keys
stay unchanged. The internal `WeatherSeries` appends an optional `snowfall` array
after the previous positional fields. Direct callers of `fetch_weather` obtain
the merged series. URL builder callers can select the light request with
`light=True` or the legacy `ensemble=True` keyword.

Checks: concurrent duplicates, parser/session/URL separation, copied mutable lists,
expiry boundary, failure then success, exceptions, one/all waiter cancellation.

## Historical reuse

The optional `WeatherHistory` path is per config entry. The coordinator initially requests
60 past UTC days and eight forecast UTC days. Later refreshes request one past
UTC day and eight forecast days, replacing every returned row including `None`.
This repairs at least the existing six-hour archive overlap. Older rows are reused;
missing timestamps outside the recent window trigger a full bounded backfill, at
most once per 24 hours, including failed attempts. Missing individual variables do
not cause repeated historical downloads. Provider revisions older than the recent
window are not periodically refetched unless a historical hour is missing.

If the large backfill fails, a short request may supply a usable real forecast
with incomplete learning history. Its missing past is not filled. Backfill attempts
retain the existing bounded HTTP timeout/retry policy; no cold-start latency bound
or complete forecast availability during provider outages is promised. Cancellation
propagates and launches no short-request fallback. The latest failed/empty short
request leaves the existing coordinator last-good behavior intact for the same
weather identity; a changed identity cannot reuse the previous site's series.

History identity binds the four-decimal API coordinates, resolved regional and light
models, variables, and explicit parser/schema revision. Reuse keeps at most 60 full
UTC days plus the elapsed part of today (1,464 historical rows). Future rows are
returned from the fresh request only; old forecasts never become observations.
Every assembled row is bound to both original successful HTTP receipts, each
with its role (`regional` or `light`) and `used_hours` specifying its contribution.
`retrieval="assembled"` and the full
input content hash distinguish assembled history from one new network download.
`received_at` is the earlier of the two original fresh receipts. Reused rows
retain their own receipt times. Provider issue time remains unknown.

The HA Store key `helios_forecast.<entry_id>.weather_history_v2` persists only elapsed
rows, identity, original receipts and last backfill-attempt time. It contains no
site configuration or credentials. Restore checks schema, identity, checksum,
row/receipt/serialized-size bounds, finite-or-null values, UTC-hour alignment and
future dates. Invalid data causes fresh backfill; persistence errors do not discard
usable fresh weather. Restored history alone never passes a cold-start update:
a real fresh request must succeed. This cache is neither a backup nor an immutable
forecast archive, and source uninstall/rollback must preserve existing HA state.
The new cache uses payload schema 2. Schema 1 rows lack snowfall and use a
different radiation model. The first update obtains a new backfill, leaving the
old `weather_history` Store untouched for rollback. Reloading or unloading an
entry preserves both stores. Explicit deletion removes both along with trend
and day-ahead state through the integration cleanup lifecycle.
