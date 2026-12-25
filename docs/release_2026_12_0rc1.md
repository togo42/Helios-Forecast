# Helios Forecast 2026.12.0rc1

## Scope and compatibility

HELIOS-FORK-202612-01 starts at the published fork
`f863cab465ebaa5c29043e47f1b8fcf401466d9d` (2026.10.0rc2).
The selected model comes from
[ReikanYsora/Helios-Forecast 2026.12.0](https://github.com/ReikanYsora/Helios-Forecast/tree/1f7c9ca0e3ca74e215e12a352dedf7c8a4b32d5b),
GPL-3.0. The fork integrates the solar model, learning and weather inputs from
that snapshot. Its independent release branch is `release/2026.12.0rc1`.

The user requested the tested model and retention of the fork's protections.
The port keeps the domain, entry and entity identities, API shapes, archive
keys, installation settings and disabled defaults. Benchmark participation,
battery settings, curtailment signals and strict learning stay as configured.
The scope excludes new export heuristics, horizon settings, panel wiring
options, battery behavior changes and upstream benchmark transport. The
calculation includes upstream snow cover per array and its learning mask.
This is an estimate. Local effectiveness under snow is unverified.

## Files and behavior

- `solar/geometry.py`, `solar/irradiance.py`, `solar/series.py`, `solar/snow.py`
  and `forecast.py` implement solar position, low-sun losses, weather sampling
  and panel cover. The solar cache indexes UTC instants to distinguish both
  occurrences of a repeated hour. Power remains bounded per line and globally.
- `analog.py`, `solar/residual.py`, `curtailment.py` and `coordinator.py`
  interpolate historical weather and compare sky clearness, sun position and
  temperature with recency weighting. They filter catch-ups, respect gaps,
  retain meter diagnostics and apply the fork's configured constraint checks.
  The final power ceiling covers live and archived estimates and any bands.
- `openmeteo.py`, `weather_transport.py` and `weather_history.py` pair regional
  weather with the mean irradiance of ECMWF, ICON, GEM and UKMO. Each hour
  requires matched total and diffuse values per contributing model. Coverage
  varies by source and horizon. Both HTTP responses are required. The pair
  shares bounded retries, a short cache and original provenance.
- `reliability.py` requires all elapsed hours in a local day before scoring
  its energy. Weather, meter or constraint gaps cannot turn a partial day into
  a complete observation. The skill window, minimum count and weights remain.
- `__init__.py` cleans both store generations only on explicit entry removal.
  Upgrades keep RC2 history for rollback. The coordinator builds a fresh
  `weather_history_v2` store without converting old predictions into history.
  `manifest.json` identifies this release. No new runtime dependency is needed.
- The [data contract](../CONTRACT.md), [training](../TRAINING_API.md),
  [weather](../WEATHER_API.md), [provenance](../PROVENANCE_API.md),
  [workflow](fork_workflow.md), README and changelog describe the change.
  `tools/replay/replay.py` and its README cover the offline model caller.
  The recorder carries ground depth but lacks the hourly snowfall series.
- Tests cover coordinator and removal, weather pairing, provenance, residual
  and analog learning, caps, snow, replay and geometry. Two JavaScript
  generators and their JSON fixtures cover solar positions and PV power.
- The current review policy and checks are carried over from
  `8793fa2860f0783bcf041923548fcc704e52443b` in `AGENTS.md`,
  `scripts/ai_review.py`, `scripts/ai_review_provider.sh`,
  `tests/test_ai_review.py` and `tests/acceptance/ai_review_r.py`.
  `docs/ai_review_context.md` distinguishes this release from the October
  packaging scope. Both full and meta review apply. CI permissions, the
  pre-push hook and the release builder remain unchanged.

## Independent checks

The solar fixtures cover 112 positions and 42 PV cases. On two synthetic
capped, two-line systems the pinned upstream and port returned identical raw,
corrected and band values across 576 points covering summer and winter,
including synthetic snow. A separate parser comparison matched nine fields
over 20,832 archived timestamps including overlapping horizons.

A private retrospective check reran the model with the same archived inputs
used in the candidate evaluation. All 8,772 scored daylight hours in 905
eligible runs matched the selected model's hourly energy. Hardware bounds
held across 86,904 quarter-hours. In 119 runs the new catch-up filter kept
additional readings because it stops at a meter gap. Those readings did not
change the scored outputs. This verifies the calculation on those inputs.
It cannot establish original forecast availability, future accuracy or
physical meter quality. No private inputs belong in the repository.

## Internal review and regression checks

The cross-check covered service consumers, weather persistence, strict
constraints, hardware limits and replay callers. It exposed three issues.
A partial day could bias reliability, the exploratory watt variants skipped
panel snow exclusions and a store with a recomputed checksum could have
inconsistent receipt pairs. Regression cases cover complete local days
including both DST transitions, the shared model pipeline and malformed
receipt references. The HA history fixture now supplies both receipt roles.

Checks use Python 3.13 with pytest 9.1.1 and the pinned HA harness
0.13.316, Ruff 0.15.20 and mypy 1.19.1. The pure suite covers 372 cases
including deliberate rejection of a ZIP with duplicate members. The HA
suite covers 145 cases including archive migration, entry cleanup,
coordinator learning, services, sensors and WebSocket outputs. A separate
import check covers 12 modules against Core 2026.12.3. Final results,
commit, receipt paths and artifact hashes belong in the private closeout.

## Update and rollback

Select the exact prerelease `v2026.12.0rc1` from the existing fork in HACS.
The two review receipts must cover the entire range and current policy.
Verify the deterministic ZIP and separate receipt, exact GitHub checks,
downloaded assets and an HA backup including the recorder before installation.
Compare installed files to the release before restarting Core. Verify loaded
entries, registry continuity, forecast provenance, archive keys, configuration
and Repairs after restart. Keep operational evidence outside version control.

For code rollback use the existing fork's verified `v2026.10.0rc2` package
and restart Core. Do not remove entries, rewrite statistics or delete stores.
The previous model cannot reconstruct forecasts already emitted by this
release. Trend and day-ahead records may temporarily span both versions.
A full restore requires a separate decision and a matching backup.
