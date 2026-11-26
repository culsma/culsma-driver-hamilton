"""Normal console trials own independent state; persisted runs retain their receipts."""
from hashlib import sha256
from pathlib import Path
from copy import deepcopy
from dataclasses import asdict
import json
from .interactors import HamiltonLocalSimulationInteractor
from .repository import FileHamiltonSimulationRepository
from .models import SimulationError


class HamiltonRunSimulationInteractor(HamiltonLocalSimulationInteractor):
    simulation_scope = 'run'
    supports_tip_loads = False
    supports_local_hhs_vortex = True
    processing_requires_native_batch = True

    def __init__(self, workspace, loadout_path):
        self.workspace = Path(workspace)
        self.run_id = None
        # Workspace previews are readonly observations of the initial loadout.
        super().__init__(FileHamiltonSimulationRepository(self.workspace/'preview'), loadout_path)

    def begin_simulation_run(self, run_id):
        if not isinstance(run_id, str) or not run_id:
            raise SimulationError('HAM_LOCAL_RUN_ID_REQUIRED')
        if self.run_id == run_id:
            return
        key = sha256(run_id.encode()).hexdigest()
        self.repository = FileHamiltonSimulationRepository(self.workspace/'runs'/key)
        self.run_id = run_id
        self.check_ready()

    def execute(self, prepared, attempt_id):
        if self.run_id is None:
            raise SimulationError('HAM_LOCAL_RUN_ID_REQUIRED')
        return super().execute(prepared, attempt_id)

    def initialize(self):
        profile, ledger = super().initialize()
        if 'simulation_loadout' in ledger:
            profile, _ = self.transfer.loadout(ledger['simulation_loadout'])
        return profile, ledger

    def configure_loading(self, run_id, fingerprint, configuration, catalogue, loadout, supplies):
        """Pin starting conditions once; never reset an attempted run."""
        if self.run_id != run_id:
            raise SimulationError('HAM_LOCAL_RUN_ID_REQUIRED')
        from ..interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
        raw = HamiltonSimulationLoadingInteractor().build_loadout(
            self.repository.read_loadout(self.loadout_path), configuration, catalogue, loadout, supplies)
        _, initial = self.transfer.loadout(raw)
        identity = {'plan_fingerprint': fingerprint,
            'loadout_sha256': sha256(json.dumps(raw, sort_keys=True, allow_nan=False).encode()).hexdigest()}
        with self.repository.lock():
            _, ledger = self.initialize()
            if ledger.get('simulation_loading') == identity:
                return
            if ledger['attempts'] or ledger['state']['revision'] != 0:
                raise SimulationError('HAM_SIMULATION_LOADING_ALREADY_STARTED')
            ledger.update(simulation_loading=identity, simulation_loadout=deepcopy(raw), state=asdict(initial))
            self.repository.save(ledger)
