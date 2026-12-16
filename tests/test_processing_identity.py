"""Instrument compatibility and operation identity remain independent."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import pytest

from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from culsma_driver_hamilton.interactors.instrument_settings_interactor import HamiltonInstrumentSettingsInteractor
from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
from culsma_driver_hamilton.instruments.centrifuge.balance import HamiltonCentrifugeBalanceInteractor
from culsma_driver_hamilton.instruments.incubator.method import HamiltonCytomatMethodInteractor
from culsma_driver_hamilton.instruments.pipetting.catalog import SdkPipettingCatalog
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor, HamiltonLocalSimulationInteractor, HamiltonHHSSimulationInteractor
from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationHHSProfile, SimulationState, DecodedAction, SimulationError
from culsma_driver_hamilton.models import MethodPreparationError
from test_hhs_rounds import station


def target_binding(plate):
    target = SimpleNamespace(container_id=plate + '-well')
    return target, SimpleNamespace(reference=target, labware=plate, carrier_position='A1')


def test_legacy_sample_identity_becomes_model_compatibility():
    c = station()
    owner = HamiltonProcessingLabwareInteractor()
    settings = {'labware': ['A'], 'module_id': 'device'}
    assert owner.resolve(c, settings, 'BAD')['labware'] == ['A', 'B']
    assert settings['labware'] == ['A']
    assert owner.resolve(c, {'labware_models': ['ABg_96_VB_DWP_2200ul']}, 'BAD')['labware'] == ['A', 'B']
    with pytest.raises(MethodPreparationError):
        owner.resolve(c, {'labware_models': ['unknown']}, 'BAD')


def test_select_reads_actual_targets_and_rejects_mixed_loads():
    a, ab = target_binding('A')
    b, bb = target_binding('B')
    owner = HamiltonProcessingLabwareInteractor()
    assert owner.select([b], [ab, bb], ['A', 'B'], 'BAD') == 'B'
    with pytest.raises(MethodPreparationError):
        owner.select([a, b], [ab, bb], ['A', 'B'], 'BAD')
    with pytest.raises(MethodPreparationError):
        owner.select([b], [ab, bb], ['A'], 'BAD')


def test_centrifuge_selects_each_compatible_load_in_declared_model():
    owner = HamiltonCentrifugeBalanceInteractor()
    for plate in ('B', 'A'):
        target, binding = target_binding(plate)
        assert owner.cycle_loading({'labware': ['A', 'B']}, [target], [binding])['buckets'] == {'0': plate}


def test_instrument_mount_uses_device_endpoint_for_one_or_many_samples():
    c = station()
    owner = HamiltonInstrumentSettingsInteractor(None)
    s = c['processing']['hhs']
    expected = owner.mount('hhs', c, s)
    assert expected is not None
    s['labware'] = ['A']
    assert owner.mount('hhs', c, s) == expected
    del s['transport_endpoint']
    assert owner.mount('hhs', c, s) is None


def test_magnet_mount_uses_declared_site_independently_of_sample_plate():
    owner = HamiltonInstrumentSettingsInteractor(None)
    config = station()
    settings = {'placement': {'carrier': 'magnet_carrier', 'site': '3'}, 'labware': ['A']}
    expected = {'kind': 'deck_site', 'carrier': 'magnet_carrier', 'site': '3'}
    assert owner.mount('magnet', config, settings) == expected
    settings['labware'] = ['B']
    assert owner.mount('magnet', config, settings) == expected
    del settings['placement']
    assert owner.mount('magnet', config, settings) is None


def test_stale_template_peripherals_do_not_define_station_devices():
    raw = {'profile': {key: {} for key in ('hig', 'hhs', 'cytomat', 'magnetic')},
           'state': {'plate_locations': {'old': 'deck:old'}, 'cytomat_slots': {}}}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw, {})
    assert raw == {'profile': {}, 'state': {}}


def test_station_profiles_publish_compatible_loads_and_actual_device_parameters():
    raw = {'profile': {}, 'state': {}}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw, station())
    assert raw['profile']['hhs']['labwares'] == ['A', 'B']
    assert raw['profile']['hhs']['device_index'] == 1
    assert raw['state']['plate_locations'] == {'A': 'deck:A', 'B': 'deck:B'}


def profile():
    return SimulationCompatibilityProfile('test', 1, '1', '300', '0.1', '300', ('water',), ('1',), ('1',),
        hhs=SimulationHHSProfile('vantage_b1_device5_fixture_r1', 'A', ('A', 'B'), device_count=1, device_index=1))


def test_action_profile_and_load_state_follow_selected_plate():
    p = profile()
    owner = HamiltonLocalSimulationInteractor.__new__(HamiltonLocalSimulationInteractor)
    model = HamiltonHHSSimulationInteractor()
    state = SimulationState({}, {}, [], [], plate_locations={'A': 'deck:A', 'B': 'deck:B'})
    model.apply(DecodedAction('hhs_connect', 'InitializeDevices', 1, parameters=(('device', '1'),)), state, p)
    for plate in ('B', 'A'):
        for kind in ('hhs_fixture_enter', 'hhs_fixture_leave'):
            action = DecodedAction(kind, kind, 2, labware=plate)
            selected = owner.action_profile(action, p)
            assert selected.hhs.labware == plate
            model.apply(action, state, selected)
        assert state.plate_locations[plate] == 'deck:' + plate
    assert p.hhs.labware == 'A'
    with pytest.raises(SimulationError):
        owner.action_profile(DecodedAction('hhs_fixture_enter', '', 1, labware='unknown'), p)


def test_sdk_extra_unused_function_is_accepted_but_tampering_is_rejected():
    decoder = HamiltonMethodDecodeInteractor()
    files = decoder.artifacts(SdkPipettingCatalog().load())
    signatures, includes = decoder.libraries(files)
    assert 'MountedTraverse' in signatures
    assert includes == {'#include"pipetting_sdk/' + name + '.hsl"' for name in decoder.functions}
    files['pipetting_sdk/MountedTraverse.hsl'] += b'changed'
    with pytest.raises(SimulationError):
        decoder.libraries(files)


def test_cytomat_slot_arguments_reach_generated_method():
    source = HamiltonCytomatMethodInteractor().source(37, 2, 1, 2, 3,
        {'humidity_percent': 90, 'co2_percent': 5, 'o2_percent': 20})
    assert b'StorePlateByPosition(moduleId,2,3,' in source
    assert b'GetPlateByPosition(moduleId,2,3,' in source
    with pytest.raises(ValueError):
        HamiltonCytomatMethodInteractor().validate_parameters(37, 2, 1, 0, 3,
            {'humidity_percent': 90, 'co2_percent': 5, 'o2_percent': 20})


def test_shared_plate_can_be_advertised_by_distinct_instruments():
    from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
    c = station()
    c['processing']['cytomat'] = {'module_id':'incubator', 'labware_models':['ABg_96_VB_DWP_2200ul'],
        'loading':'declared_simulation_exchange_fixture', 'stacker':2, 'level':3, 'simulation_com_port':7,
        'end_environment':'retain_requested', 'environment':{'co2_percent':5, 'o2_percent':20, 'humidity_percent':90}}
    owner = HamiltonProcessingConfigurationInteractor()
    capabilities = owner.capabilities(c)
    assert capabilities['thermal_hold']['hhs']['labware'] == capabilities['thermal_hold']['incubator']['labware'] == ['A','B']
    c['processing']['cytomat']['module_id'] = 'hhs'
    with pytest.raises(MethodPreparationError, match='distinct identities'):
        owner.validate(c)


def test_tube_model_resolution_does_not_require_a_sample_identity():
    c = station()
    model = 'SMP_CAR_32_EPIL_A01_2.0mLTubes.rck'
    for row in c['layout']['layout']['objects']:
        row['model'] = model
    owner = HamiltonProcessingLabwareInteractor()
    assert owner.resolve(c, {'labware_models':[model]}, 'BAD', tubes=True)['labware'] == ['A','B']
    assert owner.resolve(c, {'labware':'B'}, 'BAD', tubes=True)['labware'] == ['A','B']
    with pytest.raises(MethodPreparationError):
        owner.resolve(c, {'labware_models':[model]}, 'BAD')


def test_different_compatible_models_are_not_forced_into_one_inventory_model():
    c = station()
    c['layout']['layout']['objects'][1]['model'] = 'Ham_DW_Rgt_96_L'
    owner = HamiltonProcessingLabwareInteractor()
    result = owner.resolve(c, {'labware_models':['ABg_96_VB_DWP_2200ul','Ham_DW_Rgt_96_L']}, 'BAD')
    assert result['labware'] == ['A','B']
    HamiltonCentrifugeBalanceInteractor().validate(c, result)


def test_normalized_station_survives_replacing_reference_plate_and_empty_deck():
    from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
    from culsma_driver_hamilton.interactors.labware_interactor import HamiltonLabwareInteractor
    owner = HamiltonProcessingConfigurationInteractor()
    c = station()
    c['processing']['hhs']['labware'] = ['A']
    normalized = owner.normalize(c)
    assert normalized['processing']['hhs']['labware_models'] == ['ABg_96_VB_DWP_2200ul']
    assert 'labware' not in normalized['processing']['hhs']
    assert c['processing']['hhs']['labware'] == ['A']
    editor = HamiltonLabwareInteractor(None, None)
    row = normalized['layout']['layout']['objects'][0]
    assert editor.target_reason(normalized['layout'], None, [row], normalized) is None
    for name in ('A','B'):
        normalized['layout']['layout']['objects'] = [r for r in normalized['layout']['layout']['objects'] if r['id'] != name]
        del normalized['execution']['capacities_uL'][name]
        normalized = owner.normalize(normalized)
    assert owner.capabilities(normalized)['thermal_hold']['hhs']['labware'] == []
    raw = {'profile': {'hhs': {'labware':'old'}}, 'state': {'plate_locations': {'old':'deck:old'}}}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw, normalized)
    assert raw == {'profile':{}, 'state':{}}
    assert HamiltonProcessingLabwareInteractor().compatible_models(normalized, normalized['processing']['hhs'], 'BAD') == ['ABg_96_VB_DWP_2200ul']


def test_empty_tube_inventory_still_validates_model_positions():
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
    from culsma_driver_hamilton.instruments.heater_shaker.tube_vortex import HamiltonTubeVortexConfigurationInteractor
    owner = HamiltonProcessingLabwareInteractor()
    model = HamiltonDeviceLayoutInteractor.models['SMP_CAR_32_EPIL_A01_2.0mLTubes.rck']
    assert owner.require_model_positions(model, ['1','2'], 'BAD') is model
    with pytest.raises(MethodPreparationError):
        owner.require_model_positions(model, ['33'], 'BAD')
    c = station(); c['execution']['capacities_uL'] = {}; c.pop('execution_strategy')
    c['processing'] = {'hhs_vortex': {'module_id':'vortex', 'labware_models':[model.model_id],
                                    'positions':['1'], 'default_rate_rpm':500}}
    assert HamiltonTubeVortexConfigurationInteractor().validate(c)['labware'] == []
    c['processing']['hhs_vortex']['positions'] = ['33']
    with pytest.raises(MethodPreparationError):
        HamiltonTubeVortexConfigurationInteractor().validate(c)


def test_support_calibration_is_independent_of_sample_home():
    from dataclasses import asdict
    from culsma_driver_hamilton.interactors.hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
    from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    c = station()
    profiles = FileHamiltonHardwareProfileRepository()
    reference = profiles.reference('ariumlab_x96plt', 2)
    fit = profiles.read(reference)
    c['bindings'] = {}; c['well_positions'] = {}
    c['processing'] = {'magnet': {'module_id':'magnet', 'kind':'passive_rack', 'execution':'venus_simulation',
        'labware_models':['ABg_96_VB_DWP_2200ul'], 'placement':{'carrier':'rack', 'site':'3', 'installation_id':'support'}}}
    c['layout']['layout']['objects'].append({'id':'rack', 'model':'CAR_HHS_3DWP', 'category':'carrier',
        'parent':'default', 'site':'54T-29', 'origin_mm':[0,0,0], 'angle_deg':0})
    c['layout']['layout']['diagram'] = {'scene': {'carriers':[{'id':'rack', 'model':'CAR_HHS_3DWP',
        'first':'29', 'placements':[{'id':'H', 'site':'3'}]}]}}
    c['layout']['definitions'] = [{'path':r'ABgene\ABg_96_VB_DWP_2200ul.rck', 'sha256':fit['plate_definition_sha256']}]
    # Use the catalogue's definition identity, including its legacy directory.
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
    c['layout']['definitions'][0]['path'] = HamiltonDeviceLayoutInteractor.models[fit['plate_model']].definition
    c['hardware_profiles'] = {'installations': {'support': {'revision':1, 'profile':asdict(reference),
        'home':'A', 'endpoint':'H', 'plate_lift_mm':23, 'reference_origins_mm':{'A':[0,0,0], 'H':[0,0,0]}}}}
    owner = HamiltonHardwareResolutionInteractor(profiles)
    pose = owner.resolve(c).origin_mm
    canonical = owner.normalize(c)
    saved = canonical['hardware_profiles']['installations']['support']
    assert 'home' not in saved and saved['reference_origins_mm'] == {'H':[0,0,0]}
    canonical['layout']['layout']['objects'] = [r for r in canonical['layout']['layout']['objects'] if r['id'] != 'A']
    del canonical['execution']['capacities_uL']['A']
    next(r for r in canonical['layout']['layout']['objects'] if r['id']=='B')['origin_mm'] = [10,20,30]
    assert owner.resolve(canonical).origin_mm == pose
    assert owner.resolve(canonical).home is None
    next(r for r in canonical['layout']['layout']['objects'] if r['id']=='H')['origin_mm'] = [0,0,1]
    with pytest.raises(MethodPreparationError, match='H'):
        owner.resolve(canonical)


def test_cytomat_argument_normalization_checks_actual_calls_before_rewriting():
    from culsma_driver_hamilton.simulation.cytomat_exchange import HamiltonCytomatExchangeDecodeInteractor
    owner = HamiltonCytomatExchangeDecodeInteractor()
    module = SimpleNamespace(port=7, stacker=2, level=3)
    source = '\n'.join(['IPG_DeckToCytomat(ML_STAR,"B")', 'IPG_CytomatToDeck(ML_STAR,"B")',
        '::Initialize(7,ThermoScientific_', 'StorePlateByPosition(moduleId,2,3,hslTrue)',
        'GetPlateByPosition(moduleId,2,3,hslTrue)', 'guard unchanged'])
    expected = source.replace('"B"', '"DWP96_D1"').replace('Initialize(7,', 'Initialize(1,').replace('moduleId,2,3,','moduleId,1,1,')
    assert owner.normalize_arguments(source, module, 'B') == expected
    with pytest.raises(SimulationError):
        owner.normalize_arguments(expected, module, 'B')


def test_current_station_overwrites_template_route_and_uses_emitter_port_precedence():
    c = station()
    c['processing'] = {'cytomat': {'module_id':'incubator', 'labware_models':['ABg_96_VB_DWP_2200ul'],
        'loading':'declared_simulation_exchange_fixture', 'stacker':2, 'level':3, 'com_port':8, 'simulation_com_port':7,
        'end_environment':'retain_requested', 'environment':{'co2_percent':5, 'o2_percent':20, 'humidity_percent':90}}}
    raw = {'profile': {'cytomat': {'profile_id':'c5_native_instance_exchange_v1', 'labware':'old'}}, 'state':{}}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw, c)
    assert raw['profile']['cytomat']['profile_id'] == 'c5_com1_slot1_fixture_r1'
    assert raw['profile']['cytomat']['port'] == 8
    assert raw['profile']['cytomat']['labwares'] == ['A','B']


@pytest.mark.parametrize('kind', ['hhs','cytomat','centrifuge','magnet'])
def test_unusable_inventory_plate_does_not_invalidate_an_instrument(kind):
    from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
    c = station()
    c['execution']['pipetting'] = {'aspiration_height_mm':1}
    c['well_positions'] = {name:{'A1':'A1'} for name in ('A','B')}
    rows = c['layout']['layout']['objects']
    rows[1]['angle_deg'] = 90
    if kind == 'cytomat':
        rows[2]['id'] = 'DWP96_CY'
        c['processing'] = {kind:{'module_id':'incubator', 'labware_models':['ABg_96_VB_DWP_2200ul'],
            'loading':'robot_transport_simulation', 'transport_profile':'c5_native_instance_exchange_v1',
            'stacker':1, 'level':1, 'simulation_com_port':1, 'end_environment':'retain_requested',
            'environment':{'co2_percent':5, 'o2_percent':20, 'humidity_percent':90}}}
    elif kind == 'centrifuge':
        rows[2].update(id='DWP96_CE', angle_deg=180)
        c['processing'] = {kind:{'module_id':'spin', 'labware_models':['ABg_96_VB_DWP_2200ul'],
            'loading':'robot_transport_simulation', 'transport_profile':'native_instance_exchange_v1',
            'adapter_id':'0','acceleration_percent':100,'deceleration_percent':100}}
    elif kind == 'magnet':
        rows.append({'id':'rack', 'category':'carrier', 'model':'CAR_HHS_3DWP', 'parent':'default',
                     'site':'54T-29', 'origin_mm':[0,0,0], 'angle_deg':0})
        c['processing'] = {kind:{'module_id':'magnet','labware_models':['ABg_96_VB_DWP_2200ul'],
            'execution':'venus_simulation','kind':'passive_rack','placement':{'carrier':'rack','site':'3'}}}
    validator = next(v for name,_,_,v in HamiltonProcessingConfigurationInteractor.modules if name==kind)()
    assert validator.validate(c)['labware'] == ['A']
    candidates = HamiltonProcessingLabwareInteractor().native_candidates(c,['A','B'],'ABg_96_VB_DWP_2200ul',0)
    assert candidates == ['A']
    target, binding = target_binding('B')
    with pytest.raises(MethodPreparationError):
        HamiltonProcessingLabwareInteractor().select([target],[binding],candidates,'BAD')
    rows[0]['angle_deg'] = 90
    assert validator.validate(c)['labware'] == []


def test_sdk_generated_cancel_recovery_is_accepted_and_mutations_rejected():
    from culsma_driver_hamilton.instruments.pipetting.recovery import HamiltonMonitoringRecovery

    decoder = HamiltonMethodDecodeInteractor()
    originals = SdkPipettingCatalog().load()
    derived = HamiltonMonitoringRecovery().libraries(originals)
    files = decoder.artifacts(derived)
    assert files['pipetting_sdk/Prep_Initialize_002.stp'] != next(
        a.content for a in originals if a.name == 'pipetting_sdk/Prep_Initialize_002.stp')
    assert decoder.libraries(files) == decoder.libraries(decoder.artifacts(originals))
    files['pipetting_sdk/Prep_Initialize_002.stp'] += b'changed'
    with pytest.raises(SimulationError, match='HAM_LOCAL_OEM_CHANGED'):
        decoder.libraries(files)


def test_method_compilation_follows_instrument_contracts_and_ignores_legacy_choice():
    from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
    owner = HamiltonProcessingConfigurationInteractor()
    local_magnet = {'execution':'local_model_only'}
    for legacy in ('stepwise', 'batch', None):
        config = {'execution_strategy': legacy}
        assert owner.can_compose_method(config)
        assert owner.can_compose_method({**config, 'processing': {'magnet':local_magnet}})
        for processing in ({'magnet':local_magnet, 'hhs':{}}, {'cytomat_tubes':{}}, {'hhs_vortex':{}}):
            assert not owner.can_compose_method({**config,'processing':processing})
