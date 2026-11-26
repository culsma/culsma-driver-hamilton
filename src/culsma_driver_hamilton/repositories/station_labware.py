"""Station-owned geometry. No discovery under the VENUS installation."""
import os
from pathlib import Path, PureWindowsPath


def station_labware_root():
    value = os.environ.get('CULSMA_HAMILTON_PRIVATE_LABWARE')
    if os.name == 'nt':
        expected = Path(os.environ['LOCALAPPDATA']) / 'CulsmaOS/windows-preview/hamilton/Labware'
        if value and Path(value) != expected:
            raise ValueError('A Windows station must use its own CulsmaOS labware directory')
        value = str(expected)
    if not value:
        raise ValueError('Hamilton station labware directory is not configured')
    root = Path(value)
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError('Hamilton station labware directory must be absolute and unredirected')
    return root


def definition_path(root, name):
    relative = PureWindowsPath(name)
    if (not relative.parts or relative.anchor or '..' in relative.parts
            or any(':' in part or part.endswith((' ', '.')) or PureWindowsPath(part).is_reserved()
                   for part in relative.parts)):
        raise ValueError(f'Invalid relative labware path: {name}')
    path = root.joinpath(*relative.parts)
    if not path.resolve().is_relative_to(root):
        raise ValueError(f'Labware path leaves station directory: {name}')
    return path
