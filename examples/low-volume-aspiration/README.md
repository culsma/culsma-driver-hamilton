# Low-volume aspiration check

Run `protocol.culs` through the ordinary Culsma OS preparation and execution
path. It has two liquid transfers and no incubation, magnetic separation,
centrifugation or mixing. No height is embedded in the CULS program.

Intended first hardware setup:

- Hamilton driver 0.1.3rc6 must be loaded in the running station.
- ABg_96_VB_DWP_2200ul plate at its normal deck position, with the two bound
  source/collection wells empty and clean. A2/A3 are logical identities;
  check the OS loading plan for the physical wells before loading.
- Water stock: 10 mL in the existing compatible 60 mL reservoir. Confirm
  its current contents and bind the actual reservoir in the loading plan;
  this declaration is not a measurement of yesterday's remaining stock.
- Standard-volume tips (ST_L.rck); choose available positions using current
  consumable receipts. Tip handling follows the station policy and is not
  prescribed through a native HSL bypass.

The robot adds 207.5 uL to the source, then transfers 200 uL to the collection
well. For this plate/tip combination, the second aspiration is expected to use
fixed height 0.2 mm relative to the configured native well bottom, with
capacitive detection and liquid following disabled. This is a calculated
coordinate, not a measured physical clearance. The source stock and the first
aspiration retain the ordinary profile-based method selection.

Before a physical run, inspect generated arguments for the second aspiration:
volume 200 uL, `liquidHeight=0.2`, `capacitiveLLD=0`, `liquidFollowing=0`.
Capture the actual loaded driver/profile revision and execution receipt.
Afterwards measure the collected volume with a suitable calibrated pipette
and record it; the nominal source remainder is 7.5 uL. A completed command or
the material ledger alone does not establish physical volume accuracy.

This first case checks the formerly rejected small remainder. It does not
validate zero-height aspiration, complete physical emptying, magnetic-rack
clearance or blood recovery. Test those separately when requested.

## Filtered 50 uL variant

`filtered-50ul.culs` adds 40 uL and transfers 30 uL, using the
`TIP_50ulF_L.rck` profile and `Tip_50ulFilter_Water_DispenseJet_Empty` liquid
class. The current ABgene plate/filtered-tip calculation selects a fixed
height of 0.3 mm for the second aspiration; this is not physical validation.
Expected nominal source/collection volumes are 10/30 uL.

The first physical attempt on 2026-12-08 stopped before pickup: the station's
A3 rack coordinate X=118 mm was outside the instrument-reported pipetting arm
range 224.9–1759 mm. No liquid transfer completed. A reachable rack placement
must be physically loaded and confirmed before repeating this variant;
changing a software coordinate alone does not move the rack.

After the operator moved the same box to B5, the physical run
`030fb288-4720-4a7f-8aca-f3fd04b244a9` completed both transfers and cleanup
without an error. VENUS reported 40 uL aspirated/dispensed into A2 and 30 uL
aspirated from A2/dispensed into A3. Tips 3 and 4 were picked and discarded.
The loaded driver was `0.1.3rc7.dev2`; manual volume measurement remains
outstanding. These action receipts do not measure delivered volume.
