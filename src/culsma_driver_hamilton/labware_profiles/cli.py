"""Export generated Culsma geometry for inspection without reading vendor files."""
import argparse
from pathlib import Path
import json

from .catalogue import LabwareProfiles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(LabwareProfiles().write(args.output), indent=2))


if __name__ == '__main__':
    main()
