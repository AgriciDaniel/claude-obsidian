"""Ask a person before the core deletes history or takes over a lock.

The rule lives in ``scripts/approval_gate.py``, a file shared with other
plugins. This module only loads it and describes what is about to happen.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
APP = "claude-obsidian"
NAMES_IN_PROMPT = 6


def _gate() -> Any:
    loaded = sys.modules.get("approval_gate")
    if loaded is not None:
        return loaded
    path = PLUGIN_ROOT / "scripts" / "approval_gate.py"
    spec = importlib.util.spec_from_file_location("approval_gate", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the approval gate: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules["approval_gate"] = module
    return module


def refuse_unneeded_plan(plan_id: str | None) -> None:
    """Stop a run that got a plan but would act without an approval.

    It is not the run the person approved: the server, for one, is another.
    """

    if plan_id:
        error = (
            "this run needs no approval, so it is not the run of that plan. "
            "Nothing was done. Leave out --plan, or repeat the command of the plan"
        )
        print(json.dumps({"status": "refused", "done": False, "error": error}, indent=2))
        raise SystemExit(4)


def keep_server_in_plan(url: str) -> None:
    """Add the resolved address to the arguments that the plan will run again.

    It may come from OLLAMA_URL, which the approved run does not have.
    """

    sys.argv[1:1] = ["--ollama-url", url]


def require_person(
    plan_id: str | None,
    *,
    action: str,
    vault: Path,
    items: int,
    details: Sequence[str],
    params: Mapping[str, Any],
    subject: bytes,
) -> None:
    """Return only when a person approved exactly this; otherwise print and exit."""

    _gate().gate_or_exit(
        plan_id,
        app=APP,
        action=action,
        target=vault.name or str(vault),
        items=items,
        max_cost_usd="0",
        details=[f"vault: {vault}", *details],
        params={"vault": str(vault), **params},
        inputs={"subject": subject},
    )


def require_person_for_deletion(
    plan_id: str | None,
    *,
    kind: str,
    vault: Path,
    names: Sequence[str],
    keep_last: int,
    note: str = "",
) -> None:
    """Approve the deletion of exactly ``names``, oldest first."""

    shown = ", ".join(names[:NAMES_IN_PROMPT])
    if len(names) > NAMES_IN_PROMPT:
        shown += f" and {len(names) - NAMES_IN_PROMPT} more"
    require_person(
        plan_id,
        action=f"permanently delete {len(names)} {kind}",
        vault=vault,
        items=len(names),
        details=[
            f"deletes {len(names)}, oldest first: {shown}",
            f"keeps the newest: {keep_last}",
            *([note] if note else []),
        ],
        params={"kind": kind, "keep_last": keep_last},
        subject=json.dumps(list(names)).encode("utf-8"),
    )
