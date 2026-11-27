"""Property 16: Tag structure.

For all tasks in the six Submenu_Files, every task inside an Option block carries
the base tag ``raspi_config:<file base name>:<TASK_NAME>``. TASK_NAME matches
``^[a-z0-9_]+$``, is the same for every task of the Option, and is unique within
the file. For boolean Options, the enabling Change_Task carries ``:enable`` and
not ``:disable``, the disabling Change_Task carries ``:disable`` and not
``:enable``, and the Check_Task, Verify_Task, rescue task, and message tasks carry
both. Non-boolean Options carry no suffix tags. Blocks carry the base tag only.
Every task in ``preflight.yml``, ``validate.yml``, ``deprecations.yml``, and
``first_boot.yml`` inherits ``always``.

How the test reads the role
---------------------------
* Tasks and blocks come from ``taskparser.parse_role``; effective tags include the
  tags of the ``import_tasks`` in ``tasks/main.yml``.
* Boolean Options are the keys of ``raspi_config__options`` in ``vars/main.yml``
  (the boolean option table). Every other TASK_NAME is a value Option.
* A Change_Task is a task that registers ``raspi_config__change_*``. For a boolean
  Option the register ends in ``_enable`` or ``_disable`` (design, "Change_Task"
  row), which gives the direction. Every other task of a boolean Option (Check,
  Verify, rescue, message, package install) must carry both suffix tags.
* A shared prerequisite task (the ``lightdm`` install before S5 and S6) may carry
  the base tags of several Options. It must not be a Check, Change or Verify task,
  and the suffix rule applies per Option.
* The Option's menu id is the first word of its block name (``I1 SSH`` -> ``I1``).
  It is used to check that TASK_NAME is unique within a file and that a boolean
  Option's tag sits in the file named by its ``submenu`` entry.

The generated input is the choice of task or block (``st.sampled_from``). An
exhaustive companion test runs the same checks on every item and lists all
violations at once.

**Validates: Requirements 1.9, 3.1, 3.2, 3.3, 3.4, 3.5, 3.8**
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from hypothesis import given

import harness
import strategies
import taskparser

SUBMENUS = ("system", "display", "interface", "performance", "localization", "advanced")
SUBMENU_FILES = tuple(f"{s}.yml" for s in SUBMENUS)
ALWAYS_FILES = ("preflight.yml", "validate.yml", "deprecations.yml", "first_boot.yml")
SUFFIXES = ("enable", "disable")

TAG_RE = re.compile(r"^raspi_config:(?P<submenu>[^:]+):(?P<name>[^:]+)(?::(?P<suffix>[^:]+))?$")
TASK_NAME_RE = re.compile(r"^[a-z0-9_]+$")
OWN_REGISTER_RE = re.compile(r"^raspi_config__(check|change|verify)_")

ROLE = taskparser.parse_role()
BOOLEAN_OPTIONS: dict = harness.load_role_vars().get("raspi_config__options") or {}

SUBMENU_TASKS = [t for t in ROLE.tasks if t.file in SUBMENU_FILES]
ALWAYS_TASKS = [t for t in ROLE.tasks if t.file in ALWAYS_FILES]
SUBMENU_BLOCKS = [b for b in ROLE.blocks if b.file in SUBMENU_FILES]


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _stem(file: str) -> str:
    return file.rsplit(".", 1)[0]


def _classify(tags: Iterable[str], stem: str) -> tuple[dict[str, set[str]], list[str]]:
    """Split Option tags of ``stem`` into ``{TASK_NAME: suffixes}`` plus stray tags.

    The inherited ``raspi_config`` and ``raspi_config:<stem>`` tags are ignored.
    A name present only through a suffix tag is recorded with ``"<no base>"``.
    """
    options: dict[str, set[str]] = {}
    stray: list[str] = []
    for tag in tags:
        if tag in ("raspi_config", f"raspi_config:{stem}"):
            continue
        m = TAG_RE.match(tag)
        if (
            not m
            or m["submenu"] != stem
            or not TASK_NAME_RE.match(m["name"])
            or (m["suffix"] is not None and m["suffix"] not in SUFFIXES)
        ):
            stray.append(tag)
            continue
        options.setdefault(m["name"], set())
        if m["suffix"]:
            options[m["name"]].add(m["suffix"])
    return options, stray


def _bases(tags: Iterable[str], stem: str) -> set[str]:
    return {t.split(":")[2] for t in tags if (m := TAG_RE.match(t)) and m["submenu"] == stem
            and m["suffix"] is None}


def _direction(task: taskparser.ParsedTask) -> Optional[str]:
    reg = task.register or ""
    for suffix in SUFFIXES:
        if reg.endswith(f"_{suffix}"):
            return suffix
    return None


def _is_change(task: taskparser.ParsedTask) -> bool:
    return (task.register or "").startswith("raspi_config__change_")


def submenu_task_problems(task: taskparser.ParsedTask) -> list[str]:
    stem = _stem(task.file)
    problems: list[str] = []
    eff = task.effective_tags

    # 3.4: inherited from the import in tasks/main.yml; Option tasks never run as `always`.
    for tag in ("raspi_config", f"raspi_config:{stem}"):
        if tag not in eff:
            problems.append(f"missing inherited tag {tag!r}")
    if "always" in eff:
        problems.append("carries 'always'")

    # 3.8 / 3.1: no stray, misspelled or foreign-submenu tags.
    options, stray = _classify(eff, stem)
    if stray:
        problems.append(f"stray tags {sorted(stray)}")

    bases = _bases(eff, stem)
    # 3.1: every task belongs to an Option.
    if not bases:
        problems.append("no base tag raspi_config:%s:<TASK_NAME>" % stem)
    for name in options:
        if name not in bases:
            problems.append(f"suffix tag for {name!r} without its base tag")

    # 3.1: TASK_NAME is the same for every task of the Option: a task inside an
    # Option block adds no base tag of another Option.
    if task.block is not None:
        block_bases = _bases(task.block.effective_tags, stem)
        extra = _bases(task.tags, stem) - block_bases
        if block_bases and extra:
            problems.append(f"adds base tags {sorted(extra)} inside block of {sorted(block_bases)}")

    if len(bases) > 1 and OWN_REGISTER_RE.match(task.register or ""):
        problems.append(f"Check/Change/Verify task carries several base tags {sorted(bases)}")

    # 3.2 / 3.3 / 3.8: suffix tags per Option.
    for name in sorted(bases):
        suffixes = options.get(name, set())
        if name not in BOOLEAN_OPTIONS:
            if suffixes:
                problems.append(f"value Option {name!r} carries suffix tags {sorted(suffixes)}")
            continue
        if _is_change(task):
            direction = _direction(task)
            if direction is None:
                problems.append(
                    f"boolean Change_Task of {name!r} registers {task.register!r} "
                    "without an _enable/_disable direction"
                )
            elif suffixes != {direction}:
                problems.append(
                    f"{direction} Change_Task of {name!r} has suffixes {sorted(suffixes)}, "
                    f"expected [{direction!r}]"
                )
        elif suffixes != set(SUFFIXES):
            problems.append(
                f"non-Change task of boolean Option {name!r} has suffixes {sorted(suffixes)}, "
                "expected ['disable', 'enable']"
            )
    return problems


def submenu_block_problems(block: taskparser.ParsedBlock) -> list[str]:
    stem = _stem(block.file)
    problems: list[str] = []
    options, stray = _classify(block.tags, stem)
    if stray:
        problems.append(f"stray tags {sorted(stray)}")
    suffixed = sorted(n for n, s in options.items() if s)
    if suffixed:
        problems.append(f"block carries suffix tags for {suffixed}")
    own_bases = _bases(block.tags, stem)
    if block.parent is None:
        if not own_bases:
            problems.append("Option block has no base tag")
        if len(own_bases) > 1 and any(OWN_REGISTER_RE.match(t.register or "") for t in block.tasks):
            problems.append(
                f"block with several base tags {sorted(own_bases)} holds Check/Change/Verify tasks"
            )
    else:
        extra = own_bases - _bases(block.parent.effective_tags, stem)
        if extra and _bases(block.parent.effective_tags, stem):
            problems.append(f"nested block adds base tags {sorted(extra)}")
    return problems


def always_task_problems(task: taskparser.ParsedTask) -> list[str]:
    problems: list[str] = []
    if "always" not in task.effective_tags:
        problems.append("does not inherit 'always'")
    option_tags = sorted(t for t in task.effective_tags if t.startswith("raspi_config"))
    if option_tags:
        problems.append(f"carries Option/submenu tags {option_tags}")
    return problems


def _report(items, check) -> list[str]:
    out = []
    for item in items:
        for p in check(item):
            label = item.label() if hasattr(item, "label") else f"{item.file} block {item.name!r}"
            out.append(f"{label}: {p}")
    return out


def _option_blocks(file: str) -> list[taskparser.ParsedBlock]:
    """Top-level Option blocks with exactly one base tag (shared prerequisites excluded)."""
    stem = _stem(file)
    return [b for b in SUBMENU_BLOCKS
            if b.file == file and b.parent is None and len(_bases(b.tags, stem)) == 1]


# --------------------------------------------------------------------------
# Example checks
# --------------------------------------------------------------------------
def test_role_has_tasks_to_check():
    assert SUBMENU_TASKS, "no tasks parsed from the Submenu_Files"
    assert ALWAYS_TASKS, "no tasks parsed from preflight/validate/deprecations/first_boot"
    assert BOOLEAN_OPTIONS, "raspi_config__options missing from vars/main.yml"


def test_main_import_tags():
    """3.4, 3.5, 1.9: tags on the imports in tasks/main.yml."""
    imports = {taskparser._import_target(t): t for t in ROLE.by_file("main.yml") if t.is_import}
    assert set(imports) == set(SUBMENU_FILES) | set(ALWAYS_FILES), sorted(map(str, imports))
    for file in SUBMENU_FILES:
        assert imports[file].tags == {"raspi_config", f"raspi_config:{_stem(file)}"}, file
    for file in ALWAYS_FILES:
        assert imports[file].tags == {"always"}, file
    plain = [t.label() for t in ROLE.by_file("main.yml") if not t.is_import]
    assert not plain, f"tasks/main.yml holds tasks other than imports: {plain}"


def test_every_task_file_is_imported():
    files = {f for f in ROLE.files() if f != "main.yml"}
    missing = sorted(f for f in files if f not in ROLE.import_tags)
    assert not missing, f"task files not imported from tasks/main.yml: {missing}"


def test_boolean_options_sit_in_their_submenu_file():
    """3.1: SUBMENU_NAME equals the file of the Option, cross-checked with the option table."""
    problems = []
    for t in SUBMENU_TASKS:
        stem = _stem(t.file)
        for name in _bases(t.effective_tags, stem):
            entry = BOOLEAN_OPTIONS.get(name)
            if entry and entry.get("submenu") != stem:
                problems.append(f"{t.label()}: {name!r} belongs to {entry.get('submenu')!r}")
    assert not problems, "\n".join(problems)


def test_task_names_unique_within_file():
    """3.1: one TASK_NAME per Option, unique among the Options of the file."""
    problems = []
    for file in SUBMENU_FILES:
        stem = _stem(file)
        menu_of: dict[str, set[str]] = {}
        name_of: dict[str, set[str]] = {}
        for b in _option_blocks(file):
            (name,) = _bases(b.tags, stem)
            menu = str(b.name or "").split()[0] if b.name else "?"
            menu_of.setdefault(name, set()).add(menu)
            name_of.setdefault(menu, set()).add(name)
            entry = BOOLEAN_OPTIONS.get(name)
            if entry and entry.get("menu") != menu:
                problems.append(f"{file}: block {b.name!r} tagged {name!r}, option table says {entry.get('menu')}")
        problems += [f"{file}: TASK_NAME {n!r} used by Options {sorted(m)}"
                     for n, m in menu_of.items() if len(m) > 1]
        problems += [f"{file}: Option {m} uses several TASK_NAMEs {sorted(n)}"
                     for m, n in name_of.items() if len(n) > 1]
    assert not problems, "\n".join(problems)


def test_every_item_follows_tag_rules():
    """Exhaustive pass: list every violation of Property 16 at once."""
    problems = (
        _report(SUBMENU_TASKS, submenu_task_problems)
        + _report(SUBMENU_BLOCKS, submenu_block_problems)
        + _report(ALWAYS_TASKS, always_task_problems)
    )
    assert not problems, "\n".join(problems)


# --------------------------------------------------------------------------
# Property 16
# --------------------------------------------------------------------------
@given(task=strategies.sampled_items(SUBMENU_TASKS))
def test_p16_submenu_task_tags(task):
    """**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.8**"""
    problems = submenu_task_problems(task)
    assert not problems, f"{task.label()}: {problems}"


@given(block=strategies.sampled_items(SUBMENU_BLOCKS))
def test_p16_block_tags(block):
    """**Validates: Requirements 3.1, 3.2**"""
    problems = submenu_block_problems(block)
    assert not problems, f"{block.file} block {block.name!r}: {problems}"


@given(task=strategies.sampled_items(ALWAYS_TASKS))
def test_p16_always_tasks(task):
    """**Validates: Requirements 1.9, 3.5**"""
    problems = always_task_problems(task)
    assert not problems, f"{task.label()}: {problems}"
