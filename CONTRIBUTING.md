# Contributing

Issues and pull requests are welcome. Particularly useful:

- **Fixes to ecosystem references** when libraries change (a new Bubble Tea or Lip Gloss major, new Ratatui widgets, new Textual APIs)
- **New exemplar apps** worth studying, with concrete lessons
- **Clarifications** where the skill's advice produced unexpected results in real use
- **Translations** of the skill into other languages

When a PR changes skill behavior, follow the [`evals/README.md`](evals/README.md) evidence contract and include the eval set, exact provider, model, and runner metadata, exposed generation settings, repetitions, grading provenance, and a validated summary. Don't claim an improvement from prompts and assertions alone. Content rules for editing the skill, for people and agents alike, are in [`AGENTS.md`](AGENTS.md).

## Checks

The Makefile runs what CI runs; the workflows call the same targets.

```bash
make check       # lint, plugin metadata, release validation, evidence (the validate workflow)
make test        # only the unit tests
make samples     # build and test the reference code samples; HARNESS="go rust" for a subset
make freshness   # audit pinned versions and links against upstream (network)
make package     # build dist/tui-design.skill
```

`make check` needs `shellcheck`, ruff 0.17.6 (`pip install ruff==0.17.6`, or `make lint RUFF="uvx ruff@0.17.6"`), Node 22.20+ for the plugin validator, Python 3.9+, and the full git history for `make evidence`. Run it before pushing.

## Build

