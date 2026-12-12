# SPDX-License-Identifier: MPL-2.0
"""Independent, offline example for the acquisition layer. No permstore import."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys


def require(ok, message):
    if not ok:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, f"duplicate JSON field: {name}")
        result[name] = value
    return result


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    require(isinstance(data, dict), "expected a JSON object")
    return data


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def editions(source, field):
    values = source.get(field)
    require(isinstance(values, list) and all(nonempty(i) for i in values),
            f"expected a list of edition identifiers for {field}")
    require(len(values) == len(set(values)), f"duplicate edition in {field}")
    return set(values)


def source_status(source, report):
    sources = report.get("sources")
    require(isinstance(sources, dict) and isinstance(sources.get(source), dict),
            f"unknown source: {source}")
    record = sources[source]
    due, acquired = editions(record, "due"), editions(record, "acquired")
    require(due, "source report needs an explicit non-empty list of due editions")
    return {"source": source, "due_count": len(due), "acquired_due": len(due & acquired),
            "missing": sorted(due - acquired), "other_acquisitions": sorted(acquired - due)}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
        report = read_object(args.report)
        when = report.get("as_of")
        require(nonempty(when) and datetime.fromisoformat(when).tzinfo is not None,
                "report needs an ISO timestamp with time zone")
        result = source_status(args.source, report)
        review = bool(result["missing"])
        if args.json:
            print(json.dumps({"schema": 1, "as_of": when, "review": review, **result},
                             sort_keys=True))
        else:
            print(f"Saved report    {when}")
            print(f"{result['source']}    {result['acquired_due']}/{result['due_count']} due editions acquired")
            for name in result["missing"]:
                print(f"  MISSING  {name}")
            for name in result["other_acquisitions"]:
                print(f"  OUTSIDE SCHEDULE  {name}")
        return 1 if review else 0
    except (OSError, ValueError, RecursionError) as error:
        if "--json" in argv:
            print(json.dumps({"schema": 1, "error": str(error)}))
        else:
            print(f"release_check: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
