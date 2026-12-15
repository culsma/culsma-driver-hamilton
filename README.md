# Culsma driver for Hamilton VENUS

Developer design is maintained in the [Culsma design workspace](../culsma-design/architecture/automation/README.md); repository documentation describes use and validation of this package.

This driver translates CULS plan steps into VENUS methods for a commissioned VANTAGE station. Culsma OS hosts the driver and retains responsibility for loading, scheduling, cancellation and run receipts. Configure the Windows workstation with the `hamilton-venus` provider.

Implementation owners live under `culsma_driver_hamilton/instruments/`: `pipetting`,
`magnet`, `centrifuge`, `incubator`, `heater_shaker`, and `plate_transport`.
Pipetting owns tip selection, stock state, aspiration and native method generation.
`culsma_driver_hamilton.integrations.culsma_os` adapts the existing OS ports; registered CLI/plugin names
remain unchanged. Earlier instrument module paths retain compatibility exports;
OS integration imports now use the nested package above.
See the [instrument boundaries and CLI contract](../culsma-design/architecture/automation/hamilton-instrument-modules.md).

## Installation

Build with `python -m build` and install the resulting wheel in the OS Python environment. Install Hamilton VENUS and the libraries for each instrument separately. Commission the deck, labware, loading and hardware profiles in OS before preparing a run. Operator-supplied layouts and methods can contain site-specific data.

| Capability | Station dependency |
| --- | --- |
| Channel pipetting, Head96, iSWAP and cover recovery | Matching VANTAGE hardware configuration, VENUS and native command interfaces |
| HiG centrifuge | BioNex HiG HSL library, its Dependencies library, registered BioNex COM server and installed adapter |
| Cytomat incubator | ThermoScientific Cytomat Interface, Hamilton DriverTools, SerialInterface, ASW helpers and the configured device port |
| Hamilton heater-shaker | HamiltonHeaterShaker3G library, its ASW helpers and registered HSL driver COM server |
| Mounted magnet | Installed plate and support matching the Culsma geometry profiles |

Use `culsma-hamilton-dependencies METHOD.hsl --library-root DIRECTORY --venus-bits 32` to trace literal HSL includes and COM registrations without starting hardware. Select the bitness of the installed VENUS process. On Windows, check the returned library hashes, COM registry view and separately the selected serial port and instrument identity.

The CULS examples specify the operations. Assign their devices, containers, tips and quantities through the OS preparation flow. For Head96 engineering methods, pass the commissioned layout to `python -m culsma_driver_hamilton --method ID --environment vantage-1910-venus-6.0.2 --layout FILE --output-dir NEW_DIRECTORY`. The driver checks the file identity before producing the method. A site can also set `CULSMA_HAMILTON_HEAD96_LAYOUT_DIR` once.

The SDK source revision, native resources and notices are listed in THIRD_PARTY_NOTICES.md. Local compiler and simulation checks establish generated commands and modeled behavior. Separate Windows VENUS results and equipment commissioning establish compatibility with a particular installation.


### Optional Python SDK simulation trial

The driver includes an opt-in [OS provider](src/culsma_driver_hamilton/integrations/culsma_os/python_sdk.py) for simulation.
The installed VENUS provider and ordinary CLI selection are unchanged. To test offline,
install the driver, OS and pytest in a development environment, then run

```sh
python -m pip install -r requirements-python-sdk.txt
python -m pytest -q tests/test_python_sdk.py
```

The trial uses the upstream STAR and VANTAGE clients with a replaced network transport
and labware lookup in tests. It checks SDK serialization, OS preflight and receipt handling.
It provides no evidence of VENUS execution, mechanical travel or recovered volume.

The host injects `HamiltonPythonSdkTrialFactory(session)` through the existing
`OSApplicationFactory(session_factories=...)` interface and selects
`{"mode":"simulation","simulator":"python_sdk"}`. The host owns the lifetime of a single
dedicated, initialized simulator session and must supply a deck matching the plan.
The trial does not open a client, change VENUS mode, import the deck or run initialization.
The SDK may change simulator settings and clean up an existing method on startup.
Do not start a client on a shared production station for this trial.

The [station bindings](src/culsma_driver_hamilton/venus/python_sdk/station.py) are supplied via
`HamiltonPythonSdkTrialFactory(session, station=...)`. Map a rack to a dedicated SDK tip pool,
a heater shaker module to its registered SDK device ID, and a plate to its commissioned
transport method and grip height. These are session identities and handling settings.
Tip inventory stays with OS. Execution reads the SDK's available positions in order
and verifies registered device IDs before issuing any actions. Preflight sends no commands.

