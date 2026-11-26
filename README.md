# Culsma driver for Hamilton VENUS

This driver translates CULS plan steps into VENUS methods for a commissioned VANTAGE station. Culsma OS hosts the driver and retains responsibility for loading, scheduling, cancellation and run receipts. Configure the Windows workstation with the `hamilton-venus` provider.

## Installation

Build with `python -m build` and install the resulting wheel in the OS Python environment. Install Hamilton VENUS and the libraries for each instrument separately. Commission the deck, labware, loading and hardware profiles in OS before preparing a run. Operator-supplied layouts and methods can contain site-specific data.

| Capability | Station dependency |
| --- | --- |
| Channel pipetting, Head96, iSWAP and cover recovery | Matching VANTAGE hardware configuration, VENUS and native command interfaces |
| HiG centrifuge | BioNex HiG HSL library, its Dependencies library, registered BioNex COM server and installed adapter |
| Cytomat incubator | ThermoScientific Cytomat Interface, Hamilton DriverTools, SerialInterface, ASW helpers and the configured device port |
| Hamilton heater-shaker | HamiltonHeaterShaker3G library, its ASW helpers and registered HSL driver COM server |
| Mounted magnet | Installed plate and support, matching commissioned dimensions and ABgene definition identity |

Use `culsma-hamilton-dependencies METHOD.hsl --library-root DIRECTORY --venus-bits 32` to trace literal HSL includes and COM registrations without starting hardware. Select the bitness of the installed VENUS process. On Windows, check the returned library hashes, COM registry view and separately the selected serial port and instrument identity.

The CULS examples specify the operations. Assign their devices, containers, tips and quantities through the OS preparation flow. For Head96 engineering methods, pass the commissioned layout to `python -m culsma_driver_hamilton --method ID --environment vantage-1910-venus-6.0.2 --layout FILE --output-dir NEW_DIRECTORY`. The driver checks the file identity before producing the method. A site can also set `CULSMA_HAMILTON_HEAD96_LAYOUT_DIR` once.

The SDK source revision, native resources and notices are listed in THIRD_PARTY_NOTICES.md. Local compiler and simulation checks establish generated commands and modeled behavior. Separate Windows VENUS results and equipment commissioning establish compatibility with a particular installation.


### Station labware

Windows keeps the commissioned catalogue in
`%LOCALAPPDATA%\CulsmaOS\windows-preview\hamilton\Labware`. During setup,
supply a directory of labware assets you have permission to use with
`Install.ps1 -LabwareSource <directory>`. The import validates and installs
the tube revision on the private copy. Repeating an identical import is supported.
The installer and resident never discover a catalogue under Program Files.
The VENUS runner keeps the reviewed input layout and writes a per-attempt
execution layout with private rack and container paths. Its geometry hashes
are in `execution-labware.json` in the attempt directory.
