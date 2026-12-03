#!/usr/bin/env python3
"""The shared byte envelopes and scripts stay importable where annotation syntax matters.

``claude_obsidian.limits`` is imported by the mutation engine, and therefore by
the CLI and the hooks, on whatever interpreter the user has. Its
``ledger_capacity_message`` annotates a parameter as ``int | str``; that syntax
is evaluated at function-definition time before Python 3.10 unless the module
postpones annotations, which made the whole package fail to import on 3.9.
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claude_obsidian.limits import ledger_capacity_message


def _has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ):
            return True
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        break
    return False


def _annotation_contains_bitor(node: ast.AST | None) -> bool:
    if node is None:
        return False
    return any(
        isinstance(child, ast.BinOp) and isinstance(child.op, ast.BitOr)
        for child in ast.walk(node)
    )


def _uses_pep604_annotation(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _annotation_contains_bitor(node.returns):
                return True
            args = (
                list(node.args.posonlyargs)
                + list(node.args.args)
                + list(node.args.kwonlyargs)
                + ([node.args.vararg] if node.args.vararg else [])
                + ([node.args.kwarg] if node.args.kwarg else [])
            )
            if any(_annotation_contains_bitor(arg.annotation) for arg in args):
                return True
        elif isinstance(node, ast.AnnAssign):
            if _annotation_contains_bitor(node.annotation):
                return True
    return False


class LimitsAnnotationTests(unittest.TestCase):
    def test_annotations_are_postponed(self) -> None:
        self.assertEqual(
            ledger_capacity_message.__annotations__,
            {"relative": "str", "size": "int | str", "return": "str"},
        )

    def test_message_keeps_the_capacity_bound(self) -> None:
        message = ledger_capacity_message("wiki/meta/ledgers/source-ledger.json", 12)
        self.assertIn("12 bytes", message)
        self.assertIn("16777216 bytes", message)

    def test_all_package_and_script_pep604_annotations_are_postponed(self) -> None:
        offenders: list[str] = []
        for directory in (ROOT / "claude_obsidian", ROOT / "scripts"):
            for path in sorted(directory.rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                if _uses_pep604_annotation(tree) and not _has_future_annotations(tree):
                    offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(
            [],
            offenders,
            f"Modules using PEP 604 `|` annotations must declare `from __future__ import annotations`: {offenders}",
        )


if __name__ == "__main__":
    unittest.main()