| Offline exercise | Scope |
| --- | --- |
| Channels | Independent and simultaneous phases, waste positions, continuous mixing, detection-based aspiration |
| MPH96 | Full pickup and contiguous edge strips from a pool whose available positions match the plan. Tests cover full and two-column pickup |
| Heater shaker | Temperature control, orbital shaking and concurrent sibling holds with a shared simulator clock |
| Passive magnet | Batch transport to a configured dock, simulated wait, optional intervening transfer and return home. The driver queries the simulated plate location after each move |
| Mixed batch | Each module projects its own consecutive operations. All phases share one client and preserve their statement identities and order |

The VANTAGE trial can interleave standard SDK calls with a registered Culsma
travel controller in one simulator session. The driver stages no scripts at
runtime. Run `python -m tools.export_sdk_mounted_controller` from the source
checkout to generate the offline set in `build/sdk-mounted-simulator`.
The fragment describes one extra entry in the SDK Custom registry. Keep existing
registrations. The controller and the original MountedTraverse HSL and STP
files belong together in the simulator controller directory. The exporter
does not modify VENUS. Loading this extension in Windows remains unverified.

A planned raised route requires an affirmative simulator controller check
before the first action. Ordinary routes have no custom command dependency.
The HSL simulator skips physical movement. Receipts establish dispatch only.
A failure after dispatch leaves the session uncertain. For heater shakers the
driver attempts outstanding stops on the affected devices and records the
cleanup separately, without retrying a failed command or unlocking plates.

Direct SDK support remains incomplete for free-coordinate plate destinations,
sparse whole-head descent, MAD monitoring, HiG, Cytomat and tube vortex fixtures.
The trial never starts a second method or silently switches execution backends.

### Station labware

Geometry lives in the existing profile catalogue, under `profiles/labware/`.
It contains dimensions, sites, grids, container shapes and numeric volume curves.
The aspiration planner reads these records directly. The VENUS adapter generates
rack, carrier and container files from the same records for each execution attempt.
No installed labware directory, image or native template is read or modified.

`profiles/labware-aliases.json` recognizes previously saved model names and pinned
fingerprints. Those names are lookup keys only, never filesystem locations. A
legacy fingerprint is accepted only for its explicitly matched geometry revision.
Unknown models require an additional profile; they never fall back to Program Files.

Use `culsma-hamilton-export-labware --output DIRECTORY` to inspect generated files.
The runner preserves the reviewed input layout, generates its execution copy, and
records the actual geometry hashes in `execution-labware.json`. Geometry conversion
is not a new physical calibration; the Windows simulator and installed instruments
still require acceptance for the release.

### Aspiration and travel decisions

The driver selects positioning from the installed profiles and current inventory.
The same selector serves preview, compilation, the live detection table and
local verification. Normal draws use Hamilton capacitive detection and liquid
following when the final surface allows it. A low remaining volume can require
a calculated fixed position. Explicit station settings and continuous mixing
retain their own scope. The final-draw rule is described below.

Standard travel stays with VENUS. A required raised route uses the existing
Culsma travel functions. Inspect the per-step `pipetting_strategies` report
to see which positioning and travel the plan uses. A live decision remains
pending until detection. A failed operation never triggers another draw.

### Mounted plate transit on VANTAGE

The X-96PLT installation uses a 25 mm minimum support height for travel planning and a 10 mm clearance above the obstacle. The driver reads the current plate height from the labware catalogue. While the plate is on the support it includes that height for every loaded-tip leg, including approach, inter-well travel and travel to waste. After release it plans against the empty support. The planning envelope uses the higher of the physical landing surface and the configured support height. The physical handoff and well coordinates continue to use the installed lift. When the normal 245 mm traverse clears the envelope, the driver uses the standard VENUS movement. The computed target is independent of tip model; supported tip/plate/method combinations are still checked by the driver. Tool-specific physical reach requires commissioning on the station.

The generated method resolves each destination against its current VENUS sequence and requests a VANTAGE channel move before the native liquid or eject step. To check a workstation trace, use `culsma-hamilton-profiles verify-mounted-route` with the traverse JSON, its model ID, the trace file, and the three native request IDs. The check looks for a successful motion reply and matching travel height and destination before each operation. A reply confirms acceptance of a request. Physical tip clearance still requires onsite verification.

### Processing compatibility

Processing configuration can declare `labware_models`, a list of compatible model
IDs. The driver resolves installed plates or tube racks of those models; each
operation selects its actual load from the bound experimental targets. A single
instrument can process different compatible loads in successive rounds. HHS and
Cytomat can advertise the same plates, with OS selecting the requested instrument.

Legacy `labware` names are converted to `labware_models` when OS reads the station
configuration. Subsequent configuration edits preserve that model contract, so
replacing the reference plate does not make it an instrument dependency. An
instrument can also remain configured while its compatible inventory is empty. Transport endpoints,
instrument addresses, adapter geometry and calibrated support poses remain
separate settings. Compatibility does not itself establish a robot route or
increase simultaneous device capacity. A magnetic method profile no longer needs
a sample-plate parameter.

