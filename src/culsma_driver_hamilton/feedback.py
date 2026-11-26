"""Offline developer CLI for trace observations; never launches vendor software."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .assembly import build_method_trace_reviewer
from .feedback_models import HamiltonTraceRequest
from .models import MethodPreparationError


class HamiltonTraceReviewCLI:
    def main(self, argv=None) -> int:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--manifest", required=True, type=Path)
        parser.add_argument("--trace", required=True, type=Path)
        parser.add_argument("--method-path", required=True, help="Exact absolute Windows method path recorded in the trace")
        parser.add_argument("--encoding", default="cp1252", choices=("cp1252", "utf-8-sig", "utf-16"))
        args = parser.parse_args(argv)
        try:
            result = build_method_trace_reviewer().execute(
                HamiltonTraceRequest(args.manifest, args.trace, args.method_path, args.encoding)
            )
        except (MethodPreparationError, OSError) as error:
            parser.exit(2, f"{getattr(error, 'code', 'HAM_TRACE_IO_ERROR')}: {error}\n")
        print(json.dumps({"schema": "hamilton_method_trace_observation_v1", **asdict(result),
                          "mode": result.mode, "outcome": result.outcome,
                          "authorizes_material_registration": result.authorizes_material_registration}, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(HamiltonTraceReviewCLI().main())
