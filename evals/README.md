# Evaluation evidence contract

`scripts/eval_harness.py` is the authoritative semantic validator for recorded runs. The JSON Schemas under `evals/schema/` are stable, machine-readable structural anchors for external tooling; once published, a schema version is immutable. A behavioral change that makes an existing valid artifact invalid requires a new version.

## Running the harness

The committed eval sets contain prompts and assertion rubrics. `scripts/eval_harness.py` turns them into auditable runs while staying provider-neutral: the runner command reads a prompt from stdin and writes one response to stdout, and it is invoked directly without a shell.

```bash
# Run the same set without skill injection.
python3 scripts/eval_harness.py run \
  --eval-set evals/v151-correction-evals.json \
  --condition baseline --provider "provider-name" --model "exact-model-id" \
  --runner-version "runner 1.2.3" --repeat 2 \
  -- path/to/model-runner --its-arguments

# Run it with a clean-context instruction pointing at this skill.
python3 scripts/eval_harness.py run \
  --eval-set evals/v151-correction-evals.json \
  --condition with-skill --provider "provider-name" --model "exact-model-id" \
  --runner-version "runner 1.2.3" --temperature 0 --repeat 2 \
  -- path/to/model-runner --its-arguments
```

Each schema-v3-or-later `run.json` declares a machine-readable schema URI and records the caller-supplied exact provider/model identifiers, runner version, exposed seed and temperature, system-prompt status or hash, repetitions, runner executable name and argv hash, git commit and dirty state, host metadata, eval-set and skill hashes, prompt and response hashes, timings, exit codes, and raw artifact paths. Use `--system-prompt-file` to record only a known prompt's SHA-256 and byte length, `--no-system-prompt` when there truly is none, or neither when the runner does not expose it. Exact runner arguments are private by default; add `--record-runner-argv` only when they contain no credentials or signed URLs and the evidence needs full command reproduction. Generated work stays under ignored `evals/runs/`; copy only reviewed evidence intended for the repository into `evals/results/`. Keep credentials in the runner's environment.

Grades are a separate schema-v3-or-later JSON artifact with a grader kind, name, prompt version and SHA-256, plus one ordered boolean result per rubric assertion and trial. Schema v4 also machine-links that digest to the grading-prompt file inside the evidence bundle. Model graders record provider, model, runner version, and generation metadata. The scoring command reconstructs the complete expected trial set from the eval source and rejects missing trials or assertions before calculating aggregate and per-case pass rates. Summary validation requires the grades and recomputes every aggregate rather than trusting recorded totals:

```bash
python3 scripts/eval_harness.py score \
  --run evals/runs/RUN_ID/run.json \
  --grades evals/runs/RUN_ID/grades.json

python3 scripts/eval_harness.py validate \
  --run evals/runs/RUN_ID/run.json \
  --grades evals/runs/RUN_ID/grades.json \
  --summary evals/runs/RUN_ID/summary.json \
  --require-completed
```

Use `--prepare-only` when the model interface cannot be called as a command; it still generates the exact baseline or with-skill prompts and records the intended provider and model. The validator continues to accept schema-v2 artifacts. Evidence is portable: schema-v5 runs record the absolute skill path their with-skill prompts embedded as `skill_invocation_path`, so any checkout can reconstruct and verify them, and older with-skill bundles take that path through `--recorded-skill-path`. When eval or skill inputs have changed since a run, point `--source-root` at a clean checkout of the commit recorded in its `run.json`; `./scripts/validate-evidence.sh` does that for every committed bundle and runs in CI. See `python3 scripts/eval_harness.py --help`, the rest of this file, and the integration tests for the complete artifact contract.

## Schema versions

- **v6** applies to grades only and is the current grades format: it adds the `automated` grader kind. Runs and summaries stay at **v5**, and v6 grades pair with v5 runs. Every artifact declares its canonical schema URI. New runs are always v5.
- **v4**, **v3**, and **v2** are accepted so historical evidence can still be validated from its recorded source snapshot.

Schema v3 adds caller-reported runner and generation provenance. Executed runs require an exact runner version. Seed and temperature are recorded when exposed. A system prompt is represented as one of `recorded`, `none`, or `unavailable`; `recorded` stores only the SHA-256 digest and byte length, never the prompt or its path.