Every published release automatically gets a `tui-design.skill` asset attached by CI (see `.github/workflows/release.yml`), so the [latest release](https://github.com/gfargo/tui-design-skill/releases/latest) is the easiest source.

To build it yourself instead:

```bash
git clone https://github.com/gfargo/tui-design-skill.git
cd tui-design-skill
./scripts/package-skill.sh        # writes dist/tui-design.skill
```

The output is `dist/tui-design.skill`—a deterministic zip containing the exact `tui-design/` allowlist in `scripts/skill-files.txt` (`SKILL.md`, `agents/openai.yaml`, and nine references), which the packager, the validator, and the packaging tests all read, ready to install in a compatible agent. Packaging rejects symlinks, generated files, caches, and undeclared resources. It requires Bash, `zip`, `unzip`, and the common GNU/BSD forms of `find`, `cp`, `chmod`, `touch`, and `mktemp`. Run `./scripts/validate-release.sh` to validate manifests, Codex metadata, the core-size and duplication budgets, Markdown structure, sample markers, eval JSON and harness tests, archive integrity, and repeatable output. It also runs `scripts/check_content.py`, which checks that every `#anchor` link resolves and every `##` heading is in its file's Contents block, that each packaged file stays within its byte budget in `scripts/content-budgets.json`, that the reference inventory matches the text it describes, that the sample harness pins agree with the inventory, and that the changelog links and README carry no stale literals; that validator also requires Python 3.9 or newer, and CI runs it on Python 3.9 and 3.14.

### Code-sample checks

CI compiles and tests the pasteable samples in the references against pinned framework versions (`.github/workflows/samples.yml`), so they cannot drift from real APIs. A fence opts in with a `check=<harness>/<name>` word after its language, such as ```` ```go check=go/counter ````; short illustrative fragments stay unmarked.

Each harness in `tests/samples/` (`go`, `rust`, `python`, `typescript`) is a small project pinned by its lockfile. Its `*.tmpl` files hold the wrapper code a sample needs (imports, `main`, stub types, tests) and a placeholder line such as `<<sample go/counter>>` where the sample goes. A placeholder can take `from="…"`, `until="…"`, and `drop="…"` line prefixes to use part of a sample, for example to place a fence's declarations at package level and its trailing `case` fragment inside a wrapper `switch`. `./scripts/check-samples.py verify`, which `validate-release.sh` runs, fails when a marked sample has no template or a template names a missing sample.

To mark a sample, add `check=<harness>/<name>` to its fence, put `<<sample <harness>/<name>>>` in a `.tmpl` file of that harness with any wrapper it needs, and run the checks. Each harness needs its own toolchain: Go 1.26+, Cargo, Node 22+, and a Python with the harness requirements installed:

```bash
python3 -m venv tests/samples/.build/venv
tests/samples/.build/venv/bin/pip install -r tests/samples/python/requirements.txt
```

```bash
PYTHON=tests/samples/.build/venv/bin/python ./scripts/check-samples.sh
```

Pass harness names (`./scripts/check-samples.sh rust typescript`) to check a subset. Rendered projects land in the gitignored `tests/samples/.build/`; compile errors point at the rendered file, and the render step prints which reference line each sample came from. Keep the harness pins in step with `scripts/reference-inventory.json`.

## Reference freshness

The framework references (`plugins/tui-design/skills/tui-design/references/ecosystem-*.md`) carry version-sensitive guidance for Bubble Tea, Ratatui, Textual, and Ink — pinned "current version" claims and tag-pinned source-code citations that can age even though the surrounding design guidance stays correct. `scripts/reference-inventory.json` is the explicit, hand-maintained list of those claims and links; `scripts/check-reference-freshness.py` audits it:

```bash
python3 scripts/check-reference-freshness.py
```

For each `pinned_version` entry it compares the pinned version against that framework's primary package registry (Go module proxy, crates.io, PyPI, or npm) at the claim's stated precision (major/minor/patch). For each `engine_floor` entry it reads declared fields such as `engines.node` or `peerDependencies.react` from the package's latest npm manifest and flags any change, so a raised runtime floor shows up for review. For each `source_link` entry it checks that the citation still resolves, rewriting `github.com/.../blob/...` URLs to `raw.githubusercontent.com` first since GitHub's web frontend can 403 well-behaved automated requests regardless of whether the file exists. Network failures and ambiguous statuses (redirects that don't resolve, non-404/410 error codes) are reported as **unknown**, never as a hard failure — a transient outage or a scraper-hostile block is not evidence that a reference is actually stale or broken, and treating it as such would train reviewers to ignore the audit. Only **stale** (registry has moved past the pinned precision) or **broken** (a confirmed 404/410) findings fail the run.

With `--all-links`, which the weekly workflow passes, it also checks every other external link in the skill and lists the ones that don't resolve without failing on them.

Every `pinned_version` and `engine_floor` entry carries an `anchor`, the exact text it vouches for, and every `source_link` URL must appear in its file unless the entry says `"cited": false` (a source used to verify a claim but not linked from the text). `scripts/check_content.py` enforces both offline, so a reference edit that drops or rewords a tracked claim fails validation until the inventory is updated with it.

The audit never edits `reference-inventory.json` or any reference content — it only reports what a human should review. `.github/workflows/reference-freshness.yml` runs it weekly and on demand (`workflow_dispatch`), posting the full report to the job summary and failing the job when something needs review. Update `reference-inventory.json` by hand when a reference's pinned version, citation URL, or precision changes; add an entry when new version-sensitive guidance is introduced. An audit failure is a prompt to review the cited claim and update the prose if it's actually wrong — not an instruction to bump the pinned number without checking the framework's current behavior still matches what's written.

## Repository layout

```
tui-design-skill/
├── AGENTS.md                      # content rules, cross-references, and release-note conventions
├── CONTRIBUTING.md                # this file
├── Makefile                       # `make check`, `test`, `samples`, `freshness`, `package`
├── ruff.toml                      # Python lint rules (pyflakes plus errors, Python 3.9 floor)
├── .claude-plugin/
│   └── marketplace.json          # plugin marketplace catalog
├── .github/
│   └── workflows/
│       ├── release.yml               # validates + attaches the tagged .skill release asset
│       ├── validate.yml              # validates pull requests and main
│       ├── samples.yml               # builds and tests marked reference code samples
│       └── reference-freshness.yml   # weekly + on-demand framework-reference audit
├── scripts/
│   ├── eval_harness.py           # records, scores, and validates model eval runs
│   ├── runners/                  # isolated Claude Code and Codex runners, the blind grader, and the trigger probe
│   ├── check-reference-freshness.py # audits pinned framework versions and source links
│   ├── reference-inventory.json  # explicit list of version-sensitive references to audit
│   ├── check_content.py          # anchors, byte budgets, inventory vs content, sample pins, literals
│   ├── content-budgets.json      # per-file byte budgets for the packaged skill
│   ├── package-skill.sh          # deterministically builds dist/tui-design.skill
│   ├── skill-files.txt           # the packaged file allowlist (one source of truth)
│   ├── validate-release.sh       # checks metadata, content, eval JSON, and package output
│   ├── check-samples.py          # extracts marked code samples into their harnesses
│   ├── check-samples.sh          # builds and tests the rendered sample harnesses
│   └── validate-evidence.sh      # revalidates committed eval evidence from any checkout
├── tests/
│   ├── test_eval_harness.py      # runner/scoring/integrity integration tests
│   ├── test_reference_freshness.py # freshness-audit unit/CLI tests (offline fixture server)
│   ├── test_check_samples.py     # sample-extraction unit tests
│   ├── samples/                  # Go, Rust, Python, and TypeScript sample harnesses
│   ├── test_packaging.py         # exact package-contract regression tests
│   ├── test_validate_release.py  # release-validator negative tests
│   └── test_validate_evidence.py # evidence-revalidation fixture tests
├── plugins/
│   └── tui-design/
│       ├── .claude-plugin/
│       │   └── plugin.json       # plugin manifest
│       └── skills/
│           └── tui-design/
│               ├── SKILL.md      # workflow, routing table, and rules for every answer
│               ├── agents/
│               │   └── openai.yaml # Codex UI and invocation metadata
│               └── references/
│                   ├── ecosystem-go.md
│                   ├── ecosystem-rust.md
│                   ├── ecosystem-python.md
│                   ├── ecosystem-typescript.md
│                   ├── cli-basics.md
│                   ├── visual-patterns.md
│                   ├── interaction-patterns.md
│                   ├── terminal-protocols.md
│                   └── exemplar-apps.md
├── evals/                        # versioned prompt/assertion sets and curated results
│   ├── README.md                 # evidence, privacy, and schema contract
│   ├── schema/v3/ … schema/v6/   # versioned run, grade, and summary JSON Schemas
│   ├── grading/                  # versioned grading prompts for model graders
│   ├── evals.json
│   ├── build-evals.json
│   ├── build-checks-evals.json # build tasks graded by building and running them
│   ├── tier2-content-evals.json
│   ├── tier3-content-evals.json
│   ├── v151-correction-evals.json
│   ├── v160-structural-evals.json
│   ├── v161-correction-evals.json
│   ├── v170-lifecycle-evals.json
│   ├── v171-correction-evals.json
│   ├── v173-correction-evals.json
│   ├── v174-correction-evals.json
│   ├── v180-accessibility-evals.json
│   ├── v180-l10n-environments-evals.json
│   ├── v180-terminal-modes-evals.json
│   ├── v180-trigger-evals.json
│   ├── v182-correction-evals.json
│   ├── v190-content-evals.json
│   ├── v190-interaction-evals.json
│   ├── v190-cli-evals.json
│   ├── v190-ecosystem-evals.json
│   ├── v190-routing-evals.json
│   ├── design-outcomes-evals.json
│   ├── trigger-evals.json
│   ├── retired/                  # saturated cases kept as regression checks
│   └── results/                  # reviewed, committed run evidence
├── CHANGELOG.md
├── README.md
├── LICENSE
└── .gitignore
```

The nesting (`plugins/tui-design/skills/tui-design/`) is the Claude Code plugin format used by the marketplace. The optional `agents/openai.yaml` follows OpenAI's skill metadata format so Codex can present and invoke the same skill cleanly.
