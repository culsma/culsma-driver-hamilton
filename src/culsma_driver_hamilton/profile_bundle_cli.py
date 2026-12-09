"""Inspect/install Hamilton JSON profiles or compare DA/DD trace requests with a model."""
from culsma_driver_hamilton.repositories.handoff_profiles import HandoffProfileRepository
import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .hardware_profile_models import MountedTraverseProfile
from culsma_driver_hamilton.instruments.pipetting.traverse_models import mounted_route_evidence, request_traverse


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('inspect', 'install'):
        commands.add_parser(action).add_argument('bundle', type=Path)
    for name, help_text in (
        ('verify-traverse', 'Check the original native DA/DD fields'),
        ('verify-mounted-route', 'Check the raised DN approaches to aspiration, dispense and ejection'),
    ):
        verify = commands.add_parser(name, help=help_text)
        verify.add_argument('bundle', type=Path)
        verify.add_argument('model')
        verify.add_argument('trace', type=Path)
        verify.add_argument('--aspirate-id', required=True, type=int)
        verify.add_argument('--dispense-id', required=True, type=int)
        if name == 'verify-mounted-route':
            verify.add_argument('--eject-id', required=True, type=int)
    args = parser.parse_args(argv)
    repository = HandoffProfileRepository()
    try:
        if args.action == 'install':
            result = repository.install_bundle(args.bundle)
        elif args.action == 'inspect':
            result = list(repository.parse_bundle(repository.read_bytes(args.bundle)))
        else:
            model = repository.parse_bundle(repository.read_bytes(args.bundle)).get(args.model)
            if not isinstance(model, MountedTraverseProfile):
                raise ValueError('Select a traverse profile model')
            if args.action == 'verify-mounted-route':
                with args.trace.open(encoding='ascii', errors='replace') as lines:
                    result = mounted_route_evidence(lines, model.heights, args.aspirate_id, args.dispense_id, args.eject_id)
            else:
                observed = {}
                for cmd, request_id in [('DA', args.aspirate_id), ('DD', args.dispense_id)]:
                    with args.trace.open(encoding='ascii', errors='replace') as lines:
                        observed[cmd] = request_traverse(lines, cmd, request_id)
                result = {'expected_mm': asdict(model.heights), 'wire_requests_mm': {
                    cmd: asdict(heights) for cmd, heights in observed.items()},
                    'matches_requests': all(heights == model.heights for heights in observed.values())}
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result, indent=2))
    if args.action == 'verify-traverse' and not result['matches_requests']:
        parser.exit(1)


if __name__ == '__main__':
    main()
