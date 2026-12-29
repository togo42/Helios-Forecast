# Helios Forecast 2026.12.0rc2

## HELIOS-STAGES-20261229

Delivery base `accf7434cbaf1d752c31674db89647e04422e627` is the published
2026.12.0rc1. This candidate adds a record of the intermediate calculations
to the existing optional provenance response. The expected behavior is a
single refresh with unchanged weather fetches, meter reads, solar physics,
learning, forecast values, bands, hardware limits and storage. Consumers
that omit provenance receive the same response. No stateful collector,
control, transmission to a new endpoint or learning override is introduced.

Compare each timestamp's physics and residual power before analog enrichment
with the final service value on the same UTC instant. Keep timestamps with
offsets across a repeated hour, preserve unavailable irradiance and retain
measured zeros. Do not claim a forecast for an interval already underway
when the consumer received the response. A recorder can keep the entire
response as one observation. Missing earlier stages cannot be reconstructed
from the final curve. The previous version remains compatible with the
original data stores. Reinstall that package and restart Core for rollback.

## Review and verification

The coordinator passes the immutable forecast points from before analog
enrichment to the existing provenance job. Only the optional response grows.
The change touches coordinator.py, provenance.py, manifest.json, the HA
coordinator test, the pure provenance test, README, changelog, CONTRACT,
PROVENANCE_API and this note. Inspection of the full diff found no changes to
service registration, entity attributes, energy accounting, archive ownership,
HTTP calls or default payloads. Storage outside Home Assistant depends on
the receiving collector retaining the optional provenance object.

Local verification on Python 3.13 covered 373 pure tests and 146 HA tests,
Ruff checks and formatting and mypy. A controlled service test injects
distinct values at all three stages, checks timestamp pairing, returns the
same forecast with or without provenance and verifies copy isolation. The
pure test exercises both autumn offsets and missing or zero irradiance.

Independent acceptance requires a clean Gemini full review of this entire
candidate against the base above. Bind the resulting target, report, package
and installed-source checks in the private closeout after the source freeze.
A longer response can affect transport size and archival cost. Verify all
three stages from the installed service and an archived observation before
drawing conclusions. No forecast improvement is inferred from this change.
