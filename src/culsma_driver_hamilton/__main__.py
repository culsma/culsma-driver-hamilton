"""Developer tool for pinned methods, not the Culsma language compile entrypoint."""
import argparse
from pathlib import Path
from .assembly import build_method_exporter
from .models import HamiltonMethodRequest, MethodPreparationError


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare a pinned Hamilton device method; does not compile CULS or run hardware")
    parser.add_argument("--method", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--layout", type=Path, help="Commissioned VENUS layout file")
    args = parser.parse_args()
    try:
        path = build_method_exporter().execute(HamiltonMethodRequest(args.method, args.environment, args.layout), args.output_dir)
    except MethodPreparationError as error:
        import json
        details = json.dumps({'diagnostics': error.diagnostics}) + '\n' if error.diagnostics else ''
        parser.exit(2, f"{error.code}: {error}\n{details}")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
