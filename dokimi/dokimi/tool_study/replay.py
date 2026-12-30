# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Replay historical public names against stable operation IDs."""

from dokimi.files import InputError

from .interface_graph import check_graph, public_names


def replay(base: dict, candidate: dict) -> dict:
    before, after = check_graph(base), check_graph(candidate)
    if base["interface"] != candidate["interface"]:
        raise InputError("compatibility requires the same interface")
    routes = {name: key for key, op in after.items() for name in public_names(op)}
    cases = []
    for key, op in before.items():
        for name in public_names(op):
            actual = routes.get(name)
            cases.append({"name": name, "expected": key, "actual": actual,
                          "result": "preserved" if actual == key else "missing" if actual is None else "redirected"})
    broken = sum(c["result"] != "preserved" for c in cases)
    return {"interface": base["interface"], "cases": cases, "broken": broken, "status": "regression" if broken else "no_observed_regression"}


def check_callers(report: dict, before: dict, after: dict) -> dict:
    """Include independent checker results for the same legacy caller suite."""
    from .compare import compare

    if before["interface"] != report["interface"]:
        raise InputError("caller study and graph interfaces differ")
    callers = compare(before, after)
    counts = callers["candidate"]
    if report["broken"] or callers["status"] == "regression":
        status = "regression"
    elif callers["status"] == "inconclusive" or counts["successes"] != callers["pairs"]:
        status = "inconclusive"
    else:
        status = "no_observed_regression"
    return {**report, "callers": callers, "status": status}
