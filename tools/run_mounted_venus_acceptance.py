"""Run a wheel through the normal OS CULS path in an isolated VENUS simulation.

Usage: installed-python run_mounted_venus_acceptance.py
The adjacent device.json, case.culs and driver wheel are acceptance inputs.
This never installs into the product or opens a physical execution session.
"""
from pathlib import Path
from hashlib import sha256
from dataclasses import asdict
import json
import os
import sys
import traceback
import zipfile

ROOT = Path(__file__).resolve().parent
REPORT = {"state": "starting", "mode": "simulation", "physical_execution": False}


def save_report():
    (ROOT / "result.json").write_text(json.dumps(REPORT, indent=2, default=str), encoding="utf-8")


def main():
    wheel, = ROOT.glob("*.whl")
    REPORT["wheel_sha256"] = sha256(wheel.read_bytes()).hexdigest()
    overlay = ROOT / "wheel"
    overlay.mkdir(exist_ok=False)
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(overlay)
    sys.path.insert(0, str(overlay))
    import culsma_driver_hamilton
    assert Path(culsma_driver_hamilton.__file__).is_relative_to(overlay)
    REPORT["driver_path"] = culsma_driver_hamilton.__file__
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.driver_framework.execution_mode import ExecutionMode, ExecutionSelection
    from culsma_os.program_manager.models import HostBuildContext, RunRequest
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory

    work = Path(os.environ["LOCALAPPDATA"]) / "CulsmaOS" / ("mounted-sim-" + ROOT.name)
    work.mkdir(exist_ok=False)
    REPORT["workspace"] = str(work)
    venus = work / "venus"
    os.environ["CULSMA_HAMILTON_VENUS_WORKSPACE"] = str(venus)
    for key in ("CULSMA_HAMILTON_VENUS_LEGACY_CONFIG", "CULSMA_HAMILTON_LABWARE_ROOT", "CULSMA_HAMILTON_PRIVATE_LABWARE"):
        os.environ.pop(key, None)
    station = Path(os.environ["LOCALAPPDATA"]) / "CulsmaOS/windows-preview"
    agent = json.loads((station / "agent/agent.json").read_text(encoding="utf-8-sig"))
    route = agent.get("venus")
    if not route:
        routes = {(m["venus_port"], m["trace_directory"]) for m in agent["methods"] if m.get("venus_port")}
        assert len(routes) == 1
        port, logs = routes.pop()
        route = {"port": port, "trace_directory": logs}
    selection = ExecutionSelection(ExecutionMode.SIMULATION, "venus")
    conf = json.loads((ROOT / "device.json").read_text(encoding="utf-8"))
    assert conf["mode"] == "simulation" and conf["execution_selection"] == selection.as_record()
    conf["venus"] = route
    cfg = work / "device.json"
    cfg.write_text(json.dumps(conf), encoding="utf-8")
    source = ROOT / "case.culs"
    REPORT.update(source_sha256=sha256(source.read_bytes()).hexdigest(), state="preparing")
    save_report()
    compiled = CompilationInteractor().compile([source])
    app = OSApplicationFactory({"hamilton-venus": HamiltonOSDeviceFactory()}).build(
        HostBuildContext(work / "os.sqlite3", "hamilton-venus", cfg, work / "artifacts",
                         station_id="mounted-venus-sim", station_root=work / "station", execution_selection=selection))
    try:
        app.client.start()
        run = app.client.submit_run(RunRequest(compiled.plan, compiled.state))
        REPORT["run_id"] = run
        plan = app.client.setup_plan(run)
        app.client.begin_setup(run, plan["fingerprint"])
        app.client.confirm_setup(run, plan["fingerprint"], True, "simulation_fixture")
        REPORT["state"] = "running"
        save_report()
        app.client.run_until_settled(run)
        record = app.client.get_run(run)
        REPORT.update(status=record.status, error=record.error, body_error=record.body_error)
        (ROOT / "os-report.json").write_text(json.dumps(asdict(app.client.result(run)), default=str), encoding="utf-8")
    finally:
        app.close()
    receipts = []
    for log in sorted(venus.glob("jobs/executions/*/process.log")):
        data = json.loads(log.read_text())
        trace = log.with_name("vendor-trace.trc")
        valid = (data.get("simulation_requested") is True and data.get("physical_execution") is False
                 and data.get("start_requests") == 1 and data.get("vendor_cleanup_completed") is True
                 and data.get("outcome") == "completed" and data.get("final_run_state") == 0
                 and trace.is_file() and sha256(trace.read_bytes()).hexdigest() == data.get("trace_sha256"))
        receipts.append({"valid": valid, **data})
    REPORT["receipts"] = receipts
    methods = list(venus.glob("jobs/executions/*/execution/execution_batch_generated.hsl"))
    REPORT["mounted_calls"] = [line.strip() for path in methods for line in path.read_text().splitlines()
                               if "::MountedTraverse(" in line]
    REPORT["trace_moves"] = [line.strip() for trace in venus.glob("jobs/executions/*/vendor-trace.trc")
                             for line in trace.read_text(encoding="cp1252", errors="replace").splitlines()
                             if "MOUNTED_TRAVERSE" in line]
    assert REPORT["status"] == "completed", REPORT
    assert receipts and all(item["valid"] for item in receipts), receipts
    assert len(REPORT["mounted_calls"]) == 3 and all("260.2" in line for line in REPORT["mounted_calls"]), REPORT["mounted_calls"]
    requests = [line for line in REPORT["trace_moves"] if "request=" in line]
    moves = [line for line in requests if "A1PMDN" in line]
    retracts = [line for line in requests if "A1PMDU" in line]
    assert len(moves) == 3 and all("&th2602 0000 0000 0000 0000 0000 0000 0000&" in line for line in moves), moves
    assert len(retracts) == 3 and all("pn01zj2602" in line for line in retracts), retracts
    assert sum("simulated; physical travel unverified" in line for line in REPORT["trace_moves"]) == 6
    REPORT["state"] = "passed"


if __name__ == "__main__":
    try:
        main()
    except Exception:
        REPORT.update(state="failed", exception=traceback.format_exc())
    save_report()
    print(json.dumps({key: value for key, value in REPORT.items() if key != "receipts"}, indent=2))
    sys.exit(0 if REPORT["state"] == "passed" else 1)