Schema v4 adds `grading_prompt` to grades: a `{path, sha256}` object that machine-links `grader.prompt_sha256` to a grading-prompt file preserved inside the same evidence bundle. `path` is relative to the directory containing the grades document; the harness resolves it, rejects any path that is absolute or escapes that directory, and requires the file to exist with a SHA-256 that matches both `grading_prompt.sha256` and `grader.prompt_sha256`. Before schema v4, that relationship could only be checked by running `sha256sum` by hand. v2 and v3 grades never had this field and continue to validate under their original rules — `grading_prompt` is not retrofitted onto them.

Schema v5 adds `skill_invocation_path` to run manifests. A with-skill prompt reads `Use $tui-design at <absolute skill directory> to solve this request:`, and before v5 that absolute path lived only inside the prompt files, so the validator could reconstruct the prompts only from a checkout at the exact same location. v5 records the path verbatim (null for baseline runs, whose prompts embed no path), and the validator rebuilds the prompts from the recorded value instead of from its own location. The path string is checked, not trusted: it must be absolute, must end with the recorded `skill_dir`, and the reconstructed prompt must still match the preserved prompt file and its recorded SHA-256, while the skill's contents remain anchored by `skill_dir` and `skill_sha256`. v2–v4 manifests never had this field and are not retrofitted; see the portable revalidation recipe below.

Schema v6 changes grades only and adds the `automated` grader kind, for checks a program runs rather than a person or a model, such as compiling an answer and driving it in a pseudo-terminal. An automated grader records `grader.tools`, mapping each tool it ran (compiler, container image digest, runtime) to its exact version, and every assertion carries non-empty `notes` with the evidence for its result. Its program is preserved inside the bundle and hash-linked through `grading_prompt`, the same mechanism v4 added for grading prompts, so `grader.prompt_sha256` is the checker's digest. Runs and summaries are unchanged and stay at v5, so the harness accepts v6 grades beside a v5 run and nowhere else. The v6 grades schema takes its shared definitions from `evals/schema/defs.schema.json` instead of repeating them; v3 to v5 are untouched.

### Immutability policy

