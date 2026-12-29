# Optional provenance: expectations frozen before implementation

`get_forecast` without `include_provenance` (or false) retains its exact response.
With true it adds `provenance`, schema `helios.forecast.v1`. The existing `watts`
is a corrected model point estimate, not a calibrated median. P10/P90 remain
marginal values; no daily quantile is introduced.

Original successful HTTP JSON receipt times and canonical payload hashes are
retained across cache copies and last-good fallback. Provider issue time remains
null because it is not supplied. Parsed complete weather input has a separate
hash, including cloud spread and, from 2026.12.0rc1, hourly snowfall.
New HTTP receipts include a `role` of `regional` or `light`. The current pair's
earlier receipt bounds weather freshness. Retained rows keep their own two
receipts and UTC `used_hours`. The four models are requested together and
some may lack individual hours. A receipt does not assert four valid values
at every timestamp. Completion is captured after the refresh has
computed its outputs. Configuration includes resolved location/layout/cap. Model
binding hashes the actually installed Python source files and manifest version;
it is not a feature-generation or training-process attestation. Learning hashes
actual bucket inputs, reports requested window and observed input extent separately,
and never invents a trained-until time. Unknown constraints remain unknown.

Checks: default service equality, opt-in null before successful update, HTTP receipt
preservation, stable canonical hashes, changed weather/config/buckets/source hash,
JSON-safe output, and completion not earlier than its inputs. No forecast schema,
Energy provider, archive ownership or production-control change.

Only newly introduced UI strings are translated across the existing locale set; existing translations are unchanged.

## Intermediate power from 2026.12.0rc2

With `include_provenance: true`, `provenance.power_stages` contains one
row per forecast point. Match its offset-aware `datetime` to the same
instant in `forecast`. The two intermediate values are rounded to 0.01 W.

- `physics_w` includes panel snow and hardware limits.
- `residual_w` includes the sky-dependent correction before analog learning.
- `ghi_w_m2` is the model's interpolated horizontal irradiance in W/m².
  A missing value stays null.
- `forecast[].watts` remains the final estimate, including analog refinement
  when applicable. Equal values do not prove that the learners ran.

All three powers use one refresh and share its weather and learning inputs.
Earlier versions lack this optional field. Discard elapsed and partially
observed intervals when scoring, using the later of computation and actual
receipt as the earliest eligible start. Require matching timestamps, full
coverage, consistent units and a valid observation for every compared slot.
Do not score stale data as fresh or mix unknown values with zero production.
