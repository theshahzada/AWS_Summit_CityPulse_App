"""In-process tools for local runs (CITYPULSE_LOCAL_TOOLS=1).

Loads the citypulse Lambda handler from this repository and exposes its five
tools to the agent with the same names and schemas as the Gateway target, so
you can try the agent against real AWS resources without a Gateway.
"""

import functools
import importlib.util
import json
from pathlib import Path

from strands import tool

LAMBDA_DIR = Path(__file__).resolve().parents[2] / "lambda_functions" / "citypulse"

_spec = importlib.util.spec_from_file_location("citypulse_lambda", LAMBDA_DIR / "handler.py")
citypulse_lambda = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(citypulse_lambda)


def _wrap(name):
    fn = citypulse_lambda.TOOLS[name]

    @functools.wraps(fn)  # keep the signature so Strands passes the arguments through
    def run(**kwargs):
        try:
            return fn(**kwargs)
        except Exception as e:  # same contract as the Lambda: errors come back as data
            return {"error": f"{name} failed: {e}"}

    return run


TOOLS = [
    tool(_wrap(spec["name"]), name=spec["name"], description=spec["description"],
         inputSchema={"json": spec["inputSchema"]})
    for spec in json.loads((LAMBDA_DIR / "tool_schema.json").read_text())
]
