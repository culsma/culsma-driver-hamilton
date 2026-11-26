# Third-party notices

Culsma-authored code and driver profiles use the Apache License, Version 2.0. The VENUS native records distributed with this driver are derived from Hamilton Company's MIT-licensed VENUS Python SDK at commit `842145551fbea9bb3dfebf7d71a2380fae155532`. The complete copyright and permission notice is in `src/culsma_driver_hamilton/operations/pipetting/sdk/LICENSE.txt` and accompanies the exported methods.

| Distributed resource | Origin or reproduction |
| --- | --- |
| Channel methods | See the SDK provenance manifest beside the channel libraries and `tools/import_sdk_pipetting.py`. |
| Station initialization and front-cover recovery | See `venus/station-sdk.json` and `tools/import_sdk_station.py`. Each method includes one SDK action. |
| Robot transport | See the source controller hashes and action identifiers in `templates/hig_transport/` and `tools/build_deck_transport_records.py`. HSL and route bindings are supplied by Culsma. |
| Head96 native steps | See `templates/catalog.json` and `tools/import_sdk_head96.py`. Supply the previously commissioned layout for the selected method. |
| Corning 24-well definition | Culsma-authored VENUS encoding of published geometry. Coordinate data was checked against the Apache-2.0 Opentrons shared-data definition. |
| Fault mapping | Culsma-defined diagnostic codes and responses map numeric instrument feedback to OS status. |

VENUS, labware libraries, commissioning layouts, instrument COM servers, DLLs and device interfaces are installed separately on the workstation. Station-supplied labware assets and locally generated execution copies stay on the workstation and are excluded from the driver distributions. Their original license terms apply.

[Hamilton SDK license](https://github.com/hamilton-software/venus-python-sdk/blob/842145551fbea9bb3dfebf7d71a2380fae155532/LICENSE)
