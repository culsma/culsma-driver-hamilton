"""Instrument-independent batch command contributions; no vendor command strings."""
from dataclasses import dataclass
from typing import Mapping, Protocol


@dataclass(frozen=True)
class NativeActionContext:
    device: object
    settings: dict
    execution: object
    clock: object
    transport: object = None
    motion_present: bool = False
    parallel_waves: tuple = ()


class NativeActionModule(Protocol):
    def render(self, intent, context: NativeActionContext) -> list[str]: ...
    def report(self, context: NativeActionContext) -> dict: ...


class NativeActionModules:
    def __init__(self, modules: Mapping[str, NativeActionModule]):
        self.modules = dict(modules)

    @classmethod
    def standard(cls):
        from .instruments.centrifuge.batch import CentrifugeBatchAction
        from .instruments.heater_shaker.batch import HeaterShakerBatchAction
        from .instruments.incubator.batch import IncubationBatchAction
        return cls({'centrifuge': CentrifugeBatchAction(), 'hhs': HeaterShakerBatchAction(),
                    'cytomat': IncubationBatchAction()})

    def render(self, kind, intent, context):
        return self.modules[kind].render(intent, context)

    def reports(self, contexts):
        values = {}
        for kind, context in contexts.items():
            values.update(self.modules[kind].report(context))
        return values
