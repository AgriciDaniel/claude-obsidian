# claude-obsidian deterministic developer entry points.

PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: help test test-python test-python-serial test-shell test-contracts test-package validate \
	release-build setup-dragonscale setup-retrieve setup-mode

help:
	@echo "claude-obsidian developer targets:"
	@echo "  make test               Run every hermetic Python and shell test, then contracts"
	@echo "  make test-python        Run each tests/test_*.py file in parallel isolated processes"
	@echo "  make test-python-serial Run each tests/test_*.py file sequentially for debugging"
	@echo "  make test-shell         Run each tests/test_*.sh file in isolation"
	@echo "  make test-contracts     Execute canonical product/capability verification"
	@echo "  make test-package       Validate portable skill, hook, and manifest metadata"
	@echo "  make validate           Run package and contract validators without the test suite"
	@echo "  make release-build      Build and audit a reproducible release ZIP with manifests"
	@echo "  make setup-*            Run an opt-in legacy extension setup helper"

test: test-python test-shell test-contracts test-package
	@echo "All hermetic tests and executable contracts passed."

test-python:
	@$(PYTHON) -c 'import concurrent.futures as cf, glob, os, subprocess, sys, time; \
	files = sorted(glob.glob("tests/test_*.py")); \
	t0 = time.monotonic(); \
	workers = min(len(files) or 1, max(1, os.cpu_count() or 4)); \
	run = lambda p: (lambda s: (p, s, subprocess.run([sys.executable, p], capture_output=True, text=True), time.monotonic()))(time.monotonic()); \
	pool = cf.ThreadPoolExecutor(max_workers=workers); \
	results = [(p, proc.returncode, e - s, proc.stdout, proc.stderr) for p, s, proc, e in pool.map(run, files)]; \
	pool.shutdown(wait=True); \
	[print("[PASS]" if rc == 0 else f"[FAIL(rc={rc})]", p, f"({dt:.2f}s)") for p, rc, dt, _, _ in results]; \
	failed = [(p, rc, out, err) for p, rc, _, out, err in results if rc != 0]; \
	[print(f"\n=== FAILURE: {p} (exit {rc}) ===\n{out}{err}", file=sys.stderr) for p, rc, out, err in failed]; \
	print(f"Python tests: {len(files) - len(failed)}/{len(files)} passed in {time.monotonic() - t0:.2f}s (workers={workers})."); \
	sys.exit(1 if (failed or not files) else 0)'

test-python-serial:
	@set -eu; for test_file in tests/test_*.py; do \
		echo "=== $$test_file ==="; \
		$(PYTHON) "$$test_file"; \
	done

test-shell:
	@set -eu; for test_file in tests/test_*.sh; do \
		echo "=== $$test_file ==="; \
		bash "$$test_file"; \
	done

test-contracts:
	@$(PYTHON) scripts/claude-obsidian.py contracts --check-only
	@$(PYTHON) scripts/claude-obsidian.py contracts --verify

test-package:
	@$(PYTHON) scripts/claude-obsidian.py package validate

validate: test-contracts test-package

RELEASE_OUTPUT ?= dist/claude-obsidian-release.zip

release-build:
	@mkdir -p "$(dir $(RELEASE_OUTPUT))"
	@$(PYTHON) scripts/claude-obsidian.py release build --output "$(RELEASE_OUTPUT)"
	@$(PYTHON) scripts/claude-obsidian.py release audit "$(RELEASE_OUTPUT)"

setup-dragonscale:
	@bash scripts/setup-dragonscale.sh

setup-retrieve:
	@bash scripts/setup-retrieve.sh

setup-mode:
	@bash scripts/setup-mode.sh
