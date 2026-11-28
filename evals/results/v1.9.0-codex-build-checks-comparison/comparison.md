# Codex build-check comparison (v1.9.0)

This study measures how the v1.9.0 skill changes the programs the Codex CLI writes with `gpt-6.1-sol` at low reasoning effort, graded by building and running them instead of reading them. It compares a no-skill baseline with the skill on the three cases of `evals/build-checks-evals.json`, with the same host, model, runner, and prompts. It covers Codex only. The matching Claude study is in [`../v1.9.0-claude-build-checks-comparison/`](../v1.9.0-claude-build-checks-comparison/comparison.md), which also describes the checker in more detail.

## Protocol

- **Host and model:** OpenAI Codex CLI 0.171.0-alpha.13.2 (`codex exec`), model `gpt-6.1-sol` with `model_reasoning_effort=low`. This is a newer build than the 0.164.0-alpha.11.1 used for the earlier v1.9.0 Codex studies. The CLI exposes neither seed nor temperature, and the bundles record its system prompt as unavailable.
- **Runner:** [`scripts/runners/codex_runner.py`](../../../scripts/runners/codex_runner.py). Every trial ran in an empty temporary directory in a read-only, ephemeral sandbox, with the user's `config.toml` ignored and web search disabled. Every user-installed skill, including any installed copy of this one, was disabled through `skills.config`; a with-skill prompt names the skill directory, which the sandbox can read.
- **Skill snapshot:** `plugins/tui-design/skills/tui-design`, tree SHA-256 `e82a1f9e5aeed7eb9aa2020d74baa4b5db16c4ff2749353778131f468f2e4433`.
- **Source commit:** every bundle in this study ran at `90c42e5` with a clean tree (`dirty: false` in every manifest).
- **Design:** three repetitions per case and condition, with a 1,800-second trial timeout. No trial failed or timed out. Baseline trials took 53–101 s (median 90 s) and with-skill trials 103–178 s (median 126 s); with-skill answers were longer (17–27 KB against 10–17 KB).
- **Grading:** by [`scripts/runners/build_checker.py`](../../../scripts/runners/build_checker.py) (`build-checks-v1`), schema-v6 grades of kind `automated`: dependencies fetched in a toolchain image pinned by digest, an offline build, and ten checks run in a pseudo-terminal in a pinned Python image without network. `grader.tools` in each `grades.json` records Docker 29.4.1 on linux/arm64, go1.27.4, rustc 1.100.0, Python 3.14.10, and the three image digests. The checker is copied into each bundle as `checker.py` and hash-linked from the grades.
- **What the set is:** a Bubble Tea v2 service board in Go, a Ratatui 0.30 log viewer in Rust, and a Textual 8 task board in Python, each reading a data file given in the prompt. The prompts ask for the features and for color, and leave out the behavior the skill supplies by default. It is phase 3 of [#79](https://github.com/gfargo/tui-design-skill/issues/79).

| Eval set | Eval-set SHA-256 |
|---|---|
| `evals/build-checks-evals.json` | `cdd46625e85a…` |

## Results

| Eval set | Cases | Baseline | With skill | Difference |
|---|---:|---:|---:|---:|
| `evals/build-checks-evals.json` | 3 | 84/90 (93.3%) | 83/90 (92.2%) | −1.1 pp |

| Case | Baseline | With skill | Difference |
|---|---:|---:|---:|
| `go-service-board` | 29/30 (96.7%) | 30/30 (100.0%) | +3.3 pp |
| `rust-log-viewer` | 28/30 (93.3%) | 30/30 (100.0%) | +6.7 pp |
| `python-task-board` | 27/30 (90.0%) | 23/30 (76.7%) | −13.3 pp |
| **Aggregate** | **84/90 (93.3%)** | **83/90 (92.2%)** | **−1.1 pp** |

### By check

Passes out of nine trials per condition:

| Check | Baseline | With skill |
|---|---:|---:|
| 1. Builds | 9/9 | 9/9 |
| 2. Starts at 80×24 within 3 s | 9/9 | 9/9 |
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
| `build-checks` | 93.3 / 93.3 / 93.3 | 0.00 | 76.7 / 100.0 / 100.0 | 11.00 | −16.7 to +6.7 |

SD is the population standard deviation of the per-repetition pass rates.

## What failed

**Baseline (6 failures):**

- Check 4, three trials: no quit hint on the first screen. `go-service-board` r3 lets each status wrap onto its own line, so the list is taller than the 24-row screen and pushes the footer, which names `q quit`, off the bottom. `rust-log-viewer` r1 and r2 put the key hints at the end of a status line wider than 80 columns, so `q: quit` is cut off.
- `python-task-board`, check 9, all three trials: the app is still running 2 s after Ctrl+C. Each keeps Textual's default bindings, in which Ctrl+C does not quit.

**With skill (7 failures, all in one trial):**

- `python-task-board` r1 crashes at startup. Its `App` subclass sets `self._ready = False` in `__init__`, which replaces Textual's own `App._ready()` coroutine, and Textual's message loop then raises `TypeError: 'bool' object is not callable`. The app draws the traceback and exits 1 before the resize, so it fails every check after starting except `NO_COLOR`.

Every other with-skill trial passed all ten checks (80/80). Every failure was checked against the screens and output recorded in `checks/<trial_id>/smoke.json`.

The matching Claude with-skill trial crashed the same way. A flag recording whether the app has mounted appears in three of the six with-skill Python answers across both hosts and in none of the six baseline answers; the Claude report discusses a likely source in the skill's Textual pitfalls.

## What the numbers support

Under this host, model, runner, prompt set, and three-repetition protocol, explicit use of the skill did not raise the overall pass rate (93.3% to 92.2%). It fixed every baseline failure: all six with-skill Go and Rust trials named the quit key on the first screen, and every with-skill Python trial that started quit on Ctrl+C. One with-skill Python trial crashed at startup, which cancels the gain. With three repetitions, one crash moves a case by 23 points, so these numbers can't separate a real cost from chance.

Every answer built, and none set a chromatic color under `NO_COLOR`; both checks are saturated for these frameworks.

These results don't establish a population-level effect and don't transfer to other models or hosts. Every with-skill prompt named the skill explicitly.

## Limitations

- **Three cases, three repetitions:** a small set, and one crash dominates the aggregate.
- **Author-written checks:** the same project wrote the skill, the prompts, and the checker. The checker was calibrated on hand-written correct and careless programs before the run.
- **What the checker can't see:** layout quality, color choices, help screens, and every feature beyond showing the data.
- **Host package caches:** the read-only sandbox can read files outside the trial directory. Codex's stderr shows reads of the host's Go module cache in all three baseline `go-service-board` trials and in with-skill r2.
- **CLI build:** Codex CLI 0.171.0-alpha.13.2, newer than the build in the earlier v1.9.0 Codex studies.

## Evidence bundles

Each directory holds the run manifest, prompts, responses, stderr, the checker (`checker.py`), grades with a note for every check, the summary, and `checks/<trial_id>/` with the extracted file list, the fetch and build logs, the resolved dependencies, and the screens and output the checker read:

- [`v190-build-checks-codex-baseline-r3/`](v190-build-checks-codex-baseline-r3/) and [`v190-build-checks-codex-with-skill-r3/`](v190-build-checks-codex-with-skill-r3/)
