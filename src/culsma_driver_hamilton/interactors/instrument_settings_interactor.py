"""Editable station defaults, keyed by each installed Hamilton module."""
from copy import deepcopy
from math import isfinite

from ..models import MethodPreparationError


class HamiltonInstrumentSettingsInteractor:
    fields = {
        'pipetting': (
            ('aspiration_height_mm', 'Aspiration height', 'mm', 0, None),
            ('dispense_height_mm', 'Dispense height', 'mm', 0, None),
        ),
        'centrifuge': (
            ('adapter_id', 'Adapter ID', '', 0, 2147483647),
            ('acceleration_percent', 'Acceleration', '%', 1, 100),
            ('deceleration_percent', 'Deceleration', '%', 1, 100),
        ),
        'cytomat': (
            ('com_port', 'Hardware COM port', '', 1, 256),
            ('humidity_percent', 'Humidity', '%', 0, 100),
            ('co2_percent', 'CO₂', '%', 0, 100),
            ('o2_percent', 'O₂', '%', 0, 100),
        ),
    }
    instrument_types = {
        'pipetting': ('pipetting', 'Pipettor'),
        'centrifuge': ('centrifuge', 'HiG centrifuge'),
        'hhs': ('shaker', 'Hamilton Heater Shaker'),
        'cytomat': ('incubator', 'Cytomat incubator'),
        'magnet': ('magnet', 'Magnetic rack'),
        'cytomat_tubes': ('incubator', 'Cytomat tube incubator'),
        'hhs_vortex': ('vortexer', 'Tube vortexer'),
        'plate_transport': ('plate_transport', 'Plate transport'),
    }
    notes = {
        'centrifuge': 'The experiment sets the speed and duration.',
        'cytomat': 'The experiment sets the temperature and duration and can override these environment defaults.',
        'magnet': 'The passive rack shares its aspiration height with the pipetting head.',
    }

    def __init__(self, setup):
        self.setup = setup

    def modules(self, configuration):
        execution = configuration['execution']
        yield 'pipetting', execution['channel']['id'], 'pipetting', execution['pipetting']
        processing = configuration.get('processing', {})
        for key, settings in processing.items():
            if key in self.instrument_types:
                kind, _ = self.instrument_types[key]
                for entry in settings if isinstance(settings, list) else [settings]:
                    yield key, entry['module_id'], kind, entry['environment'] if key == 'cytomat' else entry
        if configuration.get('motion'):
            yield 'plate_transport', 'plate_transport', 'plate_transport', {}

    def mount(self, key, configuration, settings):
        if key in {'pipetting', 'plate_transport'}:
            return {'kind': 'gantry'}
        if key not in {'magnet', 'hhs'}:
            return None
        placement = settings.get('placement')
        if placement is None:
            endpoint = settings.get('transport_endpoint')
            if endpoint is None:
                return None
            from .device_layout_interactor import HamiltonDeviceLayoutInteractor
            placement = HamiltonDeviceLayoutInteractor.project(configuration['layout']).get(endpoint, {})
        carrier, site = placement.get('carrier'), placement.get('site')
        if carrier and site:
            return {'kind': 'deck_site', 'carrier': carrier, 'site': site}
        return None

    def details(self, key, configuration, settings):
        if key == 'pipetting':
            return {'Liquid class': configuration['execution']['liquid_class']}
        if key == 'magnet':
            from .processing_labware_interactor import HamiltonProcessingLabwareInteractor
            models = HamiltonProcessingLabwareInteractor().compatible_models(configuration, settings, 'HAM_MAGNETIC_PLATE_BINDING_REQUIRED')
            return {'Type': 'Passive magnetic rack', 'Compatible plate models': ', '.join(models),
                    'Aspiration height (mm)': str(configuration['execution']['pipetting']['aspiration_height_mm'])}
        return {}

    def catalogue(self, path):
        configuration = self.setup.execute(path)
        rows = [
            {'module_id': module, 'name': self.instrument_types[key][1], 'kind': kind,
             'note': self.notes.get(key), 'mount': self.mount(key, configuration, settings),
             'details': self.details(key, configuration, settings), 'fields': [
                 {'id': field, 'label': label, 'unit': unit, 'min': minimum, 'max': maximum, 'value': (configuration['processing']['cytomat'].get('com_port') if field == 'com_port' else int(settings[field]) if field == 'adapter_id' else settings[field])}
                 for field, label, unit, minimum, maximum in self.fields.get(key, ())
             ]}
            for key, module, kind, settings in self.modules(configuration)
        ]
        return configuration['device_id'], rows

    def prepare(self, path, module_id, values):
        configuration = deepcopy(self.setup.execute(path))
        matches = [(key, settings) for key, module, _, settings in self.modules(configuration) if module == module_id]
        if len(matches) != 1:
            raise MethodPreparationError('INSTRUMENT_SETTINGS_UNAVAILABLE', 'Select one installed module')
        key, settings = matches[0]
        fields = {field: (minimum, maximum) for field, _, _, minimum, maximum in self.fields.get(key, ())}
        if not values or set(values) - fields.keys():
            raise MethodPreparationError('HAM_INSTRUMENT_SETTING_UNKNOWN', 'Only declared fields may be changed')
        for field, value in values.items():
            minimum, maximum = fields[field]
            if (type(value) not in (float, int) or abs(value) > 2**53 or not isfinite(value)
                    or value < minimum or maximum is not None and value > maximum):
                raise MethodPreparationError('HAM_INSTRUMENT_SETTING_RANGE', field)
        values = dict(values)
        for field in ('adapter_id', 'com_port'):
            if field in values and int(values[field]) != values[field]:
                raise MethodPreparationError('HAM_INSTRUMENT_SETTING_RANGE', field)
        if 'adapter_id' in values:
            values['adapter_id'] = str(int(values['adapter_id']))
        if 'com_port' in values:
            configuration['processing']['cytomat']['com_port'] = int(values.pop('com_port'))
        settings.update(values)
        magnet = configuration.get('processing', {}).get('magnet')
        if key == 'pipetting' and magnet is not None and 'aspirate_height_mm' in magnet and 'aspiration_height_mm' in values:
            magnet['aspirate_height_mm'] = settings['aspiration_height_mm']
        return self.setup.validate(configuration)
