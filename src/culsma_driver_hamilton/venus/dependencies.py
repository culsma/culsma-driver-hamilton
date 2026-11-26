"""Inventory the libraries referenced by a VENUS method without loading any device."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re

INCLUDE = re.compile(r'^\s*#include\s+"([^"]+)"', re.MULTILINE)
OBJECT = re.compile(r'\.CreateObject\(\s*"([\w.-]+)"', re.IGNORECASE)


def file_dependencies(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        source = raw.decode('utf-16')
    else:
        source = raw.decode('latin-1')
    # Keep quoted paths intact while ignoring comments in source and disabled examples.
    source = re.sub(r'/\*.*?\*/', '', source, flags=re.S)
    source = re.sub(r'(?m)^\s*//[^\n]*', '', source)
    includes = tuple(dict.fromkeys(INCLUDE.findall(source)))
    return includes, tuple(sorted(set(OBJECT.findall(source))))


def registered_views(progid):
    if os.name != 'nt':
        return None
    import winreg
    views = []
    for bits, flag in [(32, winreg.KEY_WOW64_32KEY), (64, winreg.KEY_WOW64_64KEY)]:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r'\CLSID', 0, winreg.KEY_READ | flag) as key:
                clsid = winreg.QueryValueEx(key, None)[0]
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, 'CLSID\\' + clsid, 0, winreg.KEY_READ | flag):
                views.append(bits)
        except (FileNotFoundError, OSError):
            continue
    return views


def inventory(entrypoint, library_root):
    method = Path(entrypoint).resolve(strict=True)
    library = Path(library_root).resolve(strict=True)
    seen = {}
    pending = [method]
    missing = []
    objects = {}
    while pending:
        source = pending.pop()
        if source in seen:
            continue
        data = source.read_bytes()
        seen[source] = sha256(data).hexdigest()
        includes, progids = file_dependencies(data)
        for name in includes:
            path = PureWindowsPath(name)
            if path.drive or path.root or '..' in path.parts:
                missing.append({'from': str(source), 'include': name})
                continue
            for root in (source.parent, method.parent, library):
                candidate = root.joinpath(*path.parts).resolve()
                if candidate.is_file() and any(candidate.is_relative_to(base) for base in (method.parent, library)):
                    pending.append(candidate)
                    break
            else:
                missing.append({'from': str(source), 'include': name})
        for progid in progids:
            if progid not in objects:
                objects[progid] = registered_views(progid)
    return {'files': {str(p): digest for p, digest in seen.items()}, 'missing': missing,
            'com_registry_views': objects, 'serial_connection_tested': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('entrypoint', type=Path)
    parser.add_argument('--library-root', required=True, type=Path)
    parser.add_argument('--venus-bits', type=int, choices=(32, 64), required=True)
    args = parser.parse_args()
    report = inventory(args.entrypoint, args.library_root)
    print(json.dumps(report, indent=2))
    return int(bool(report['missing'] or any(args.venus_bits not in (v or [])
                                             for v in report['com_registry_views'].values())))