Once a schema version is published, its rules never change. A behavioral change that would make an existing valid artifact invalid — a newly required field, a stricter check, a renamed property — always ships as a new schema version (its own `evals/schema/vN/` directory and a bump to the harness's `SCHEMA_VERSION` and `SUPPORTED_SCHEMA_VERSIONS`), never as an edit to a published version's files or validation rules. Fixing a mistake in a past release does not mean rewriting or reinterpreting that release's committed evidence: historical run/grades/summary bundles keep the schema version, hashes, and meaning they were recorded with, validated only against their own recorded source snapshot (see the run checklist below), not against whatever the referenced skill or eval-set files contain today.

### When a new schema version is justified

Schema growth is frozen until new evidence needs it. A new version must add an evidence requirement that published versions cannot express: something a reviewer could not otherwise verify, such as v4's linked grading prompt or v5's recorded skill path. A refactor, a renamed field, or a convenience is not a reason for a new version.

- **Name the requirement.** `scripts/eval_harness.py` lists each version's requirements in `SCHEMA_REQUIREMENTS`, and validation code checks `requires(version, name)` rather than comparing version numbers. A new version is a new entry that keeps every earlier requirement and adds at least one. `tests/test_eval_harness.py` pins the published sets, so editing a published version fails the suite.
- **Version only what changed.** Bump only the artifact whose contract changes (run, grades, or summary) and relax the harness's same-version check at that point; don't copy unchanged schema files into a new directory.
- **Share definitions.** New schema files reference a shared definitions file with `$ref` instead of repeating `$defs`. Published `evals/schema/v3`–`v5` files stay byte-for-byte unchanged, because recorded bundles reference them by URI.

The harness cannot prove that an arbitrary runner honored caller-reported settings. Evidence reviewers should compare the run manifest with the runner command or provider record. Exact runner arguments remain private by default because they may contain credentials or signed URLs.

## Run checklist

1. Use an immutable eval-set commit and a clean skill tree.
2. Record the exact provider, model, and runner version.
3. Record exposed seed and temperature values. Use `--system-prompt-file` to hash a known prompt, `--no-system-prompt` only when there truly is none, or omit both when the provider does not expose it.
4. Keep credentials in the runner environment. Use `--record-runner-argv` only after checking every argument for secrets.
5. Preserve prompts, responses, stderr, `run.json`, `grades.json`, `summary.json`, and (schema v4+) the grading-prompt file named by `grading_prompt.path` together in the run directory.
6. Validate all three artifacts with `--require-completed` before committing evidence.
7. Confirm the evidence validates from somewhere other than the checkout that produced it, for example from a second clone or from CI, with `--source-root` pointing at a clean checkout of the recorded commit. Schema-v5 bundles need nothing else because `skill_invocation_path` is recorded; for a v2–v4 with-skill bundle, note the absolute path from any prompt file's first line so reviewers can pass it as `--recorded-skill-path`.

### Revalidating evidence from another checkout

The validator compares eval-set and skill hashes with the files under `--source-root`, which defaults to the harness's own checkout. To revalidate historical evidence after those inputs have changed, point `--source-root` at a clean checkout of the commit recorded in `run.json` (a `git worktree` is enough); accepting an older schema does not substitute newer files for the original inputs. Every with-skill bundle committed before schema v5 was recorded at `/Users/gfargo/dev/gfargo/tui-design-skill/plugins/tui-design/skills/tui-design`, which is the value to pass as `--recorded-skill-path`; it is not needed for baseline bundles or for v5 bundles.

```bash
git worktree add /tmp/tui-design-63ac69f 63ac69f04c40ebd60308ca23d952106fd5d63677
bundle=evals/results/v1.7.0-lifecycle-comparison/v170-lifecycle-with-skill-r3
python3 scripts/eval_harness.py validate \
  --run "$bundle/run.json" \
  --grades "$bundle/grades.json" \
  --summary "$bundle/summary.json" \
  --require-completed \
  --source-root /tmp/tui-design-63ac69f \
  --recorded-skill-path /Users/gfargo/dev/gfargo/tui-design-skill/plugins/tui-design/skills/tui-design
```

The hashes recorded in the bundle are verified exactly as written; `--recorded-skill-path` only tells the validator which path the run's prompts embedded, and a wrong value fails with a prompt content mismatch.

`./scripts/validate-evidence.sh` does this for every bundle under `evals/results/`: it snapshots each recorded commit with `git archive`, passes the legacy path to pre-v5 with-skill bundles, and runs the full three-artifact validation. CI runs it on every push and pull request; it needs the complete git history, so run `git fetch --unshallow` first on a shallow clone.

Example:

```bash
python3 scripts/eval_harness.py run \
  --eval-set evals/v161-correction-evals.json \
  --condition with-skill \
  --provider openai \
  --model exact-model-id \
  --runner-version "runner 1.2.3" \
  --temperature 0 \
  --system-prompt-file /path/to/system-prompt.txt \
  --repeat 2 \
  -- path/to/model-runner --its-arguments
```

For schema-v3+ grades, `grader.prompt_version` names the grading protocol and `grader.prompt_sha256` anchors its exact instructions. A model grader also records its provider, model, runner version, and generation metadata. Human grading uses `kind: "human"` and does not invent model fields. Schema-v4+ grades additionally require `grading_prompt: {"path": "grading-prompt.md", "sha256": "<same digest as grader.prompt_sha256>"}`, naming the committed file that carries those exact instructions. Grades and summaries carry the same schema version as their run manifest; v5 changes nothing in their rules beyond the version and URI.

Validation with a summary intentionally requires the corresponding grades so the harness can recompute totals and per-case results instead of trusting aggregate fields:

```bash
python3 scripts/eval_harness.py validate \
  --run evals/runs/RUN_ID/run.json \
  --grades evals/runs/RUN_ID/grades.json \
  --summary evals/runs/RUN_ID/summary.json \
  --require-completed
```

## Runners and grader

`scripts/runners/` holds the commands that recorded the v1.8.0 Claude and Codex evidence. Each runner follows the harness contract: it reads one prompt on stdin, writes one answer on stdout, and runs without a shell. Each one starts the host CLI in an empty temporary directory with the user's installed skills, plugins, MCP servers, and settings switched off, so a baseline trial cannot load an installed copy of tui-design.

- `claude_runner.py` wraps `claude -p` with `--disable-slash-commands`, an empty `--strict-mcp-config`, `--setting-sources project`, and only the Read, Glob, and Grep tools. A with-skill prompt names the skill directory, and only that directory is added with `--add-dir`.
- `codex_runner.py` wraps `codex exec` in a read-only, ephemeral sandbox with `--ignore-user-config` and web search disabled. Every `SKILL.md` under `~/.agents/skills` and `$CODEX_HOME/skills` is disabled through `skills.config`; Codex's bundled system skills stay available in both conditions.
- `claude_grader.py` grades a finished run blind. For each trial it sends the grading prompt, the case question, the numbered assertions, and the answer, without the condition, host, or model. It requires one `{passed, note}` entry per assertion, writes schema-v5 grades with `kind: "model"` and a one-sentence note on every assertion, and copies the grading prompt into the run directory.

Set `CLAUDE_BIN` or `CODEX_BIN` when the binary on `PATH` is not the one to record. Record the version of the binary you actually ran:

```bash
CLAUDE_BIN=/path/to/claude python3 scripts/eval_harness.py run \
  --eval-set evals/v173-correction-evals.json --condition with-skill \
  --provider Anthropic --model claude-opus-5-5 --runner-version "Claude Code 2.1.295" \
  --repeat 3 --timeout 1200 \
  -- python3 scripts/runners/claude_runner.py --model claude-opus-5-5

CODEX_BIN=/path/to/codex python3 scripts/eval_harness.py run \
  --eval-set evals/v173-correction-evals.json --condition baseline \
  --provider OpenAI --model gpt-6.1-sol \
  --runner-version "codex-cli 0.160.0 (model_reasoning_effort=low)" \
  --repeat 3 --timeout 1200 \
  -- python3 scripts/runners/codex_runner.py --model gpt-6.1-sol --effort low

CLAUDE_BIN=/path/to/claude python3 scripts/runners/claude_grader.py \
  --run evals/runs/RUN_ID/run.json \
  --grading-prompt evals/grading/v180-direct-rubric-v1.md \
  --model claude-opus-5-5 --runner-version "Claude Code 2.1.295" --jobs 4
```

`trigger_probe.py` measures implicit activation instead of answer quality. It sends each query in a trigger-eval set, unchanged, to Claude Code with only this repository's plugin loaded, or to Codex with only a project-scoped copy of the skill enabled. It records whether the model loaded the skill, the tool calls behind that verdict, and per-query and per-category rates:

```bash
CLAUDE_BIN=/path/to/claude python3 scripts/runners/trigger_probe.py --host claude \
  --model claude-opus-5-5 --runner-version "Claude Code 2.1.295" \
  --eval-set evals/v180-trigger-evals.json --repeat 3 --jobs 3 --output evals/runs/trigger-claude
```

The harness records the git commit and dirty state when each run starts, so leave the worktree untouched until every run in a batch has started. Before committing bundles, check that every manifest records `"dirty": false`.

## Spot-checking the grader

Every committed bundle is graded blind by Claude, so a Claude grader scores Claude answers. `scripts/grader_spotcheck.py` re-grades a deterministic sample of trials with the Codex CLI (through `codex_runner.py`, using each bundle's own `grading-prompt.md`) and reports per-assertion agreement, Cohen's kappa, pass rates by answering provider and condition, and every disagreement:

```bash
CODEX_BIN=/path/to/codex python3 scripts/grader_spotcheck.py \
  --runs evals/results/v1.9.0-claude-behavior-comparison/*/ evals/results/v1.9.0-codex-behavior-comparison/*/ \
  --fraction 0.15 --seed 79 --jobs 3 --runner-version "codex-cli 0.164.0-alpha.11.1" \
  --output evals/results/v1.9.0-grader-spotcheck/spotcheck.json
```

The report does not touch the bundles or their grades, and it is not a schema artifact, so `validate-evidence.sh` ignores it. The v1.9.0 spot-check is in `evals/results/v1.9.0-grader-spotcheck/`.

## Outcome-based design cases and retired cases

Most older sets grade an answer against the skill's own wording, so a high score can mean the answer repeated what it read. `evals/design-outcomes-evals.json` grades things that can be counted or read off the answer instead: the nesting depth of a mockup, whether a sketch fits in 60 or 80 columns, whether a footer line fits in 40, which servers a screen names, whether seeded defects are found. The mockups carry ground truth that `make_set` checks when the set is generated, and the rubric is committed before the first run so it cannot be tuned to the result.

Cases that scored 100% on both hosts in both conditions cannot show an effect. They move to `evals/retired/saturated-2026-10.json`, which keeps each case with its four results. They are not part of any comparison; run them occasionally as regression checks. Bundles that include a retired case stay valid, because `validate-evidence.sh` checks them against the commit they ran at.

## Build checks

A model grader reading code can only judge whether the code looks right. `evals/build-checks-evals.json` asks for three complete programs instead: a Bubble Tea v2 service board in Go, a Ratatui 0.30 log viewer in Rust, and a Textual 8 task board in Python. Each reads a data file given in the prompt. The prompts name the build command, the launch command, and the answer format (a `File: <path>` line before each fenced file). They ask for features and color, but not for the behavior the skill supplies by default, so the with-skill condition is measured on whether it adds that behavior.

`scripts/runners/build_checker.py` grades a finished run by building and running every answer, and writes schema-v6 grades with `kind: "automated"`:

1. It extracts the answer's files. An answer with no usable `File:` headers fails every check, with the problem in the note.
2. It fetches dependencies from the answer's manifest (`go mod tidy`, `cargo generate-lockfile` and `cargo fetch`, or `pip install` into a virtual environment) in a toolchain container pinned by digest. This is the only stage with network access.
3. It builds without network in the same image. The resolved dependencies are kept for audit.
4. It runs the program in a pseudo-terminal inside a pinned Python container, without network and limited to 2 CPUs and 2 GB, through four fixed launches. A small terminal emulator in the checker reads the screen back and answers the usual terminal queries (cursor position, device attributes, background color).

The ten assertions are the same for every case and are checked in a fixed order: it builds; it draws a screen within 3 s at 80×24; it shows an item from the data file; the first screen names q next to the word quit; q quits within 2 s with status 0; after q, the line settings match those before launch and the alternate screen, hidden cursor, mouse, paste, focus and keyboard-enhancement modes are off; it redraws within 1.5 s of a resize to 60×20; it is still running 1 s after a resize to 20×6, with no panic or traceback; Ctrl+C quits within 2 s with the terminal restored; and with `NO_COLOR=1` it draws a screen without setting a chromatic color.

The `NO_COLOR` check allows grays. Textual answers `NO_COLOR` by rendering in monochrome, which still sets gray truecolor values, and the skill asks for meaning that survives monochrome rather than for zero escape codes. Bubble Tea v2 and crossterm strip color themselves under `NO_COLOR`, so this check fails only when a program bypasses its framework.

```bash
python3 scripts/runners/build_checker.py --run evals/runs/RUN_ID/run.json --jobs 2
```

The checker needs Docker. It copies itself into the run directory as `checker.py`, which grades.json links by digest, and records the Docker version, platform, image digests, and toolchain versions in `grader.tools`. Each trial's fetch and build logs, resolved dependencies, and the screens it read back are kept under `checks/<trial_id>/`. Launches run one at a time so concurrent builds cannot slow a timed check. The checker was calibrated against a correct and a careless program for each language before any recorded run, and `tests/test_build_checker.py` drives two small programs through the same pseudo-terminal checks without Docker.

A fetch can fail for reasons outside the answer, such as a stream error from a module proxy. The checker doesn't retry, so when a fetch log shows a network error, regrade the whole run and say so in the report. The first recorded runs are in `evals/results/v1.9.0-claude-build-checks-comparison/` and `v1.9.0-codex-build-checks-comparison/`.
