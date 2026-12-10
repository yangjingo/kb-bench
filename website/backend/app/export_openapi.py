"""Export the public evaluation API contract consumed by the web SDK."""

import argparse
import json
from pathlib import Path

from fastapi.openapi.utils import get_openapi

from .datasets_api import router as datasets
from .evaluation_api import router as evaluation
from .operations_api import router as operations
from .runs_api import router as runs
from .submissions_api import router as submissions


HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})


def contract():
    routes = [route for router in (datasets, evaluation, runs, submissions, operations) for route in router.routes]
    return get_openapi(title="KB-Bench Evaluation API", version="2.0", routes=routes)


def operation_ids(spec):
    ids = {}
    endpoints = {}
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in HTTP_METHODS:
                continue
            endpoint = f"{method.upper()} {path}"
            identifier = operation.get("operationId")
            if not isinstance(identifier, str) or not identifier.strip():
                raise ValueError(f"Missing operationId for {endpoint}")
            if identifier in ids:
                raise ValueError(f"Duplicate operationId {identifier!r} in {ids[identifier]} and {endpoint}")
            ids[identifier] = endpoint
            endpoints[endpoint] = identifier
    return endpoints


def check_operation_ids(current, baseline=None):
    endpoints = operation_ids(current)
    if baseline is None:
        return
    for endpoint, identifier in operation_ids(baseline).items():
        if endpoint in endpoints and endpoints[endpoint] != identifier:
            raise ValueError(f"operationId changed for {endpoint}: {identifier!r} to {endpoints[endpoint]!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--baseline", type=Path, help="Check operation IDs against a published contract")
    args = parser.parse_args()
    current = contract()
    try:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
        check_operation_ids(current, baseline)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    content = json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not args.output.is_file() or args.output.read_text(encoding="utf-8") != content:
            parser.exit(1, "Evaluation OpenAPI contract changed. Regenerate and review the web SDK.\n")
        return
    args.output.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
