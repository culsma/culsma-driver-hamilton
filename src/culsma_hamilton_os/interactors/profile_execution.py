"""Expose the station method catalogue and simulation loading at the OS boundary."""
from copy import deepcopy
from hashlib import sha256
import json
from culsma_os.device_manager.instruments.applicability import ProfileOperationContext
from culsma_os.device_manager.instruments.models import ModuleProfileError
from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
from .module_methods import HamiltonModuleMethodInteractor


class HamiltonProfileMethodContext:
    """Shared offline profile resolution used by preview and execution."""
    def instrument_profile_methods(self, layout_revision):
        revision = sha256(json.dumps(self.station_configuration, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        return HamiltonModuleMethodInteractor(self.station_configuration, revision, layout_revision, self.layout_profile)

    def profile_operation_context(self, run_id, intent, bindings):
        labwares = self.device_layout.execute(self.station_configuration['layout'])
        indexed = {b.reference.container_id: b for b in bindings}
        if len(indexed) != len(bindings): raise ModuleProfileError('PROFILE_BINDINGS_AMBIGUOUS')
        if hasattr(intent, 'aliquots'):
            # Applicability needs stroke volumes before the run has a loading snapshot.
            # Use the compiler's splitter without constructing an executable method.
            from decimal import Decimal
            from culsma_driver_hamilton.translators.transfer import HamiltonTransferTranslator
            converted = intent
            execution = self.configuration['execution']
            channel = execution['channel']
            tip_model = labwares[execution['tips']['labware']]['model']
            maximum = min(channel['max_volume_uL'], self.device_layout.models[tip_model].tip_capacity_uL)
            available = len(self.tip_positions) - self.next_tip_index
            draws = []
            translator = HamiltonTransferTranslator()
            resolution = channel['volume_resolution_uL']
            quantum = Decimal(str(resolution)) if resolution is not None else None
            for aliquot in converted.aliquots:
                draws.extend(translator.stroke_volumes(aliquot.volume_uL, Decimal(str(channel['min_volume_uL'])),
                    Decimal(str(maximum)), quantum,
                    available-len(draws), converted))
            volumes = tuple(map(float, draws))
            source = tuple(sorted({labwares[indexed[a.source.container_id].labware]['model'] for a in intent.aliquots}))
            destination = (labwares[indexed[intent.target.container_id].labware]['model'],)
            tip = (labwares[self.station_configuration['execution']['tips']['labware']]['model'],)
            from culsma_driver_hamilton.interactors.magnetic_interactor import HamiltonMagneticInteractor
            magnetic = HamiltonMagneticInteractor.is_flowthrough(intent)
            return ProfileOperationContext(run_id, intent.step_id,
                'magnetic_flowthrough_transfer' if magnetic else 'transfer', source, destination, tip,
                volumes, ('magnetically_held',) if magnetic else ())
        if getattr(intent, 'capability', None) == 'magnetic_separation':
            source = tuple(sorted({labwares[indexed[t.container_id].labware]['model'] for t in intent.targets}))
            return ProfileOperationContext(run_id, intent.step_id, 'magnetic_separation', source)
        raise ModuleProfileError('PROFILE_OPERATION_UNSUPPORTED')


class HamiltonProfiledDeviceExecutionInteractor(HamiltonProfileMethodContext, HamiltonDeviceExecutionInteractor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.station_configuration = deepcopy(self.configuration)

    def configure_simulation_loading(self, request):
        """Optional OS loading port; no preparation data is inferred from actions."""
        configure = getattr(self.backend, 'configure_loading', None)
        if configure is None:
            return
        if self.station_configuration['mode'] != 'simulation' or request.configuration_revision != self.revision:
            raise ModuleProfileError('SIMULATION_LOADING_CONFIGURATION_STALE')
        from culsma_driver_hamilton.interactors.workspace_interactor import HamiltonWorkspaceInteractor
        catalogue = HamiltonWorkspaceInteractor(self.station_configuration, self.layout_profile, self.transfer_assessor).describe()
        configure(request.run_id, request.plan_fingerprint, self.station_configuration,
            catalogue, request.loadout, request.supplies)
