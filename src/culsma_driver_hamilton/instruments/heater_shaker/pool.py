"""Configured HHS identities and routing, independent of OS scheduling."""
from copy import deepcopy

from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string


class HamiltonHHSPoolInteractor:
    def configurations(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing,dict):
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Processing configuration must be an object')
        value = processing.get('hhs')
        if value is None:
            return ()
        entries = value if isinstance(value, list) else [value]
        if any(not isinstance(item, dict) for item in entries):
            raise MethodPreparationError('HAM_HHS_CONFIGURATION_INVALID', 'Declare an HHS object or a list of devices')
        return tuple({**configuration, 'processing': {**configuration['processing'], 'hhs': deepcopy(item)}}
                     for item in entries)

    def settings(self, configuration):
        from culsma_driver_hamilton.instruments.heater_shaker.interactors import HamiltonHeaterShakerConfigurationInteractor
        values = tuple(HamiltonHeaterShakerConfigurationInteractor().validate(c) for c in self.configurations(configuration))
        ids = [s['module_id'] for s in values]
        addresses = [(s['connection_type'], s['peripherybox_node'], s['device_index']) for s in values]
        endpoints = [s['transport_endpoint'] for s in values if 'transport_endpoint' in s]
        if any(len(set(items)) != len(items) for items in (ids, addresses, endpoints)):
            raise MethodPreparationError('HAM_HHS_IDENTITY_DUPLICATE', 'Each HHS needs its own module id, device address and transport endpoint')
        return values

    def select(self, modules, intent, bindings, module_id=None):
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {t.container_id for t in intent.targets}
        if not ids or not ids <= indexed.keys():
            raise MethodPreparationError('HAM_HHS_TARGET_UNBOUND', 'Bind every processing target')
        plates = {indexed[key].labware for key in ids}
        candidates = [m for m in modules if m.settings is not None and len(plates) == 1
                      and plates <= set(m.settings['labware'])
                      and (module_id is None or m.settings['module_id'] == module_id)]
        if len(candidates) != 1:
            raise MethodPreparationError('HAM_HHS_MODULE_UNAVAILABLE', 'Use the OS-selected compatible module identity')
        return candidates[0]

    def prelude(self, settings, execution):
        s = settings
        return [f'HamiltonHeaterShaker3G::SetSimulation({execution.hsl_simulation});',
                f'HamiltonHeaterShaker3G::SetPeripheryBoxNodeName({hsl_string(s["peripherybox_node"])});',
                f'Check("HHS_INITIALIZE",HamiltonHeaterShaker3G::InitializeDevices(ML_STAR,HamiltonHeaterShaker3G::ConnectionType::{s["connection_type"]},{s["device_count"]},hhsDevices)); hhsOpen=hslTrue;',
                f'if(hhsDevices.GetSize()!={s["device_count"]}) {{ Cleanup(); abort; }} hhsSelected=hhsDevices.GetAt({s["device_index"]-1});']
