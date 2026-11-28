# Repository guidance

## Editing the skill

Most PRs here are agent-authored edits to `plugins/tui-design/skills/tui-design/`. Before pushing, run `make check`; it runs what CI runs (see `CONTRIBUTING.md`).

- **One owner per topic.** Each topic lives in one reference; other files point to it (see *Cross-references*) instead of repeating it. `validate-release.sh` fails on a long paragraph duplicated across files.
- **Stay within the budgets.** `SKILL.md` stays under 200 lines, and each packaged file has a byte budget in `scripts/content-budgets.json`. When an addition pushes a file over, trim the same file in the same PR, or raise its budget there and say why in the PR.
- **Cite a primary source for every factual change**: a tagged upstream source file, release, or official doc, not a blog post. Add or update its `scripts/reference-inventory.json` entry: a `pinned_version` or `engine_floor` with an `anchor` that quotes the claim exactly, or a `source_link`, marked `"cited": false` when the text doesn't link it. `scripts/check_content.py` fails when the text and the inventory disagree.
- **Check pasteable samples.** Mark a code sample a reader would paste with `check=<harness>/<name>` in its fence, add the template in `tests/samples/<harness>/`, and keep the harness pin in step with the inventory (`make samples`).
- **Add a correction case for a fixed fact.** When a PR corrects something the skill said, add an eval case that would have caught it, in a new `evals/vNNN-correction-evals.json` set or the current one, and keep the eval-set notes honest about whether it has a recorded run.
- **Prefer narrow glyphs.** In new sketches and examples, prefer ASCII or characters that are one cell wide in every locale. Box drawing and symbols such as `·`, `●` and `▶` are East Asian Ambiguous width and take two cells in some locales (`visual-patterns.md` → *Localization*).

## GitHub release notes

Keep releases consistent with the existing `v1.5.1` patch and `v1.6.0` minor-release style.

- Title the release with the tag only: `vX.Y.Z`.
- Open with one sentence naming the release's purpose and line, without repeating the title.
- Use concise Markdown headings and bullets; describe shipped behavior, not the work session.
- Patch releases use `### Fixed` plus only the relevant optional sections: `### Release engineering` and `### Evaluation`.
- Minor releases use `## Highlights` with descriptive `###` subsections. Add `## Upgrade notes` only for user action and `## Release verification` for substantial validation evidence.
- Omit empty sections. Link to the changelog at the immutable release tag, never `main`.
- End with the artifact SHA-256 and a full comparison link. Create a draft, attach and verify the exact-tag asset, then publish.

Patch template:

```markdown
<One-sentence purpose for the X.Y line.>

### Fixed

- <User-visible correction.>

### Release engineering

- <Release-integrity change, when applicable.>

### Evaluation

- <Auditable evidence, when applicable.>

Asset SHA-256: `<sha256>`

See [CHANGELOG.md](https://github.com/gfargo/tui-design-skill/blob/vX.Y.Z/CHANGELOG.md) for the full change list.

**Full comparison:** https://github.com/gfargo/tui-design-skill/compare/vPREVIOUS...vX.Y.Z
```

## Cross-references

- Point to another section as `file.md` → *Heading*, citing the heading text before its ` —` or ` (` subtitle, so the pointer survives a changed subtitle. Put the file name first; a bare *Heading* means a section of the same file.
- `scripts/validate-release.sh` fails when a `file.md → *Heading*` pointer in `SKILL.md` or a reference names no heading, so rename a heading and its pointers together.
- `scripts/check_content.py` also fails when an `](#anchor)` link names no heading, or when a reference with a **Contents:** block leaves a `##` heading out of it.