The local model takes installed modules and device settings from the current
station configuration. Unused peripheral fixtures in an older loadout template
are omitted from the run, and module receipts identify each selected load.

### Multiple heater-shakers

`processing.hhs` accepts the existing single device object or a list of device
objects. Each entry supplies its own `module_id`, `device_index`, connection
settings, compatible `labware_models`, and (for robot exchange) `transport_endpoint`.
An empty list means no HHS is configured. `device_count` describes the devices on
that connection, not the number of plates or the total across different connections.
Transport endpoints must be separate, unloaded endpoints in the station layout.

The OS module-pool scheduler assigns complete plates using advertised capacity.
Sibling rounds of the same OS effect, with matching treatment conditions and
independent plates/devices, run as overlapping HHS waves. Four configured devices
can process eight plates in two waves. Different protocol steps retain their
ordering; the driver does not infer that unrelated effects are independent.

Each wave initializes each connection once and retains the returned device
handles. Robot loading is serial. Heating starts without waiting on each device;
all heated devices reach temperature before the timed treatment begins. Each
device has an independent countdown, started before any countdown is awaited.
All treatment stops before serial unloading, so robot return time does not extend
the remaining plates' treatment. Connection cleanup occurs after the wave, not
after its first plate. Errors attempt to stop every selected HHS before releasing
the connection; an unconfirmed cleanup is not reported as success. Operator abort
still uses the existing VENUS cancellation path.

The same generation path supports simulation and physical modes, separate
connections, fractional durations and long segmented holds. Unmatched operations
or a final single plate retain sequential execution. Local simulation decodes the
emitted handles, commands and timers, models independent device state and a
shared clock, and records overlapping activity. It does not measure real ramp-up,
robot travel, command latency or temperature. This implementation has local tests;
this revision has not yet been compiled in remote VENUS or validated on hardware.

### Independent pipetting channels

The OS can supply `culsma_channel_batches_v1` plans through the normal transfer,
group and batch preparation interfaces. Existing callers without a channel plan
retain scalar execution. Declare the real channel inventory in the existing
`execution.channel` object:

```json
{
  "installed_indices": [1, 2, 3, 4, 5, 6, 7, 8],
  "available_indices": [1, 2, 3, 4, 5, 6, 7, 8]
}
```

These are additional fields, not a complete channel configuration. Without them,
the configured `index` remains the single available channel. Do not copy the
example inventory unless it matches the instrument.

The driver emits actual per-phase SDK masks, ordered positions and individual
volumes. It checks source and destination geometry separately; incompatible
phases execute sequentially. Same-well mixing can retain one tip per channel
inside a complete method. Reports include emitted call counts and channel action
counts. Optional head-selection estimates are labelled separately from measured
duration, as described below. The local model independently checks
the emitted positions and maintains tip/liquid state per channel.

Raised VANTAGE travel uses the phase's actual channel mask and destination
sequence. `MountedTraverse` sends per-channel DN positions and heights;
`MountedRetract` raises held tips locally in Z after each successful pickup or
liquid phase, before another phase can move the shared arm. The batch renderer
uses the final layout, including mounted plate endpoints. Sparse channels do not
require channel 1. The local model checks route/channel correspondence and
retraction order; these checks do not constitute physical commissioning.

### Choosing a head with tip-staging cost

The normal channel planner now compares direct independent-channel execution,
ready 96-head supports, and independent-channel tip placement into a declared
empty support followed by a 96-head cycle. Source and target nozzle geometry and
equal-volume settings still determine which candidates are executable. Each
staging pickup and rack return is emitted through the SDK; it is not an implicit
inventory change. Empty supports must be placed in the normal layout with the
same compatible tip model and listed under that model's existing `head96`
settings:

```json
{
  "prepared_tip_supports": {"empty_support": []},
  "staging_supports": ["empty_support"]
}
```

These are additional model settings. An absent occupancy declaration does not
mean empty. The planner leaves actual inventory unchanged; execution receipts
advance it. Sparse prepared supports use a whole-head descent onto the physically
present tips, not individually programmable nozzle pickup. Generated sequences
include the entire support for that descent. Staging preserves tip identity, so
moving and picking up the same tip twice does not double its consumption.

