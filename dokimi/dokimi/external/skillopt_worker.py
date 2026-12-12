# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""JSON worker run by the interpreter that has the optional SkillOpt package."""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

VERSION = "0.2.0"


def reflect(request: dict[str, Any]) -> dict[str, Any]:
    skillopt = import_module("skillopt")
    if skillopt.__version__ != VERSION:
        return {"error": f"Install the supported SkillOpt {VERSION} revision"}
    analyst: Any = import_module("skillopt.gradient.reflect")
    patcher = import_module("skillopt.optimizer.skill")
    prompt: dict[str, str] = {}
    response = request.get("response")

    def capture_completion(*, system: str, user: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        prompt.update(system=system, user=user)
        return response if response is not None else '{"patch": {"edits": []}}', {}

    # Own the single completion at the Dokimi boundary. Upstream still builds
    # the prompt, interprets the reply, enforces the edit budget and applies it.
    analyst.chat_optimizer = capture_completion
    examples = request["examples"]
    with TemporaryDirectory() as directory:
        items = []
        for index, example in enumerate(examples):
            identifier = str(index)
            path = Path(directory) / identifier
            path.mkdir()
            (path / "conversation.json").write_text(json.dumps([
                {"role": "assistant", "content": example["answer"]},
                {"role": "system", "content": example["feedback"]},
            ]), encoding="utf-8", errors="replace")
            items.append({
                "id": identifier, "hard": 0, "soft": example["score"] / 100,
                "task_description": example["question"],
            })
        result = analyst.run_error_analyst_minibatch(
            request["body"], items, directory, edit_budget=request["edit_budget"],
        )
    if not prompt:
        return {"error": "SkillOpt could not interpret the proposal"}
    if response is None:
        return {"version": VERSION, **prompt}
    if result is None:
        return {"version": VERSION, "invalid_reply": "SkillOpt could not interpret the proposal"}
    patch = result.get("patch")
    if not isinstance(patch, dict) or not isinstance(patch.get("edits"), list):
        return {"version": VERSION, "invalid_reply": "SkillOpt returned an invalid patch"}
    body, edit_reports = patcher.apply_patch_with_report(request["body"], patch)
    return {"version": VERSION, "body": body, "statuses": [edit["status"] for edit in edit_reports]}


def main() -> None:
    with redirect_stdout(sys.stderr):
        try:
            output = reflect(json.load(sys.stdin))
        except RecursionError:
            output = {"error": "SkillOpt request is nested too deeply"}
        except ModuleNotFoundError:
            output = {"error": "Install SkillOpt and its dependencies in --skillopt-python"}
    print(json.dumps(output))


if __name__ == "__main__":
    main()
