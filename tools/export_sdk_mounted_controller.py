"""Stage a VANTAGE simulator extension offline. Never write into a VENUS installation."""
import json
from pathlib import Path

from culsma_driver_hamilton.instruments.pipetting.catalog import SdkPipettingCatalog, TRAVERSE_HEADERS
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.venus.python_sdk.mounted import MountedTravelCommand


def export_controller(target: Path):
    target.mkdir(parents=True, exist_ok=True)
    name = 'CulsmaTravel.hsl'
    mapping = {MountedTravelCommand.action: dict(nameSpace='CulsmaTravel', enabled=True,
               requireDevice=True, controller=name, description='Culsma VANTAGE travel simulation')}
    (target / 'Custom.fragment.json').write_text(json.dumps(mapping, indent=2) + '\n')
    for asset in SdkPipettingCatalog().load():
        if Path(asset.name).stem == 'MountedTraverse':
            (target / Path(asset.name).name).write_bytes(asset.content)
    lines = ['#pragma global', *(f'#include "{header}"' for header in TRAVERSE_HEADERS),
             r'#include "HSLJson\\HSLJson.hsl"', r'#include "..\\SDK_GlobalVariables.hsl"',
             r'#include "..\\API_Helper.hs_"', 'namespace CulsmaPipetting {',
             '#include "MountedTraverse.hsl"', '}']
    template = Path(__file__).with_name('sdk_mounted_controller.hsl.in')
    lines.extend(template.read_text(encoding='ascii').splitlines())
    (target / name).write_bytes(make_hsl_artifact(name, lines).content)


if __name__ == '__main__':
    export_controller(Path(__file__).resolve().parents[1] / 'build' / 'sdk-mounted-simulator')
