"""Associate one generated method with one trace and preserve raw observations.

No retry, inventory mutation, Agent release or success receipt is produced here.
The parser deliberately does not interpret native result arrays or infer mode.
"""

from hashlib import sha256
import json
import ntpath
import re

from ..feedback_models import (
    HamiltonActionReturnObservation,
    HamiltonMethodTraceReport,
    HamiltonTraceEvent,
    HamiltonTraceRequest,
)
from ..models import MethodPreparationError
from ..repositories.method_trace import HamiltonTraceRepositoryPort


class HamiltonMethodTraceInteractor:
    def __init__(self, repository: HamiltonTraceRepositoryPort):
        self.repository = repository

    def decode(self, raw: bytes, encoding: str) -> str:
        if encoding not in ("cp1252", "utf-8-sig", "utf-16"):
            raise MethodPreparationError("HAM_TRACE_ENCODING_UNSUPPORTED", encoding)
        try:
            return raw.decode(encoding, errors="strict")
        except UnicodeError as error:
            raise MethodPreparationError("HAM_TRACE_ENCODING_INVALID", encoding) from error

    def parse_events(self, text: str) -> tuple[HamiltonTraceEvent, ...]:
        pattern = re.compile(
            r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) "
            r"(.+?)\s*:\s+(.+?) - ([A-Za-z]+);\s*(.*)$"
        )
        events = []
        for line, raw in enumerate(text.splitlines(), 1):
            match = pattern.fullmatch(raw)
            if match:
                timestamp, source, operation, status, detail = match.groups()
                events.append(HamiltonTraceEvent(line, timestamp, source.strip(), operation,
                                                status.lower(), detail, raw))
        return tuple(events)

    def expected_actions(self, manifest: dict, method_path: str) -> tuple[tuple[str, str, str], ...]:
        if (not isinstance(manifest, dict)
                or manifest.get("schema") != "hamilton_resolved_transfer_compilation_v1"
                or manifest.get("entrypoint") != "transfer_generated.hsl"
                or not isinstance(method_path, str) or not ntpath.isabs(method_path)
                or ntpath.basename(method_path).casefold() != manifest["entrypoint"]):
            raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Expected generated method and absolute Windows path")
        mappings = manifest.get("source_mapping")
        if not isinstance(mappings, list) or not mappings:
            raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Missing action mapping")
        actions = []
        for mapping in mappings:
            if not isinstance(mapping, dict) or any(
                not isinstance(mapping.get(key), str) or not mapping[key]
                for key in ("step_id", "stroke_id", "native_action")
            ):
                raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Invalid action mapping")
            if mapping["native_action"] not in ("tip_pickup", "aspirate", "dispense", "tip_eject"):
                raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Unsupported action")
            actions.append((mapping["step_id"], mapping["stroke_id"], mapping["native_action"]))
        if len({(stroke, action) for _, stroke, action in actions}) != len(actions):
            raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Ambiguous action mapping")
        return tuple(actions)

    def select_method(self, events, method_path):
        starts = tuple(e for e in events if e.source == "SYSTEM" and e.status == "start"
                       and e.operation in ("Analyze method", "Execute method"))
        if not starts:
            raise MethodPreparationError("HAM_TRACE_METHOD_MISSING", "No method path anchor")
        for operation in ("Analyze method", "Execute method"):
            if sum(e.operation == operation for e in starts) > 1:
                raise MethodPreparationError("HAM_TRACE_AMBIGUOUS_RUN", "Supply exactly one run trace")
        for event in starts:
            if (not event.detail.startswith("Method file ") or
                    ntpath.normcase(ntpath.normpath(event.detail[len("Method file "):])) !=
                    ntpath.normcase(ntpath.normpath(method_path))):
                raise MethodPreparationError("HAM_TRACE_METHOD_MISMATCH", event.raw)
        return starts

    def completed_system_events(self, events, operation):
        return tuple(e for e in events if e.source == "SYSTEM"
                     and e.operation == operation and e.status == "complete")

    def execute(self, request: HamiltonTraceRequest) -> HamiltonMethodTraceReport:
        manifest_raw = self.repository.read(request.manifest_path)
        trace_raw = self.repository.read(request.trace_path)
        try:
            manifest = json.loads(manifest_raw.decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise MethodPreparationError("HAM_TRACE_MANIFEST_INVALID", "Invalid JSON") from error
        actions = self.expected_actions(manifest, request.expected_method_path)
        events = self.parse_events(self.decode(trace_raw, request.encoding))
        anchors = self.select_method(events, request.expected_method_path)
        execution = tuple(e for e in anchors if e.operation == "Execute method")
        in_run = tuple(e for e in events if execution and e.line > execution[0].line)
        markers = tuple(e for e in in_run if e.source == "USER" and e.operation == "Trace"
                        and e.status == "complete" and e.detail.startswith("[CULSMA] "))
        body = tuple(e for e in markers if e.detail ==
                     "[CULSMA] BODY_RETURNED; cleanup and final device outcome unverified")
        errors = tuple(e for e in markers if e.detail ==
                       "[CULSMA] BODY_ERROR; aborting; physical state unknown")
        returns = {(stroke, action): [] for _, stroke, action in actions}
        diagnostics = ["HAM_TRACE_ATTEMPT_UNVERIFIED", "HAM_TRACE_MODE_UNVERIFIED"]
        seen_order = []
        for event in markers:
            if not event.detail.startswith("[CULSMA] CALL_RETURNED "):
                continue
            match = re.fullmatch(r"\[CULSMA\] CALL_RETURNED (\S+) (\S+) index=(\d+) value=(.*)", event.detail)
            if not match or (match[1], match[2]) not in returns:
                diagnostics.append("HAM_TRACE_UNMAPPED_RETURN")
                continue
            key = (match[1], match[2])
            if not returns[key]:
                seen_order.append(key)
            elif any(e.detail.split(" index=", 1)[1].split(" value=", 1)[0] == match[3] for e in returns[key]):
                diagnostics.append("HAM_TRACE_DUPLICATE_RETURN_INDEX")
            returns[key].append(event)
            if body and event.line > body[0].line:
                diagnostics.append("HAM_TRACE_RETURN_AFTER_BODY")
        expected_order = [(stroke, action) for _, stroke, action in actions]
        if seen_order != [key for key in expected_order if returns[key]]:
            diagnostics.append("HAM_TRACE_RETURN_ORDER_MISMATCH")
        if any(not values for values in returns.values()):
            diagnostics.append("HAM_TRACE_RETURN_EVIDENCE_MISSING")
        if len(body) > 1 or len(errors) > 1 or (body and errors):
            diagnostics.append("HAM_TRACE_CONFLICTING_BODY_MARKERS")
        if not execution:
            diagnostics.append("HAM_TRACE_EXECUTION_NOT_OBSERVED")
        if not body:
            diagnostics.append("HAM_TRACE_BODY_RETURN_NOT_OBSERVED")
        if not self.completed_system_events(in_run, "End method"):
            diagnostics.append("HAM_TRACE_METHOD_END_NOT_OBSERVED")
        # Native 'complete' may contain er53. Retain the raw packet for review;
        # do not treat the outer completion status as firmware success.
        attention = tuple(e for e in events if e.status in ("error", "failed", "aborted", "warning")
                          or re.search(r"\b[A-Z][A-Z0-9]*er(?!00)[0-9]{2}", e.detail))
        if attention or errors:
            diagnostics.append("HAM_TRACE_REQUIRES_REVIEW")
        analysis = tuple(e for e in events if e.source == "SYSTEM" and
                         e.operation == "Analyze method" and e.status == "complete")
        return HamiltonMethodTraceReport(
            sha256(manifest_raw).hexdigest(), sha256(trace_raw).hexdigest(), request.expected_method_path,
            analysis, execution, body, errors, self.completed_system_events(in_run, "Execute method"),
            self.completed_system_events(in_run, "End method"),
            tuple(HamiltonActionReturnObservation(step, stroke, action, tuple(returns[(stroke, action)]))
                  for step, stroke, action in actions), attention, tuple(dict.fromkeys(diagnostics)),
        )
