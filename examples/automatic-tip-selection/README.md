# Station-configured tip selection

Keep volumes and mixing repeats in the experiment source. Configure eligible
tip methods and available physical positions in the device's `execution` object.
The layout remains the authority for each rack's model and location. The tip
catalogue supplies nominal capacities; there are no station-name or slot rules.

Use [execution-volume-profiles.json](execution-volume-profiles.json) as an
`execution` fragment. It declares the installed channel model and pins each tip's
volume specification by ID, revision and SHA-256. Replace example rack identities
and positions with the configured layout and current inventory. Do not copy its
channel identity onto a different instrument. This example does not apply itself
to the connected workstation.

The shipped specifications cover standard 50, 300 and 1000 µL CO-RE tips on STAR
1000 µL independent channels. They preserve separate citations for the channel
range and tip range. These are published operating ranges, not firmware rejection
thresholds or proof of blood/bead recovery. They do not describe MagPip, Slim,
Rocket or a CO-RE 96/384 head. Multi-probe heads retain their independently
configured ranges; an independent-channel citation does not validate those ranges.

`execution.channel.min_volume_uL` and `max_volume_uL` remain configured workstation
bounds. The minimum is advisory and the maximum is mandatory; they are reported as configuration,
not as manufacturer evidence. In this example they equal the published STAR
channel range. Existing workstation values are not silently migrated or certified.

A tip method has `liquid_class` and `volume_profile`. An optional
`method_volume_profile` may further restrict a documented liquid method. It uses
the same pinned reference format and the `hamilton_method_volume_v1` schema with
`channel_model`, `tip_models`, `liquid_classes`, and `method_range`. The range has
`min_volume_uL`, `max_volume_uL`, and `source` (`title`, `location`, `locator`).
Absent method-specific evidence adds no method-specific lower bound. If a later
material rule changes to a liquid class outside this explicitly selected method
profile, preparation reports the mismatch rather than reusing its range.

Legacy numeric tip methods remain readable for existing configurations and are
reported as `legacy_configuration`, with unknown manufacturer provenance. Do not
use that form for newly sourced specifications or mix numeric overrides with a
`volume_profile`. Unknown references, changed hashes/revisions, missing channel
models and mismatched combinations produce specific preparation diagnostics.

Lower bounds are recommendations, not rejection thresholds. The largest applicable
minimum is preserved with its sources. A positive request below it remains eligible
and emits `HAM_VOLUME_BELOW_RECOMMENDED_MINIMUM` with severity `warning`, the request,
the recommended minimum and the evidence. Accuracy and repeatability may be affected.
No additional approval is required and the requested volume is not raised or rounded.
Upper bounds and nominal capacity remain mandatory. A recommendation above a separate
capacity limit produces warnings for allowed strokes, not an empty-range rejection.
Individual source records must still have valid, finite bounds.

The planner first matches the smallest eligible nominal capacity using the upper bound. Ties use model
identity order. It then finds unused positions of that model, in configured stock
order. A missing or exhausted model is an error, even if a larger model has stock.
Multiple racks of the **same** model can supply the selected method. A held tip
can be reused only through the existing same-well mixing policy.

One 150 µL mix therefore stays one 150 µL aspiration and dispense. Repeating it
five times stays five times. Ordinary transfers above every configured method's
range retain the existing balanced splitting behavior. They use the largest
configured method's range, never a smaller available model as a stock workaround.

`tip_methods` enables rack-scoped selection and accounting. Old configurations
without it retain their single-model pool behavior, except oversized mixing now
fails instead of changing the mixing stroke. No experiment-source migration is
needed. Configuration application does not assert that physical tips were loaded.

Keep `execution.tips.available_positions` as the complete ordered pool for the
current load. To restrict candidates for a test, set optional
`execution.tips.selection_positions` to a subset of those addresses; omit it to
use all remaining stock. This requires `tip_methods` so pickup receipts identify
the rack and position. The subset does not reset consumption or claim a reload.
Already-used positions are excluded even when selected. Existing consumption
prevents reinterpreting a rack's history by shortening or reordering its pool.

New receipts carry `consumable_positions`; planned descriptions carry
`resource_positions`. Culsma OS persists position identities with quantities and
keeps uncertain stop reservations separate from confirmed pickups. Old count-only
history retains its conservative ordered-prefix interpretation. Use the loading
workflow to record a genuine replacement, rather than editing candidate positions.

Prepared reports expose `tip_selections`, `tip_resource_requirements` and `warnings`. Each
selection includes the final volume range, nominal capacity, individual bounds,
source locations and pinned profile identities. Driver descriptions also expose these warnings;
this does not add a dedicated OS UI banner. The OS
loading catalogue exposes one supply per rack. Preparation does not consume stock.
Confirmed pickup receipts update consumption. An interrupted method with only an
aggregate count cannot identify racks; it remains unresolved until reconciliation.

Local verification: `python -m pytest -q tests/test_tip_selection.py tests/test_tip_volume_ranges.py tests/test_volume_warnings.py`. These tests
include native SDK decoding and execution by the independent local liquid model,
per-rack restoration, stale plans, missing models, multi-channel and CO-RE 96 paths.
They do not start VENUS or hardware.
