# One entry point for what CI runs. The workflows call these targets, so the
# local and CI check lists can't drift. See CONTRIBUTING.md.

PYTHON ?= python3
RUFF ?= ruff
CLAUDE_CODE ?= @anthropic-ai/claude-code@2.1.233
# Sample harnesses to check; pass a subset, e.g. `make samples HARNESS="go rust"`.
HARNESS ?=
# Extra arguments for the freshness audit, e.g. FRESHNESS_ARGS="--output report.json".
FRESHNESS_ARGS ?=

SHELL_SCRIPTS := scripts/package-skill.sh scripts/validate-release.sh scripts/validate-evidence.sh scripts/check-samples.sh

.PHONY: help check lint plugin release evidence test samples freshness package

help:
	@echo "make check      lint, plugin metadata, release validation, evidence (what the validate workflow runs)"
	@echo "make lint       shellcheck the release scripts and ruff the Python"
	@echo "make plugin     validate the Claude plugin metadata (needs Node 22.20+)"
	@echo "make release    scripts/validate-release.sh: manifests, content checks, unit tests, package"
	@echo "make evidence   revalidate every committed eval bundle (needs full git history)"
	@echo "make test       run only the unit tests"
	@echo "make samples    build and test the reference code samples (HARNESS=go|rust|python|typescript)"
	@echo "make freshness  audit pinned versions and links against upstream (network)"
	@echo "make package    build dist/tui-design.skill"

check: lint plugin release evidence

lint:
	shellcheck $(SHELL_SCRIPTS)
	$(RUFF) check scripts tests

plugin:
	npx --yes $(CLAUDE_CODE) plugin validate --strict .

release:
	./scripts/validate-release.sh

evidence:
	./scripts/validate-evidence.sh

test:
	$(PYTHON) -m unittest discover -s tests

samples:
	./scripts/check-samples.sh $(HARNESS)

freshness:
	$(PYTHON) scripts/check-reference-freshness.py --all-links $(FRESHNESS_ARGS)

package:
	./scripts/package-skill.sh
