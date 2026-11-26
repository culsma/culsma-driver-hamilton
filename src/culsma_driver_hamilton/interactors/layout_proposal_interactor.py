"""Shared placement admission; independent of native export and transport."""
from copy import deepcopy


class HamiltonLayoutProposalInteractor:
    def __init__(self, definition):
        self.definition = deepcopy(definition)

    def validate_placement(self, value):
        profile = self.definition
        if not isinstance(value, dict) or set(value) != {'schema', 'deck_model', 'carriers', 'labware'}:
            raise ValueError('Expected a layout proposal, not a compiler environment or LAY file')
        if value['schema'] != profile['template']['schema'] or value['deck_model'] not in profile['layout']['variants']:
            raise ValueError('Unsupported layout proposal or declared deck model')
        count = profile['layout']['variants'][value['deck_model']]['width']
        catalogue = {entry['id']: entry for entry in profile['layout']['catalogue']}
        carriers, labware = value['carriers'], value['labware']
        if not isinstance(carriers, dict) or not isinstance(labware, dict):
            raise ValueError('Carriers and labware must be named objects')
        occupied, used_sites = set(), set()
        for name, item in carriers.items():
            self.validate_item(name, item, {'model', 'track'})
            definition = catalogue.get(item['model'], {})
            if definition.get('category') != 'carrier' or item['track'] not in definition['footprints']:
                raise ValueError('Unknown carrier model or start track: ' + name)
            tracks = set(definition['footprints'][item['track']])
            if any(int(n) > count for n in tracks) or occupied & tracks:
                raise ValueError('Carrier overlaps another carrier or exceeds the deck: ' + name)
            occupied |= tracks
        for name, item in labware.items():
            self.validate_item(name, item, {'model', 'carrier', 'site'})
            parent = carriers.get(item['carrier'])
            definition = catalogue.get(item['model'], {})
            if (parent is None or parent['model'] not in definition.get('parents', [])
                    or item['site'] not in catalogue[parent['model']]['sites']):
                raise ValueError('Incompatible carrier, labware or site: ' + name)
            key = (item['carrier'], item['site'])
            if key in used_sites:
                raise ValueError('Two labware items occupy one carrier site')
            used_sites.add(key)

    def validate_item(self, name, item, fields):
        import re
        if (not isinstance(name, str) or re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', name) is None
                or not isinstance(item, dict) or set(item) != fields
                or any(not isinstance(v, str) or not v for v in item.values())):
            raise ValueError('Invalid named placement')
