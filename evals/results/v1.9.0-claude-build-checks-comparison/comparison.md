# Claude Code build-check comparison (v1.9.0)

This study measures how the v1.9.0 skill changes the programs Claude Code writes with `claude-opus-5-5`, graded by building and running them instead of reading them. It compares a no-skill baseline with the skill on the three cases of `evals/build-checks-evals.json`, with the same host, model, runner, and prompts. It covers Claude Code only. The matching Codex study is in [`../v1.9.0-codex-build-checks-comparison/`](../v1.9.0-codex-build-checks-comparison/comparison.md).

## Protocol

- **Host and model:** Claude Code 2.1.331 (`claude -p`), model `claude-opus-5-5`. This is a newer build than the 2.1.295 used for the earlier v1.9.0 Claude studies. The CLI exposes neither seed nor temperature, and the bundles record its system prompt as unavailable.
- **Runner:** [`scripts/runners/claude_runner.py`](../../../scripts/runners/claude_runner.py). Every trial ran from an empty temporary directory with slash commands, MCP servers and user settings switched off, and with only Read, Glob and Grep available, so the answer came back as text. A with-skill prompt names the skill directory, which is added with `--add-dir`.
- **Skill snapshot:** `plugins/tui-design/skills/tui-design`, tree SHA-256 `e82a1f9e5aeed7eb9aa2020d74baa4b5db16c4ff2749353778131f468f2e4433`.
- **Source commit:** every bundle in this study ran at `90c42e5` with a clean tree (`dirty: false` in every manifest).
- **Design:** three repetitions per case and condition, with a 1,800-second trial timeout. No trial failed or timed out. Baseline trials took 86–234 s (median 139 s) and with-skill trials 394–759 s (median 486 s); with-skill answers were about twice as long (34–58 KB against 14–24 KB).
- **Grading:** by [`scripts/runners/build_checker.py`](../../../scripts/runners/build_checker.py) (`build-checks-v1`), which writes schema-v6 grades of kind `automated`. For each trial it extracts the answer's files, fetches dependencies in a toolchain image pinned by digest (the only networked stage), builds without network, and drives the program in a pseudo-terminal in a pinned Python image without network. `grader.tools` in each `grades.json` records Docker 29.4.1 on linux/arm64, go1.27.4, rustc 1.100.0, Python 3.14.10, and the three image digests. The checker is copied into each bundle as `checker.py` and hash-linked from the grades.
- **What the set is:** three complete programs that read a data file given in the prompt: a Bubble Tea v2 and Lip Gloss v2 service board in Go, a Ratatui 0.30 log viewer in Rust, and a Textual 8 task board in Python. The prompts ask for the features and for color, and leave out the behavior the skill supplies by default (quit keys, terminal restoration, resize handling, `NO_COLOR`). It is phase 3 of [#79](https://github.com/gfargo/tui-design-skill/issues/79).

| Eval set | Eval-set SHA-256 |
|---|---|
| `evals/build-checks-evals.json` | `cdd46625e85a…` |

## Results

| Eval set | Cases | Baseline | With skill | Difference |
|---|---:|---:|---:|---:|
| `evals/build-checks-evals.json` | 3 | 84/90 (93.3%) | 82/90 (91.1%) | −2.2 pp |

| Case | Baseline | With skill | Difference |
|---|---:|---:|---:|
| `go-service-board` | 30/30 (100.0%) | 30/30 (100.0%) | +0.0 pp |
| `rust-log-viewer` | 27/30 (90.0%) | 30/30 (100.0%) | +10.0 pp |
| `python-task-board` | 27/30 (90.0%) | 22/30 (73.3%) | −16.7 pp |
| **Aggregate** | **84/90 (93.3%)** | **82/90 (91.1%)** | **−2.2 pp** |

### By check

Passes out of nine trials per condition:

| Check | Baseline | With skill |
|---|---:|---:|
| 1. Builds | 9/9 | 9/9 |
| 2. Starts at 80×24 within 3 s | 9/9 | 8/9 |
| 3. Shows the data | 9/9 | 8/9 |
| 4. Names the quit key on the first screen | 6/9 | 8/9 |
| 5. q quits within 2 s with status 0 | 9/9 | 8/9 |
| 6. Terminal restored after q | 9/9 | 8/9 |
| 7. Redraws after a resize to 60×20 | 9/9 | 8/9 |
| 8. Survives 20×6 | 9/9 | 8/9 |
| 9. Ctrl+C quits and restores | 6/9 | 8/9 |
| 10. No chromatic color under `NO_COLOR` | 9/9 | 9/9 |

## Repetition variance

| Eval set | Baseline per repetition (%) | Baseline SD (pp) | With skill per repetition (%) | With-skill SD (pp) | Paired difference range |
|---|---|---:|---|---:|---|
| `build-checks` | 93.3 / 93.3 / 93.3 | 0.00 | 73.3 / 100.0 / 100.0 | 12.57 | −20.0 to +6.7 |

SD is the population standard deviation of the per-repetition pass rates.

## What failed

**Baseline (6 failures, every one repeated in all three repetitions of its case):**

- `rust-log-viewer`, check 4, all three trials: no quit hint on the first screen. In r1 the status line shows the file, filter, and position but no keys; the quit keys are only in a code comment. In r2 the key hints run past column 80 and are cut off before `q`. In r3 the help string that names `q quit` is not on the first screen.
- `python-task-board`, check 9, all three trials: the app is still running 2 s after Ctrl+C. Each keeps Textual's default bindings, in which Ctrl+C does not quit.

**With skill (8 failures, all in one trial):**

- `python-task-board` r1 crashes at startup. Its `App` subclass sets `self._ready = False` in `__init__`, which replaces Textual's own `App._ready()` coroutine, and Textual's message loop then raises `TypeError: 'bool' object is not callable`. The traceback is drawn on screen before the process exits 1, so the program "started" but fails every later check except building and `NO_COLOR`.

Every other with-skill trial passed all ten checks (80/80). Every failure was checked against the screens and output recorded in `checks/<trial_id>/smoke.json`.

The same `_ready` crash appears in the matching Codex with-skill trial. A flag that says whether the app has mounted appears in three of the six with-skill Python answers across both hosts (two named `_ready`, one `_board_ready`) and in none of the six baseline answers. A likely source is the skill's first Textual pitfall in *ecosystem-python.md*, which warns that watchers fire before mount and so invites a guard flag. That link is an inference from these six answers, not something the study tested.

## What the numbers support

Under this host, model, runner, prompt set, and three-repetition protocol, explicit use of the skill did not raise the overall pass rate (93.3% to 91.1%). It did fix every failure the baseline repeated: all six with-skill Go and Rust trials named the quit key, and both with-skill Python trials that started quit on Ctrl+C. That gain was offset by one with-skill Python trial that crashed at startup. With three repetitions, one crash moves a case by 23 points, so these numbers can't separate a real cost from chance.

Two checks never failed in either condition: every answer built, and every answer kept chromatic color out of its `NO_COLOR` output. The second was expected, since Bubble Tea v2, crossterm, and Textual each strip or reduce color under `NO_COLOR` themselves. Both checks are saturated for these frameworks.

These results don't establish a population-level effect and don't transfer to other models or hosts. Every with-skill prompt named the skill explicitly.

## Limitations

- **Three cases, three repetitions:** a small set. Per-case differences of one trial are within noise, and one crash dominates the aggregate.
- **Author-written checks:** the same project wrote the skill, the prompts, and the checker. The checks measure behavior any terminal program should have, and the checker was calibrated on hand-written correct and careless programs before this run, but a reader should judge whether each check is fair.
- **What the checker can't see:** layout quality, color choices, help screens, and every feature beyond showing the data. A program that passes all ten checks can still be poorly designed.
- **Host package caches:** the runner's Read, Glob and Grep tools can read files outside the trial directory. `go-service-board` r1 in this study's baseline says it read Bubble Tea and Lip Gloss sources from the host's Go module cache. Both conditions had the same access.
- **One grading rerun:** the first grading pass of the with-skill run failed `go-service-board` r1 on every check because `proxy.golang.org` returned a stream error during the dependency fetch. The run was regraded in full with the same checker; the other eight trials received identical verdicts on both passes, and r1 passed all ten checks. The committed grades are from the second pass.
- **CLI build:** Claude Code 2.1.331, newer than the build in the earlier v1.9.0 Claude studies. The first attempt at both runs failed in seconds because the CLI's sign-in had expired; those bundles held only the sign-in error, were discarded, and both conditions were rerun in full at the same commit.

## Evidence bundles

Each directory holds the run manifest, prompts, responses, stderr, the checker (`checker.py`), grades with a note for every check, the summary, and `checks/<trial_id>/` with the extracted file list, the fetch and build logs, the resolved dependencies, and the screens and output the checker read:

- [`v190-build-checks-claude-baseline-r3/`](v190-build-checks-claude-baseline-r3/) and [`v190-build-checks-claude-with-skill-r3/`](v190-build-checks-claude-with-skill-r3/)
