# Training inputs and quality gates

## Recorder and weather

The coordinator requests 60 elapsed days of hourly production changes in kWh.
The window uses UTC, including across clock changes. Both learners receive the
same ordered list of completed UTC hours. Identical duplicates collapse.
Conflicting readings, negative or nonfinite energy, malformed intervals and
hours above the existing panel plausibility limit are excluded. When a meter
books an implausibly large hour, the immediately preceding run of zeroes also
drops out. A gap breaks that run. Ordinary measured zeroes remain valid.

Each interval needs cloud cover in 0–100 percent and finite nonnegative global
horizontal irradiance at both ends. A short weather response cannot stand in for
missing weeks. The coordinator limits the end of the interval to the weather
receipt, including during last-good reuse. A later meter catch-up can still
invalidate earlier zeroes. The meter check-up uses the original readings, so an
empty learning selection does not imply a silent meter.

## Constraints

The optional `strict_learning_quality` checkbox defaults to off. Strict mode
requires full-hour coverage by explicit historical `off` intervals from the
configured curtailment signal. Any `on` overlap, unavailable or unknown state,
missing initial state, absent signal or failed history excludes uncovered hours.
The existing battery and inverter test can also exclude a constrained hour.
Users must configure a signal covering their installation's actual constraints.
An off signal alone cannot establish that the hardware was unconstrained.

With strict mode off, the existing SoC, inverter and curtailment detection
remains in effect. The residual map excludes a flagged hour when measured
production falls below the model. The analog library excludes every flagged
hour. If strict mode finds no eligible hours, the forecast uses physics alone.

## Learning and provenance

The residual map interpolates weather for each subsample of the production
hour. The analog library uses irradiance relative to a clear sky, temperature
and solar position. Both learners skip hours when the snow model estimates a
production factor below 0.95 on any panel line. Both retain line and aggregate
inverter caps. These changes adapt the learning and snow logic from
ReikanYsora/Helios-Forecast `1f7c9ca`.

Provenance reports `strict`, counts of clean, constrained and unknown recorder
readings and a constraint status of known, partial or unknown. Those counts
describe signal coverage before deduplication and weather selection.
`input_count`, the input hash and observed extent describe the shared list
passed to both learners. Each learner then filters that list for its own
calculation, including daylight and snow. The input count cannot establish
the number of fitted samples, forecast reliability or learning benefit.

## Reliability

The recent skill term requires every elapsed hour in a local calendar day
to be present once with valid energy. A missing weather endpoint, excluded
meter interval or strict constraint gap can therefore make a day ineligible.
The existing two-day minimum in the trailing fortnight still applies.
