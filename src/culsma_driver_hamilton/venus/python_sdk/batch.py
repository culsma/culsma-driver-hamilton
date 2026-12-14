"""Compose ordered blocks without letting one instrument consume another's steps."""
from dataclasses import dataclass
from itertools import groupby

from .plan import PythonSdkPlan, unsupported


@dataclass
class BatchProjection:
    station: object
    modules: dict
    layout: object
    compilation: object
    clock: object

    def render(self, operations, kinds, owners):
        rows = list(zip(operations, kinds, strict=True))
        phases = []
        steps = [op.intent.step_id for op in operations]
        for owner, block in groupby(rows, key=lambda row: owners[row[1]]):
            block = list(block)
            expected = {op.intent.step_id for op, _ in block}
            projected = owner.project_block(block, self)
            if {s for p in projected for s in PythonSdkPlan.members(p)} != expected:
                unsupported('An SDK module crossed an operation boundary or omitted a statement')
            phases.extend(projected)
        resources = {a.name: a for a in self.layout.artifacts if not a.name.endswith(('.hsl', '.stp'))}
        if self.compilation:
            for a in self.compilation.artifacts:
                if a.name != PythonSdkPlan.entrypoint:
                    resources.setdefault(a.name, a)
            resources.update({a.name: a for a in self.compilation.report_artifacts()})
        plan = PythonSdkPlan.artifact(steps, phases, resources['layout_generated.lay'].sha256)
        artifacts = (plan, *resources.values())
        return artifacts, plan.name, PythonSdkPlan.summary(artifacts)
