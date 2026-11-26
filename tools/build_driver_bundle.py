"""Build the in-process VENUS driver for installation on a Culsma OS host."""
import argparse
from email.parser import BytesParser
from hashlib import sha256
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parents[1]


def wheel_identity(path):
    with ZipFile(path) as archive:
        entries = [name for name in archive.namelist()
                   if name.endswith('.dist-info/METADATA')]
        if len(entries) != 1:
            raise ValueError('Expected one wheel distribution')
        metadata = BytesParser().parsebytes(archive.read(entries[0]))
    return {'distribution': metadata['Name'], 'version': metadata['Version'],
            'file': 'wheels/' + path.name,
            'sha256': sha256(path.read_bytes()).hexdigest()}


def assemble(driver, destination):
    """Package the exact wheel consumed by the resident OS process."""
    component = wheel_identity(driver)
    if component['distribution'] != 'culsma-driver-hamilton':
        raise ValueError('Unexpected driver distribution')
    manifest = {'schema': 'culsma_hamilton_driver_bundle_v2',
                'components': {'driver': component},
                'os_provider': 'hamilton-venus', 'execution': 'in_process'}
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        draft = Path(staging) / 'bundle.zip'
        with ZipFile(draft, 'w', ZIP_DEFLATED) as archive:
            archive.write(driver, component['file'])
            archive.writestr('manifest.json', json.dumps(manifest, indent=2) + '\n')
            archive.writestr('requirements-driver.txt', component['file'] + '\n')
        os.link(draft, destination)
    return manifest


def build(destination, no_isolation=False):
    # Build the same distribution as the OS installer, directly from this checkout.
    output = ROOT / 'build'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as directory:
        command = [sys.executable, '-m', 'build', '--wheel', '--outdir', directory]
        if no_isolation:
            command.append('--no-isolation')
        subprocess.run([*command, str(ROOT)], check=True)
        wheel, = Path(directory).glob('*.whl')
        return assemble(wheel, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--no-isolation', action='store_true')
    args = parser.parse_args()
    build(args.output, args.no_isolation)
    print(args.output)


if __name__ == '__main__':
    main()