Optional `execution.channel.head96.timing` accepts a `profile_id`,
`head_change_seconds`, and `call_seconds` dictionaries for `channels` and `head96`.
Their keys are `tip_pickup`, `aspirate`, `dispense`, `tip_eject`, and (for independent
channels) `tip_return`. A numeric value estimates the **whole native call**,
including travel and settling. Alternatively a liquid call accepts
`{"overhead_seconds": ..., "flow_uL_s": ...}`; its duration is overhead plus the
maximum per-channel pumped volume divided by flow, including native mix cycles.
Use values applicable to the selected tip/liquid and station route. Do not copy
synthetic test times into a commissioned station configuration. No hardware
speed, flow rate or fixed well-count threshold is assumed by default.

If any feasible candidate lacks a duration, the entire comparison uses native
call counts and the existing head-change weight; it never mixes counts with
seconds. The chosen plan's `head_selection` report records preparation calls,
head switches, individual phase estimates and the timing profile. Its
`estimated_duration_seconds` is separate from measured `duration_seconds`.
`head-selection.json` and the monitoring contract preserve the corresponding
plan. The costs represent current generated schedules, including any serialized
waste access, rather than a claim about the instrument's theoretical maximum.

The implementation is locally tested through CULS, OS and decoded native
methods. No real timing calibration or physical sparse-tip commissioning is
implied. Per-route kinematic estimation and retaining 96-head tips across
ordered dependent rounds are not implemented here: existing reuse semantics
remain intact, and every actually required new preparation is charged again.

### Source-material liquid methods

OS carries each aliquot's actual source `ContentType` values into the driver. This
also applies after mixing and when selecting a separated fraction. The driver selects
one method per stroke using material types, the actual tip model and dispense mode;
it writes that liquid class to both generated aspirate and dispense calls. The geometry
resolver continues to choose capacitive detection or calculated fixed height separately.

Default rules live in `profiles/liquids/material_methods_v1.json`. The optional station
`execution.liquid_methods` list replaces those defaults. Each rule has `material_types`,
`tip_model`, `dispense_mode`, `liquid_class`, `liquid_level` (`capacitive` or
`fixed_height`), integer `priority`, and `basis`. Highest matching priority wins;
equal-priority conflicting classes are reported. Sources without a matching rule retain
`execution.liquid_class`, with that fallback recorded in the preparation report.

The current blood/plasma/serum rules select Hamilton's Serum starting classes for
standard-volume and high-volume tips in jet/surface empty mode. These are starting
methods, not a calibration of a particular donor, anticoagulant, bead product or blood/PBS
mixture. No correction factor is inferred from one recovery measurement. Unknown bead
products keep the station's configured default until a corresponding method is supplied.
The requested transfer volume does not change. The installed VENUS method and actual
recovery still require station verification. Multichannel/96-head selection preserves
the chosen liquid class; an unavailable 96-head equivalent falls back to independent
channels rather than silently using the default water class.

Regression: `tests/test_liquid_methods.py`, `tests/aspiration`, and the OS material-source
and local-model checks. Driver updates can use the OS component-update channel on Apps
that include its startup loader; the native App need not be rebuilt for each driver release.

### Final draws with projected zero volume

The inventory-based channel planner reads the optional station list
`execution.pipetting.emptying_methods` only for planned depletion. Each entry
matches `container_model`, `tip_model`, `liquid_class` and `support` exactly.
Use `home` for the deck or the magnet installation ID (module ID if no
installation ID is configured). Record the calibration source in `basis`.

| `positioning` | Required distances in millimetres |
| --- | --- |
| `fixed` | Positive `height_mm` |
| `touch_off` | `contact_height_mm` and a separate positive `lift_mm` |

Use only measurements for the installed combination. The driver preserves the
requested volume. For known volumes, inspect `emptying` in preflight and in
`pipetting-monitoring.json`. Its `geometric_residual_uL` is the volume below
the opening. Actual recovery requires measurement. Optional `max_residual_uL`
limits this geometric estimate. Explicit fixed-height overrides bypass the
inventory-based planner.

Without a matching entry, existing endpoint geometry still applies. When the
vessel profile flags the uncalibrated fixed-zero endpoint for the tip and
liquid class, the planner checks eligibility for Hamilton Aspirate All with
capacitive detection and liquid following. This requires a compatible starting
surface and a tip that fits the endpoint. A positive floor, explicit setting
or calibration takes precedence. An ineligible flagged zero is still excluded,
including in the live decision table. No operation is retried after dispatch.

The monitoring report uses `liquid_height_mm: null` for liquid following.
The native fixed-height argument is inactive in that case. The driver reports
no geometric residual for controller-managed motion. See the [pinned SDK
guide](https://github.com/hamilton-software/venus-python-sdk/blob/842145551fbea9bb3dfebf7d71a2380fae155532/docs/guides/hamilton-liquid-handling-optimization-guide.md#L189)
for the distinction between aspiration mode and positioning. Device simulation
and recovery measurements remain separate acceptance steps.
Values in `tests/test_emptying.py` are synthetic.
