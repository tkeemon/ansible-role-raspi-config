"""Property 17: Tag selection.

*For any* tag T among the Option base tags and the six ``raspi_config:SUBMENU``
tags, the set of tasks that Ansible's tag rules select from the parsed role
(inherited tags plus ``always``) equals the ``always`` tasks plus the tasks of
that Option or Submenu_File. No task of another Option is selected. The test
cross-checks a sample of tags against ``ansible-playbook --list-tasks --tags T``.

How the test works
------------------
* ``taskparser.parse_role`` gives every task with its effective tags (tags of the
  ``import_tasks`` in ``tasks/main.yml``, of every enclosing block, and its own).
* ``ansible_selects`` reproduces ``Taggable.evaluate_tags`` of ansible-core for
  ``--tags``: ``always`` runs, ``all`` runs everything not tagged ``never``, and a
  task runs when its tags intersect the selection.
* The expected set is computed from the role's structure, not from the
  effective tags: the ``always`` part is every task of ``preflight.yml``,
  ``validate.yml``, ``deprecations.yml`` and ``first_boot.yml``; a submenu is
  the tasks of its file; an Option is the tasks under the top-level block that
  carries its base tag (or a top-level task that carries it itself, such as a
  shared prerequisite or a gate message). For ``:enable`` / ``:disable`` of a
  boolean Option the expected set is the Option's tasks minus the Change_Task of
  the opposite direction (register ending in ``_disable`` / ``_enable``).
* Hypothesis draws a selection of one to three tags from the base tags, the
  suffix tags of boolean Options, the six submenu tags and ``raspi_config``.
* A sample of tags is cross-checked against ``ansible-playbook --list-tasks``
  on a minimal playbook that applies the role. ``--list-tasks`` prints only the
  ``block`` section of blocks (not ``rescue`` / ``always``), so the comparison
  uses those tasks, in document order, by name and tag set.

**Validates: Requirements 3.6, 3.7, 21.3**
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Iterable, Optional

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import taskparser

SUBMENUS = ("system", "display", "interface", "performance", "localization", "advanced")
SUBMENU_FILES = tuple(f"{s}.yml" for s in SUBMENUS)
ALWAYS_FILES = ("preflight.yml", "validate.yml", "deprecations.yml", "first_boot.yml")
BASE_RE = re.compile(r"^raspi_config:(?P<submenu>[a-z0-9_]+):(?P<name>[a-z0-9_]+)$")
OPPOSITE = {"enable": "disable", "disable": "enable"}

ROLE = taskparser.parse_role()
BOOLEAN_OPTIONS: dict = harness.load_role_vars().get("raspi_config__options") or {}

# Tasks Ansible can run: the import_tasks entries of tasks/main.yml are not tasks.
TASKS = [t for t in ROLE.tasks if not t.is_import]


# --------------------------------------------------------------------------
# Ansible's tag rule and the structural expectation
# --------------------------------------------------------------------------
def ansible_selects(tags: Iterable[str], only_tags: Iterable[str]) -> bool:
    """``Taggable.evaluate_tags`` of ansible-core for ``--tags`` without ``--skip-tags``."""
    tags = set(tags) or {"untagged"}
    only = set(only_tags)
    if not only:
        return True
    if "always" in tags:
        return True
    if "all" in only and "never" not in tags:
        return True
    if not tags.isdisjoint(only):
        return True
    if "tagged" in only and tags != {"untagged"} and "never" not in tags:
        return True
    return False


def selected(only_tags: Iterable[str], tasks=TASKS) -> list[taskparser.ParsedTask]:
    only = set(only_tags)
    return [t for t in tasks if ansible_selects(t.effective_tags, only)]


def _top_block(task: taskparser.ParsedTask) -> Optional[taskparser.ParsedBlock]:
    chain = task.block_chain
    return chain[0] if chain else None


def _own_bases(tags: Iterable[str], stem: str) -> set[str]:
    return {m["name"] for t in tags if (m := BASE_RE.match(t)) and m["submenu"] == stem}


def option_of(task: taskparser.ParsedTask) -> set[tuple[str, str]]:
    """Options a task belongs to, from the structure of its Submenu_File."""
    if task.file not in SUBMENU_FILES:
        return set()
    stem = task.file[:-4]
    top = _top_block(task)
    names = _own_bases(top.tags if top is not None else task.tags, stem)
    return {(stem, n) for n in names}


def direction_of(task: taskparser.ParsedTask) -> Optional[str]:
    reg = task.register or ""
    if not reg.startswith("raspi_config__change_"):
        return None
    for d in OPPOSITE:
        if reg.endswith(f"_{d}"):
            return d
    return None


OPTIONS: set[tuple[str, str]] = set()
for _t in TASKS:
    OPTIONS |= option_of(_t)
BOOLEAN_TAGS = sorted((s, n) for s, n in OPTIONS if n in BOOLEAN_OPTIONS)

ALWAYS_PART = [t for t in TASKS if t.file in ALWAYS_FILES]


def expected_for(tag: str) -> set[int]:
    """Ids of the tasks the design says ``--tags tag`` runs, beyond the ``always`` part."""
    if tag == "raspi_config":
        return {id(t) for t in TASKS if t.file in SUBMENU_FILES}
    parts = tag.split(":")
    if len(parts) == 2:
        return {id(t) for t in TASKS if t.file == f"{parts[1]}.yml"}
    stem, name = parts[1], parts[2]
    members = [t for t in TASKS if (stem, name) in option_of(t)]
    if len(parts) == 3:
        return {id(t) for t in members}
    suffix = parts[3]
    return {id(t) for t in members if direction_of(t) != OPPOSITE[suffix]}


def expected(only_tags: Iterable[str]) -> list[taskparser.ParsedTask]:
    ids = {id(t) for t in ALWAYS_PART}
    for tag in only_tags:
        ids |= expected_for(tag)
    return [t for t in TASKS if id(t) in ids]


def _labels(tasks) -> list[str]:
    return [t.label() for t in tasks]


def selection_problems(only_tags: Iterable[str]) -> list[str]:
    only = list(only_tags)
    got = selected(only)
    want = expected(only)
    got_ids, want_ids = {id(t) for t in got}, {id(t) for t in want}
    problems = [f"selected but not expected: {t.label()} tags={sorted(t.effective_tags)}"
                for t in got if id(t) not in want_ids]
    problems += [f"expected but not selected: {t.label()} tags={sorted(t.effective_tags)}"
                 for t in want if id(t) not in got_ids]
    # No task of another Option, and no task of another Submenu_File.
    allowed_opts = {(p[1], p[2]) for p in (x.split(":") for x in only) if len(p) >= 3}
    allowed_files = {f"{p[1]}.yml" for p in (x.split(":") for x in only) if len(p) == 2}
    if "raspi_config" not in only:
        for t in got:
            if t.file not in SUBMENU_FILES or t.file in allowed_files:
                continue
            if not (option_of(t) & allowed_opts):
                problems.append(f"task of another Option selected: {t.label()} {sorted(option_of(t))}")
    for x in only:
        p = x.split(":")
        if len(p) == 4:
            wrong = [t for t in got if (p[1], p[2]) in option_of(t)
                     and direction_of(t) == OPPOSITE[p[3]]
                     and not any(y in t.effective_tags for y in only if y != x)]
            problems += [f"{x} runs the {OPPOSITE[p[3]]} Change_Task {t.label()}" for t in wrong]
    return problems


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------
BASE_TAGS = sorted(f"raspi_config:{s}:{n}" for s, n in OPTIONS)
SUFFIX_TAGS = sorted(f"raspi_config:{s}:{n}:{d}" for s, n in BOOLEAN_TAGS for d in OPPOSITE)
SUBMENU_TAGS = [f"raspi_config:{s}" for s in SUBMENUS]
SINGLE_TAGS = BASE_TAGS + SUFFIX_TAGS + SUBMENU_TAGS + ["raspi_config"]


def tag_selections() -> st.SearchStrategy:
    return st.lists(st.sampled_from(SINGLE_TAGS), min_size=1, max_size=3, unique=True)


# --------------------------------------------------------------------------
# Example checks
# --------------------------------------------------------------------------
def test_role_has_tags_to_select():
    assert ALWAYS_PART, "no always tasks parsed"
    assert BASE_TAGS, "no Option base tags parsed"
    assert BOOLEAN_TAGS, "no boolean Options parsed"
    assert {t.file for t in TASKS if t.file in SUBMENU_FILES} == set(SUBMENU_FILES)


def test_every_submenu_task_belongs_to_an_option():
    orphans = [t.label() for t in TASKS if t.file in SUBMENU_FILES and not option_of(t)]
    assert not orphans, f"tasks outside every Option: {orphans}"


def test_boolean_options_have_change_tasks():
    """Each boolean Option has an enabling Change_Task (A1 is one-way: no disable)."""
    problems = []
    for s, n in BOOLEAN_TAGS:
        dirs = {direction_of(t) for t in TASKS if (s, n) in option_of(t)}
        if "enable" not in dirs:
            problems.append(f"{s}:{n} has no enabling Change_Task")
    assert not problems, "\n".join(problems)


def test_ssh_enable_example():
    """Selecting ``raspi_config:interface:ssh:enable`` runs the always part and SSH Check/enable/Verify."""
    tag = "raspi_config:interface:ssh:enable"
    if ("interface", "ssh") not in OPTIONS:
        pytest.skip("I1 SSH not tagged yet")
    got = selected([tag])
    ssh = [t for t in got if t.file == "interface.yml"]
    regs = {t.register for t in ssh}
    assert all(("interface", "ssh") in option_of(t) for t in ssh), _labels(ssh)
    assert any(r and r.startswith("raspi_config__check_") for r in regs), regs
    assert any(direction_of(t) == "enable" for t in ssh), _labels(ssh)
    assert not any(direction_of(t) == "disable" for t in ssh), _labels(ssh)
    assert all(t in got for t in ALWAYS_PART)
    assert not [t for t in got if t.file in SUBMENU_FILES and t.file != "interface.yml"]


def test_every_single_tag_selects_expected_tasks():
    """Exhaustive pass over every single tag; lists every violation at once."""
    problems = []
    for tag in SINGLE_TAGS:
        problems += [f"--tags {tag}: {p}" for p in selection_problems([tag])]
    assert not problems, "\n".join(problems)


# --------------------------------------------------------------------------
# Property 17
# --------------------------------------------------------------------------
@given(only_tags=tag_selections())
def test_p17_tag_selection(only_tags):
    """**Validates: Requirements 3.6, 3.7, 21.3**"""
    problems = selection_problems(only_tags)
    assert not problems, f"--tags {','.join(only_tags)}:\n" + "\n".join(problems)


# --------------------------------------------------------------------------
# Cross-check against ansible-playbook --list-tasks
# --------------------------------------------------------------------------
def _block_section_ids() -> set[int]:
    """Ids of raw task mappings that ``--list-tasks`` prints (``block`` sections only)."""
    ids: set[int] = set()

    def walk(items) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if "block" in item:
                walk(item.get("block"))
            else:
                ids.add(id(item))

    top_blocks = [b for b in ROLE.blocks if b.parent is None]
    for b in top_blocks:
        walk(b.raw.get("block"))
    for t in TASKS:
        if t.block is None:
            ids.add(id(t.raw))
    return ids


LISTED_IDS = _block_section_ids()


def _sample_tags() -> list[str]:
    """Every submenu tag, plus the first base tag and the first boolean suffix tags per submenu."""
    sample = list(SUBMENU_TAGS)
    for s in SUBMENUS:
        bases = [t for t in BASE_TAGS if t.split(":")[1] == s]
        sample += bases[:1]
        suffixed = [t for t in SUFFIX_TAGS if t.split(":")[1] == s]
        sample += suffixed[:2]
    sample.append("raspi_config:interface:ssh:enable,raspi_config:display")
    return sample


LINE_RE = re.compile(r"^\s{6}(?P<name>.*?)\tTAGS: \[(?P<tags>.*)\]$")


def list_tasks(tmp_path, tags: str) -> list[tuple[str, frozenset[str]]]:
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        "---\n- name: Apply the role\n  hosts: localhost\n  gather_facts: false\n"
        f"  roles:\n    - role: {harness.ROLE_ROOT}\n"
    )
    env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_NOCOLOR="1")
    proc = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(playbook), "--list-tasks", "--tags", tags],
        capture_output=True, text=True, env=env, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = []
    for line in proc.stdout.splitlines():
        m = LINE_RE.match(line)
        if not m:
            continue
        name = m["name"].split(" : ", 1)[-1]
        out.append((name, frozenset(x for x in m["tags"].split(", ") if x)))
    return out


@pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
@pytest.mark.parametrize("tags", _sample_tags())
def test_p17_cross_check_list_tasks(tmp_path, tags):
    """**Validates: Requirements 3.6, 3.7, 21.3**"""
    only = tags.split(",")
    model = [(str(t.name or t.module), frozenset(t.effective_tags))
             for t in selected(only) if id(t.raw) in LISTED_IDS]
    want = [(str(t.name or t.module), frozenset(t.effective_tags))
            for t in expected(only) if id(t.raw) in LISTED_IDS]
    real = list_tasks(tmp_path, tags)
    assert real == model, (
        f"--list-tasks --tags {tags} differs from the parsed selection\n"
        f"only in ansible: {[r for r in real if r not in model]}\n"
        f"only in model: {[m for m in model if m not in real]}"
    )
    assert real == want, (
        f"--list-tasks --tags {tags} differs from the design's expectation\n"
        f"only in ansible: {[r for r in real if r not in want]}\n"
        f"only in expected: {[m for m in want if m not in real]}"
    )
