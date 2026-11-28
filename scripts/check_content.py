#!/usr/bin/env python3
"""Content checks that keep the skill's text, inventory, and sample pins consistent.

Run by scripts/validate-release.sh; exits non-zero with one message per problem.

1. Anchors: every `](#anchor)` link in a skill Markdown file resolves to a heading
   in that file under GitHub's slug rules, and every `##` heading of a file with a
   **Contents:** block is listed in it.
2. Byte budgets: every packaged file has a budget in scripts/content-budgets.json
   and stays within it.
3. Inventory vs content: each scripts/reference-inventory.json entry names an
   existing file (a packaged skill file, or a repository file such as README.md);
   each cited source_link URL appears verbatim in that file (background sources
   say "cited": false); each pinned_version and engine_floor entry has an
   "anchor" that appears verbatim in that file.
4. Sample pins: a pinned_version entry whose package is also pinned in a sample
   harness (go.mod, Cargo.toml, requirements.txt, package.json) agrees with that
   pin at the entry's granularity.
5. Literals: CHANGELOG.md version links compare each release with the one before
   it, and README.md states no line, word, or byte counts, which go stale.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SKILL = Path("plugins/tui-design/skills/tui-design")
REPOSITORY = "https://github.com/gfargo/tui-design-skill"
GRANULARITY_PARTS = {"major": 1, "minor": 2, "patch": 3, "exact": 3}
# Inventory entries may also cover these repository files, outside the package.
REPOSITORY_FILES = {"README.md"}
SIZE_LITERAL = re.compile(r"\b\d[\d,]*(?:\.\d+)?[- ](?:lines?|words?|bytes?|KB|kB)\b")


def strip_fences(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


def github_slug(heading: str) -> str:
    text = re.sub(r"[`*]", "", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def heading_slugs(body: str) -> set[str]:
    slugs: set[str] = set()
    seen: dict[str, int] = {}
    for heading in re.findall(r"^#{1,6} (.+)$", body, flags=re.MULTILINE):
        slug = github_slug(heading)
        count = seen.get(slug, 0)
        slugs.add(slug if count == 0 else f"{slug}-{count}")
        seen[slug] = count + 1
    return slugs


def check_anchors(root: Path, markdown: list[Path]) -> list[str]:
    problems = []
    for path in markdown:
        text = path.read_text()
        body = strip_fences(text)
        slugs = heading_slugs(body)
        name = path.relative_to(root)
        for anchor in re.findall(r"\]\(#([^)\s]+)\)", body):
            if anchor not in slugs:
                problems.append(f"{name}: link to #{anchor} matches no heading")
        contents = re.search(r"\*\*Contents:\*\*\n((?:[-*] .*\n?)+)", text[:4000])
        if contents:
            listed = set(re.findall(r"\(#([^)\s]+)\)", contents.group(1)))
            for heading in re.findall(r"^## (.+)$", body, flags=re.MULTILINE):
                if github_slug(heading) not in listed:
                    problems.append(f"{name}: heading '## {heading}' is missing from its Contents block")
    return problems


def check_budgets(root: Path, packaged: list[str]) -> list[str]:
    budgets = json.loads((root / "scripts/content-budgets.json").read_text())["budgets"]
    problems = []
    for relative in packaged:
        size = (root / SKILL / relative).stat().st_size
        budget = budgets.get(relative)
        if budget is None:
            problems.append(f"{relative} has no byte budget in scripts/content-budgets.json")
        elif size > budget:
            problems.append(
                f"{relative} is {size} bytes, over its {budget}-byte budget; trim it or raise the budget "
                "in scripts/content-budgets.json in the same change"
            )
    for relative in sorted(set(budgets) - set(packaged)):
        problems.append(f"scripts/content-budgets.json budgets {relative}, which is not a packaged file")
    return problems


def check_inventory(root: Path, packaged: list[str]) -> list[str]:
    references = json.loads((root / "scripts/reference-inventory.json").read_text())["references"]
    allowed = {(SKILL / relative).as_posix() for relative in packaged} | REPOSITORY_FILES
    problems = []
    for entry in references:
        entry_id, relative = entry["id"], entry.get("file", "")
        if relative not in allowed or not (root / relative).is_file():
            problems.append(f"inventory {entry_id}: file {relative!r} is not a packaged skill file or README.md")
            continue
        text = (root / relative).read_text()
        if entry["kind"] == "source_link":
            if entry.get("cited", True) and entry["url"] not in text:
                problems.append(
                    f"inventory {entry_id}: {entry['url']} is not cited in {relative}; "
                    'fix the link, or mark a background source "cited": false'
                )
        else:
            anchor = entry.get("anchor")
            if not anchor:
                problems.append(f"inventory {entry_id}: {entry['kind']} entries need an \"anchor\" with exact text")
            elif anchor not in text:
                problems.append(f"inventory {entry_id}: anchor text not found in {relative}: {anchor!r}")
    return problems


def harness_pins(root: Path) -> dict[tuple[str, str], str]:
    samples = root / "tests/samples"
    pins: dict[tuple[str, str], str] = {}
    go_mod = samples / "go/go.mod"
    if go_mod.is_file():
        for module, version in re.findall(r"^\s*(\S+) v(\S+)", go_mod.read_text(), flags=re.MULTILINE):
            pins[("go_proxy", normalize_go_module(module))] = version
    cargo = samples / "rust/Cargo.toml"
    if cargo.is_file():
        dependencies = cargo.read_text().split("[dependencies]", 1)[-1].split("\n[", 1)[0]
        for name, spec in re.findall(r"^([\w-]+)\s*=\s*(.+)$", dependencies, flags=re.MULTILINE):
            match = re.search(r'(?:^|version\s*=\s*)"=?([\d.]+)"', spec)
            if match:
                pins[("crates_io", name)] = match.group(1)
    requirements = samples / "python/requirements.txt"
    if requirements.is_file():
        for name, version in re.findall(r"^([\w.-]+)==([\w.]+)", requirements.read_text(), flags=re.MULTILINE):
            pins[("pypi", name.lower())] = version
    package = samples / "typescript/package.json"
    if package.is_file():
        manifest = json.loads(package.read_text())
        for name, version in {**manifest.get("dependencies", {}), **manifest.get("devDependencies", {})}.items():
            pins[("npm", name)] = version.lstrip("^~=v")
    return pins


def normalize_go_module(module: str) -> str:
    # Charm's v2 modules are published under charm.land and still resolve under github.com.
    return re.sub(r"^github\.com/charmbracelet/", "charm.land/", module)


def check_sample_pins(root: Path) -> list[str]:
    references = json.loads((root / "scripts/reference-inventory.json").read_text())["references"]
    pins = harness_pins(root)
    problems = []
    for entry in references:
        if entry["kind"] != "pinned_version":
            continue
        registry = entry["registry"]
        kind = registry["type"]
        name = registry.get("module") or registry.get("crate") or registry.get("package") or ""
        key = (kind, normalize_go_module(name) if kind == "go_proxy" else name.lower() if kind == "pypi" else name)
        harness = pins.get(key)
        if harness is None:
            continue
        parts = GRANULARITY_PARTS[entry["granularity"]]
        if harness.split(".")[:parts] != entry["pinned_version"].split(".")[:parts]:
            problems.append(
                f"inventory {entry['id']} pins {name} {entry['pinned_version']} ({entry['granularity']}) "
                f"but the sample harness pins {harness}"
            )
    return problems


def check_literals(root: Path) -> list[str]:
    problems = []
    changelog = (root / "CHANGELOG.md").read_text()
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, flags=re.MULTILINE)
    links = dict(re.findall(r"^\[([^\]]+)\]:\s*(\S+)\s*$", changelog, flags=re.MULTILINE))
    for newer, older in zip(versions, versions[1:]):
        expected = f"{REPOSITORY}/compare/v{older}...v{newer}"
        if links.get(newer) != expected:
            problems.append(f"CHANGELOG.md link for [{newer}] should be {expected}")
    readme = root / "README.md"
    if readme.is_file():
        for match in SIZE_LITERAL.finditer(strip_fences(readme.read_text())):
            problems.append(f"README.md states a size that goes stale: {match.group(0)!r}")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    packaged = [
        line.strip()
        for line in (root / "scripts/skill-files.txt").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    markdown = [root / SKILL / relative for relative in packaged if relative.endswith(".md")]
    problems = [
        *check_anchors(root, markdown),
        *check_budgets(root, packaged),
        *check_inventory(root, packaged),
        *check_sample_pins(root),
        *check_literals(root),
    ]
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("Validated content: anchors, byte budgets, inventory, sample pins, literals")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
