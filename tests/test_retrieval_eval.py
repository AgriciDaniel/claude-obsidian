#!/usr/bin/env python3
"""Independent metric arithmetic, label safety, and offline fixture acceptance."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import claude_obsidian.retrieval_eval as evaluation
from claude_obsidian.paths import supports_confined_dirfd
from claude_obsidian.retrieval_eval import (
    EvaluationError,
    QUERY_SCHEMA,
    load_queries,
    provision_fixture,
    run_quality,
    score_ranked_pages,
)


def labels(path: Path, queries: list[dict]) -> Path:
    path.write_text(json.dumps({"schema": QUERY_SCHEMA, "queries": queries}), encoding="utf-8")
    return path


def snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {path.relative_to(root).as_posix(): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
            for path in root.rglob("*") if path.is_file()}


class MetricTests(unittest.TestCase):
    def test_hand_calculated_recall_and_reciprocal_rank(self) -> None:
        result = score_ranked_pages(["wiki/X.md", "wiki/A.md", "wiki/A.md", "wiki/B.md"], ["wiki/A.md", "wiki/B.md"])
        self.assertEqual(result["recall_at_1"], 0)
        self.assertEqual(result["recall_at_5"], 1)
        self.assertEqual(result["recall_at_10"], 1)
        self.assertEqual(result["reciprocal_rank"], 0.5)
        self.assertEqual(result["first_relevant_rank"], 2)

    def test_cutoff_misses_and_multiple_gold_denominator(self) -> None:
        result = score_ranked_pages(["wiki/A.md"], ["wiki/A.md", "wiki/B.md"])
        self.assertEqual(result["recall_at_1"], 0.5)
        self.assertEqual(result["recall_at_10"], 0.5)
        self.assertEqual(result["reciprocal_rank"], 1)
        self.assertEqual(score_ranked_pages(["wiki/X.md", "wiki/A.md"], ["wiki/A.md"], mrr_depth=1)["reciprocal_rank"], 0)

    def test_empty_gold_is_separate_from_recall(self) -> None:
        for ranked, correct in (([], True), (["wiki/X.md"], False)):
            result = score_ranked_pages(ranked, [])
            self.assertIsNone(result["recall_at_10"])
            self.assertIsNone(result["reciprocal_rank"])
            self.assertEqual(result["unanswerable_correct"], correct)

    def test_process_arguments_are_offline_and_do_not_build(self) -> None:
        output = subprocess.CompletedProcess([], 0, json.dumps({"strategy": "bm25-only", "candidates": []}), "")
        with mock.patch.object(evaluation.subprocess, "run", return_value=output) as call:
            evaluation._execute_query(ROOT, "-literal-query", ROOT, 20)
        command = call.call_args.args[0]
        self.assertIn("--no-rerank", command)
        self.assertIn("--explain", command)
        self.assertNotIn("--allow-egress", command)
        self.assertNotIn("build", command)
        self.assertEqual(command[-2:], ["--", "-literal-query"])
        self.assertEqual(call.call_args.kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")


class LabelSafetyTests(unittest.TestCase):
    def test_invalid_labels_are_refused(self) -> None:
        base = {"id": "one", "query": "research", "expected_pages": ["wiki/A.md"]}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary).resolve() / "queries.json"
            for updates in (
                {"id": "invalid id"}, {"query": ""}, {"query": "x" * 8001},
                {"expected_pages": None}, {"expected_pages": ["../A.md"]},
                {"expected_pages": ["/wiki/A.md"]}, {"expected_pages": ["wiki/../A.md"]},
                {"expected_pages": ["wiki/A.md", "wiki/A.md"]},
                {"expected_pages": [{"path": "wiki/A.md"}]}, {"skip_reason": ""},
                {"query": "invalid\ud800"}, {"expected_pages": ["wiki/invalid\ud800.md"]},
            ):
                labels(path, [{**base, **updates}])
                with self.subTest(updates=updates), self.assertRaises(EvaluationError):
                    load_queries(path)
            labels(path, [base, copy.deepcopy(base)])
            with self.assertRaises(EvaluationError):
                load_queries(path)
            path.write_text('{"schema":"' + QUERY_SCHEMA + '","queries":[],"queries":[]}', encoding="utf-8")
            with self.assertRaises(EvaluationError):
                load_queries(path)

    def test_labels_are_bounded_and_never_follow_links(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = labels(root / "queries.json", [])
            alias = root / "linked.json"
            alias.symlink_to(path)
            with self.assertRaises(EvaluationError):
                load_queries(alias)
            directory_alias = root / "linked-directory"
            directory_alias.symlink_to(root, target_is_directory=True)
            # A system link such as /home on Fedora Atomic is the usual cause,
            # so the refusal names the link and the path to pass instead.
            with self.assertRaisesRegex(EvaluationError, "pass the resolved path instead"):
                load_queries(directory_alias / "queries.json")
            path.write_bytes(b" " * (evaluation.MAX_QUERY_FILE_BYTES + 1))
            with self.assertRaisesRegex(EvaluationError, "limit"):
                load_queries(path)
            if hasattr(os, "mkfifo"):
                fifo = root / "queries.fifo"
                os.mkfifo(fifo)
                # An empty FIFO also fails JSON parsing, so require the
                # regular-file refusal itself rather than any EvaluationError.
                with self.assertRaisesRegex(EvaluationError, "expected a regular file"):
                    load_queries(fifo)

    def test_missing_index_has_exit_10(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            query_file = labels(root / "queries.json", [])
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/evaluate-retrieval.py"), "--vault", str(root), "--queries", str(query_file)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 10, result.stderr)
            self.assertIn("RETRIEVAL_INDEX_UNAVAILABLE", result.stderr)
            self.assertFalse(result.stdout)


@unittest.skipUnless(
    supports_confined_dirfd(),
    "vault writes require directory-descriptor confinement",
)
class FixtureAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory(prefix="quality-test-")
        cls.root = Path(cls.temporary.name).resolve()
        cls.vault = cls.root / "fixture-vault"
        cls.query_file = provision_fixture(cls.vault, ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def test_original_fixture_reports_each_miss_and_preserves_all_bytes(self) -> None:
        before = snapshot(self.vault)
        labels_before = self.query_file.read_bytes()
        report = run_quality(self.vault, self.query_file, ROOT)
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.query_file.read_bytes(), labels_before)
        self.assertEqual(report["query_count"], 14)
        self.assertEqual(report["scored_answerable_query_count"], 11)
        self.assertEqual(report["scored_unanswerable_query_count"], 3)
        self.assertEqual(report["skipped_query_count"], 0)
        self.assertEqual(report["metrics"]["recall_at_10"]["n"], 11)
        self.assertAlmostEqual(report["metrics"]["recall_at_1"]["value"], 9.5 / 11)
        self.assertAlmostEqual(report["metrics"]["recall_at_10"]["value"], 10 / 11)
        rows = {row["id"]: row for row in report["per_query"]}
        self.assertEqual(rows["semantic-synonym"]["missing_expected_pages"], ["wiki/concepts/Wellbeing.md"])
        self.assertEqual(rows["stale-historical"]["ranked_pages"], [])
        self.assertGreater(rows["stale-historical"]["explain"]["stale_candidates_skipped"], 0)
        self.assertEqual(report["metrics"]["unanswerable_no_result_accuracy"]["value"], 1)
        self.assertEqual(report["index_snapshot_sha256"], hashlib.sha256((self.vault / evaluation.INDEX_PATH).read_bytes()).hexdigest())
        self.assertGreater(report["latency_ms"]["p50"], 0)
        for chunk in (self.vault / ".vault-meta/chunks").rglob("chunk-*.json"):
            self.assertEqual(json.loads(chunk.read_text())["prefix_source"], "synthetic")

    def test_empty_query_set_and_missing_gold_report_no_data(self) -> None:
        path = labels(self.root / "empty.json", [])
        with mock.patch.object(evaluation, "_execute_query", side_effect=AssertionError("empty sets do not run retrieval")):
            report = run_quality(self.vault, path, ROOT)
        self.assertEqual(report["query_count"], 0)
        self.assertEqual(report["metrics"]["mrr"], {"value": None, "n": 0, "status": "no data", "cutoff": 10})
        labels(path, [{"id": "missing", "query": "absent", "expected_pages": ["wiki/Missing.md"]},
                      {"id": "skip", "query": "later", "expected_pages": [], "skip_reason": "explicit fixture exclusion"}])
        report = run_quality(self.vault, path, ROOT)
        self.assertEqual(report["missing_gold_page_count"], 1)
        self.assertEqual(report["missing_gold_query_count"], 1)
        self.assertEqual(report["skipped_query_count"], 2)
        self.assertEqual(report["metrics"]["recall_at_10"]["status"], "no data")

    def test_gold_symlinks_are_refused(self) -> None:
        alias = self.vault / "wiki/Alias.md"
        alias.symlink_to(self.vault / "wiki/concepts/Vault backup.md")
        try:
            path = labels(self.root / "symlink-gold.json", [{"id": "alias", "query": "backup", "expected_pages": ["wiki/Alias.md"]}])
            with self.assertRaises(EvaluationError):
                run_quality(self.vault, path, ROOT)
        finally:
            alias.unlink()

    def test_index_changes_and_corruption_are_refused(self) -> None:
        copy_vault = self.root / "copy-vault"
        shutil.copytree(self.vault, copy_vault)
        path = labels(self.root / "one.json", [{"id": "one", "query": "unrelated", "expected_pages": []}])
        index = copy_vault / evaluation.INDEX_PATH
        original = index.read_bytes()

        def mutate(*args, **kwargs):
            index.write_bytes(original + b"\n")
            return {"strategy": "bm25-only", "candidates": [], "explain": {}}, 1.0

        with mock.patch.object(evaluation, "_execute_query", side_effect=mutate):
            with self.assertRaisesRegex(EvaluationError, "changed during evaluation"):
                run_quality(copy_vault, path, ROOT)
        index.write_text('{"docs":{}}', encoding="utf-8")
        with self.assertRaises(evaluation.IndexNotReadyError):
            run_quality(copy_vault, path, ROOT)

    def test_query_label_mutation_is_refused(self) -> None:
        path = labels(self.root / "changing.json", [{"id": "one", "query": "unrelated", "expected_pages": []}])

        def mutate(*args, **kwargs):
            path.write_bytes(path.read_bytes() + b"\n")
            return {"strategy": "bm25-only", "candidates": [], "explain": {}}, 1.0

        with mock.patch.object(evaluation, "_execute_query", side_effect=mutate):
            with self.assertRaisesRegex(EvaluationError, "query labels changed"):
                run_quality(self.vault, path, ROOT)

    def test_existing_fixture_destination_is_never_overwritten(self) -> None:
        before = snapshot(self.vault)
        with self.assertRaisesRegex(EvaluationError, "existing vault is never overwritten"):
            provision_fixture(self.vault, ROOT)
        self.assertEqual(snapshot(self.vault), before)


FAKE_MODEL = "m1:latest"


def _cosine_result(pages: list[str], model: str = FAKE_MODEL, sources: list[str] | None = None) -> dict:
    sources = sources or [f"cosine:{model}"] * len(pages)
    return {"strategy": f"bm25+rerank:cosine:{model}", "explain": {},
            "candidates": [{"page_path": page, "rerank_source": source} for page, source in zip(pages, sources)]}


class StageSelectionTests(unittest.TestCase):
    def test_default_stage_command_is_unchanged(self) -> None:
        output = subprocess.CompletedProcess([], 0, json.dumps({"strategy": "bm25-only", "candidates": []}), "")
        with mock.patch.object(evaluation.subprocess, "run", return_value=output) as call:
            evaluation._execute_query(ROOT, "query", ROOT, 20)
        self.assertEqual(call.call_args.args[0], [
            sys.executable, str(ROOT / "scripts/retrieve.py"), "--vault", str(ROOT),
            "--top", "20", "--bm25-top", "20", "--no-rerank", "--explain", "--", "query"])

    def test_rerank_stage_command_forwards_only_explicit_knobs(self) -> None:
        output = subprocess.CompletedProcess([], 0, json.dumps(_cosine_result([])), "")
        for stage, expected, absent in (
            (evaluation.retrieval_stage("rerank"), ["--no-cache-write"], ["--model", "--allow-remote-ollama"]),
            (evaluation.retrieval_stage("rerank", FAKE_MODEL), ["--no-cache-write", "--model=m1:latest"], ["--allow-remote-ollama"]),
            (evaluation.retrieval_stage("rerank", FAKE_MODEL, True), ["--no-cache-write", "--model=m1:latest", "--allow-remote-ollama"], []),
        ):
            with self.subTest(stage=stage), mock.patch.object(evaluation.subprocess, "run", return_value=output) as call:
                evaluation._execute_query(ROOT, "query", ROOT, 20, stage)
            command = call.call_args.args[0]
            self.assertEqual(command[command.index("20", command.index("--bm25-top")) + 1:command.index("--explain")], expected)
            self.assertNotIn("--no-rerank", command)
            for flag in absent:
                self.assertFalse(any(part.startswith(flag) for part in command), flag)

    def test_invalid_stage_selection_is_refused(self) -> None:
        for arguments in ({"stage": "dense"}, {"stage": "bm25", "model": FAKE_MODEL},
                          {"stage": "bm25", "allow_remote_ollama": True}, {"stage": "rerank", "model": ""},
                          {"stage": "rerank", "model": "--flag"}, {"stage": "rerank", "allow_remote_ollama": "yes"}):
            with self.subTest(arguments=arguments), self.assertRaises(EvaluationError):
                evaluation.retrieval_stage(**arguments)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            query_file = labels(root / "queries.json", [])
            with self.assertRaisesRegex(EvaluationError, "stage must be one of"):
                run_quality(root, query_file, ROOT, stage="dense")
            for command in (
                ["evaluate-retrieval.py", "--stage", "dense"],
                ["evaluate-retrieval.py", "--model", FAKE_MODEL],
                ["evaluate-retrieval.py", "--allow-remote-ollama"],
                ["claude-obsidian.py", "bench", "--stage", "dense"],
                ["claude-obsidian.py", "bench", "--model", FAKE_MODEL],
            ):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / command[0]), *command[1:],
                         "--vault", str(root), "--queries", str(query_file)],
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertFalse(result.stdout)

    def test_error_messages_name_the_stage_and_keep_the_bm25_wording(self) -> None:
        for stage, label in ((evaluation.BM25_STAGE, "offline retrieval"),
                             (evaluation.retrieval_stage("rerank"), "rerank retrieval")):
            for output, message in (
                (subprocess.CompletedProcess([], 1, "", "boom"), f"{label} exited 1: boom"),
                (subprocess.CompletedProcess([], 0, "{", ""), f"{label} returned malformed JSON"),
            ):
                with self.subTest(stage=stage.name, message=message), \
                        mock.patch.object(evaluation.subprocess, "run", return_value=output), \
                        self.assertRaises(EvaluationError) as raised:
                    evaluation._execute_query(ROOT, "query", ROOT, 20, stage)
                self.assertEqual(str(raised.exception), message)
            with self.subTest(stage=stage.name, failure="timeout"), \
                    mock.patch.object(evaluation.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 30)), \
                    self.assertRaisesRegex(EvaluationError, f"^{label} could not finish"):
                evaluation._execute_query(ROOT, "query", ROOT, 20, stage)

    def test_noop_or_mixed_rerank_results_are_refused(self) -> None:
        page = "wiki/A.md"
        self.assertEqual(evaluation._rerank_model(_cosine_result([page]), "q"), FAKE_MODEL)
        self.assertIsNone(evaluation._rerank_model(
            {"strategy": "bm25+noop-rerank:no-current-candidates", "candidates": []}, "q"))
        for result in (
            {"strategy": "bm25+rerank:noop-no-ollama", "candidates": [{"page_path": page, "rerank_source": "noop-no-ollama"}]},
            {"strategy": "bm25+rerank:noop-no-model", "candidates": [{"page_path": page, "rerank_source": "noop-no-model"}]},
            {"strategy": "bm25-only", "candidates": [{"page_path": page, "rerank_source": "skipped"}]},
            {"strategy": "bm25+noop-rerank:no-current-candidates", "candidates": [{"page_path": page}]},
            _cosine_result([page, page], sources=[f"cosine:{FAKE_MODEL}", "noop-embed-error"]),
            _cosine_result([]),
        ):
            with self.subTest(strategy=result["strategy"]), self.assertRaises(evaluation.RerankFallbackError):
                evaluation._rerank_model(result, "q")


@unittest.skipUnless(
    supports_confined_dirfd(),
    "vault writes require directory-descriptor confinement",
)
class RerankStageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sys.path.insert(0, str(ROOT / "tests"))
        from test_ollama import FakeOllamaServer
        cls.fake_server = FakeOllamaServer
        cls.temporary = tempfile.TemporaryDirectory(prefix="quality-rerank-test-")
        cls.root = Path(cls.temporary.name).resolve()
        cls.vault = cls.root / "fixture-vault"
        cls.query_file = provision_fixture(cls.vault, ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def test_default_stage_makes_no_model_calls_and_keeps_its_report_shape(self) -> None:
        with self.fake_server("good", FAKE_MODEL) as server, mock.patch.dict(os.environ, {"OLLAMA_URL": server.url}):
            report = run_quality(self.vault, self.query_file, ROOT)
            self.assertEqual(server.requests, [])
        self.assertEqual(report["strategy"], "bm25-only")
        self.assertEqual(report["evidence_class"], "offline-local-prebuilt-index")
        self.assertNotIn("stage", report)
        self.assertNotIn("rerank", report)
        self.assertFalse(any("strategy" in row for row in report["per_query"]))

    def test_rerank_stage_reranks_without_writing_the_vault(self) -> None:
        before = snapshot(self.vault)
        with self.fake_server("good", FAKE_MODEL) as server, mock.patch.dict(os.environ, {"OLLAMA_URL": server.url}):
            report = run_quality(self.vault, self.query_file, ROOT, stage="rerank", model=FAKE_MODEL)
            embeds = server.count("POST", "/api/embed")
        self.assertEqual(snapshot(self.vault), before)
        self.assertGreater(embeds, 0)
        self.assertEqual(report["stage"], "rerank")
        self.assertEqual(report["strategy"], f"bm25+rerank:cosine:{FAKE_MODEL}")
        self.assertEqual(report["evidence_class"], "local-prebuilt-index-ollama-rerank")
        self.assertEqual(report["rerank"]["requested_model"], FAKE_MODEL)
        self.assertEqual(report["rerank"]["model"], FAKE_MODEL)
        self.assertFalse(report["rerank"]["remote_ollama_allowed"])
        self.assertEqual(report["rerank"]["reranked_query_count"] + report["rerank"]["no_candidate_query_count"],
                         report["scored_query_count"])
        self.assertGreater(report["rerank"]["reranked_query_count"], 0)
        rows = {row["id"]: row for row in report["per_query"]}
        self.assertEqual(rows["backup-phrase"]["strategy"], f"bm25+rerank:cosine:{FAKE_MODEL}")
        self.assertEqual(rows["stale-historical"]["strategy"], "bm25+noop-rerank:no-current-candidates")

    def test_rerank_metrics_follow_the_reranked_order(self) -> None:
        path = labels(self.root / "order.json", [
            {"id": "order", "query": "vault backup", "expected_pages": ["wiki/concepts/Vault backup.md"]}])
        reranked = _cosine_result(["wiki/concepts/Recovery journal.md", "wiki/concepts/Vault backup.md"])
        with mock.patch.object(evaluation, "_execute_query", return_value=(reranked, 1.0)) as call:
            report = run_quality(self.vault, path, ROOT, stage="rerank")
        self.assertEqual(call.call_args.args[4], evaluation.retrieval_stage("rerank"))
        self.assertEqual(report["metrics"]["recall_at_1"]["value"], 0)
        self.assertEqual(report["metrics"]["mrr"]["value"], 0.5)
        self.assertIsNone(report["rerank"]["requested_model"])

    def test_silent_noop_fallback_is_refused(self) -> None:
        for mode, model in (("badstatus", FAKE_MODEL), ("good", "other:latest")):
            with self.subTest(mode=mode, model=model), self.fake_server(mode, model) as server, \
                    mock.patch.dict(os.environ, {"OLLAMA_URL": server.url}):
                with self.assertRaisesRegex(evaluation.RerankFallbackError, "noop-no-(ollama|model)"):
                    run_quality(self.vault, self.query_file, ROOT, stage="rerank", model=FAKE_MODEL)
                self.assertEqual(server.count("POST", "/api/embed"), 0)
        with self.fake_server("badstatus", FAKE_MODEL) as server:
            for command in (["evaluate-retrieval.py"], ["claude-obsidian.py", "bench"]):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / command[0]), *command[1:], "--vault", str(self.vault),
                         "--queries", str(self.query_file), "--stage", "rerank", "--model", FAKE_MODEL],
                        env={**os.environ, "OLLAMA_URL": server.url}, capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("rerank stage did not rerank", result.stderr)
                    self.assertFalse(result.stdout)

    def test_remote_ollama_url_is_refused_before_any_connection(self) -> None:
        # The child gets a sitecustomize that fails every non-loopback connect
        # and records the attempt, so a regression cannot reach the network or
        # hang on the TEST-NET-1 address.
        guard = self.root / "network-guard"
        guard.mkdir(exist_ok=True)
        attempts = guard / "attempts.log"
        (guard / "sitecustomize.py").write_text(
            "import socket\n"
            "_connect = socket.socket.connect\n"
            "def _guarded(self, address):\n"
            "    if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):\n"
            f"        with open({str(attempts)!r}, 'a', encoding='utf-8') as log:\n"
            "            log.write(repr(address) + '\\n')\n"
            "        raise OSError('test network guard: non-loopback connect refused')\n"
            "    return _connect(self, address)\n"
            "socket.socket.connect = _guarded\n",
            encoding="utf-8",
        )
        real_run = subprocess.run

        def guarded_run(command, **kwargs):
            env = dict(kwargs["env"])
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(guard), env.get("PYTHONPATH"))))
            return real_run(command, **{**kwargs, "env": env, "timeout": min(kwargs.get("timeout", 30), 20)})

        before = snapshot(self.vault)
        environment = {key: value for key, value in os.environ.items() if key != "OLLAMA_URL"}
        environment["OLLAMA_URL"] = "http://192.0.2.1:11434"
        with mock.patch.dict(os.environ, environment, clear=True), \
                mock.patch.object(evaluation.subprocess, "run", side_effect=guarded_run):
            with self.assertRaisesRegex(EvaluationError, r"(?s)^rerank retrieval exited 2: .*off-localhost") as raised:
                run_quality(self.vault, self.query_file, ROOT, stage="rerank", model=FAKE_MODEL)
        self.assertNotIsInstance(raised.exception, evaluation.RerankFallbackError)
        self.assertFalse(attempts.exists(), "rerank tried a non-loopback connection")
        self.assertEqual(snapshot(self.vault), before)

    def test_read_only_rerank_still_reads_the_embed_cache(self) -> None:
        import importlib.util
        from claude_obsidian.ollama import normalize_model_digest
        from test_ollama import FAKE_DIGEST

        spec = importlib.util.spec_from_file_location("rerank_for_eval_cache_test", ROOT / "scripts/rerank.py")
        reranker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reranker)
        vault = self.root / "cached-vault"
        query_file = provision_fixture(vault, ROOT)
        digest = normalize_model_digest(FAKE_DIGEST)
        chunk_texts = set()
        cache = {}
        for chunk_file in sorted((vault / ".vault-meta/chunks").rglob("*.json")):
            chunk = json.loads(chunk_file.read_text(encoding="utf-8"))
            text = chunk.get("contextualized_text") or chunk.get("raw_text", "")
            document_input = reranker.with_task_prefix(text, "document", model=FAKE_MODEL)
            chunk_texts.add(document_input)
            cache[reranker.embedding_cache_key(
                FAKE_MODEL, reranker.embedding_input_hash(document_input), digest=digest)] = [0.1, 0.2, 0.3]
        self.assertTrue(cache)
        cache_file = vault / ".vault-meta/embed-cache.json"
        cache_file.write_text(json.dumps(cache), encoding="utf-8")
        before = snapshot(vault)
        with self.fake_server("good", FAKE_MODEL) as server, mock.patch.dict(os.environ, {"OLLAMA_URL": server.url}):
            report = run_quality(vault, query_file, ROOT, stage="rerank", model=FAKE_MODEL)
            embedded = [json.loads(body)["input"] for method, path, body in server.requests
                        if (method, path) == ("POST", "/api/embed")]
        self.assertGreater(report["rerank"]["reranked_query_count"], 0)
        self.assertEqual(len(embedded), report["rerank"]["reranked_query_count"])
        self.assertFalse(chunk_texts & set(embedded), "a seeded chunk was embedded again")
        self.assertEqual(snapshot(vault), before)

    def test_bench_rerank_stage_reports_strategy_and_model(self) -> None:
        with self.fake_server("good", FAKE_MODEL) as server:
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/claude-obsidian.py"), "bench", "--vault", str(self.vault),
                 "--queries", str(self.query_file), "--stage", "rerank", "--model", FAKE_MODEL],
                env={**os.environ, "OLLAMA_URL": server.url}, capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["strategy"], f"bm25+rerank:cosine:{FAKE_MODEL}")
        self.assertEqual(report["rerank"]["model"], FAKE_MODEL)


if __name__ == "__main__":
    unittest.main()
