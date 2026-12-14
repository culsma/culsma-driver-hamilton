"""Compose pipetting action modules without feature branches in shared stages."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from culsma_driver_hamilton.operations import TransferPlan
from .models import HamiltonTransferPayload, HamiltonTransferStroke, HamiltonLiquidPosition
from .monitoring import PipettingMonitoring
from .compilation_models import HamiltonCompilationResult, HamiltonHslProfile, HamiltonTransferFragment


class AspirationProfileSource(Protocol):
    def resolve(self, labware, tip_rack, channel, liquid_class, support): ...


@dataclass(frozen=True)
class AspirationPreviewProfile:
    tip_positions: tuple[HamiltonLiquidPosition, ...]
    monitoring: PipettingMonitoring
    channel_batches: tuple = ()


@dataclass(frozen=True)
class StrokeAspirationContext:
    plan: TransferPlan[HamiltonTransferPayload]
    stroke: HamiltonTransferStroke
    profile: HamiltonHslProfile | AspirationPreviewProfile
    profiles: AspirationProfileSource
    before: Decimal | None
    support: str


class PipettingActionModule(Protocol):
    def select_aspiration(self, context: StrokeAspirationContext): ...
    def lower(self, fragments: tuple[HamiltonTransferFragment, ...], profile: HamiltonHslProfile): ...
    def finish(self, result: HamiltonCompilationResult) -> HamiltonCompilationResult: ...


class PipettingActionModules:
    def __init__(self, modules: tuple[PipettingActionModule, ...]):
        self.modules = modules

    @classmethod
    def standard(cls):
        from .mixing import HamiltonContinuousMixing
        from .strategy_report import StrategyReport
        return cls((HamiltonContinuousMixing(), StrategyReport()))

    def select_aspiration(self, context):
        for module in self.modules:
            decision = module.select_aspiration(context)
            if decision is not None:
                return decision
        return None

    def lower(self, fragments, profile):
        for module in self.modules:
            fragments, profile = module.lower(fragments, profile)
        return fragments, profile

    def finish(self, result):
        for module in self.modules:
            result = module.finish(result)
        return result
