"""Property 2: Check output classification.

*For any* Option and any Check_Task result (rc, stdout, stderr), the Check_Task's
``failed_when`` expression is false exactly when rc is 0 and the trimmed stdout
is a key of that Option's output map. The one exception is L4, where rc 1 with
empty stdout is also accepted and maps to "unset". When the expression is true,
the rescue message rendered from that result contains the Option's menu number
and name, the rc, and the output.

Check_Tasks are discovered from the parsed Submenu_Files: every ``command`` or
``shell`` task whose register starts with ``raspi_config__check_``. The Option
is the TASK_NAME of the enclosing block's base tag. The output map (the oracle)
comes from the design's Option inventory and from ``vars/main.yml``:

* boolean Options in ``raspi_config__options`` whose Check_Task is a single
  ``raspi-config nonint get_*`` call map ``0`` and ``1`` (plus the capability
  outputs below). Any other Check_Task calling the same ``get_*`` function
  shares that map, so new boolean Options are covered without editing this file;
* ``raspi-config batch f1 f2 ...`` Check_Tasks print one ``f <value>`` line per
  function, with the value domain of each function from ``BATCH_DOMAINS``;
* every other Check_Task needs an entry in ``EXPLICIT``. A Check_Task with no
  oracle fails ``test_check_tasks_are_discovered``, so a new Option cannot slip
  through untested.

Capability skips (Requirement 6.4): an output listed in ``CAPABILITY_OUTPUTS``
is accepted by the Check_Task, runs the Option's unsupported-message task, and
runs no Change_Task for either desired value.

``slurp``, ``stat`` and ``find`` reads have no rc/stdout and are outside this
property.

**Validates: Requirements 2.7, 2.8, 6.4, 15.4, 17.4**
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import taskparser

ROLE_VARS = harness.load_role_vars()
OPTIONS: dict = ROLE_VARS.get("raspi_config__options") or {}
ALL_MODELS = [int(m) for m in ROLE_VARS.get("raspi_config__all_models") or [0, 1, 2, 3, 4, 5]]
OPTION_MODELS = {k: [int(m) for m in v] for k, v in (ROLE_VARS.get("raspi_config__option_models") or {}).items()}
OVERCLOCK_PROFILES = {int(k): dict(v) for k, v in (ROLE_VARS.get("raspi_config__overclock_profiles") or {}).items()}
SQUEEKBOARD_OUTPUTS = [str(k) for k in (ROLE_VARS.get("raspi_config__squeekboard_outputs") or {})]

SUBMENU_FILES = (
    "system.yml", "display.yml", "interface.yml", "performance.yml", "localization.yml", "advanced.yml",
)
RC_MODULES = frozenset({"command", "shell"})
DIGITS = frozenset("0123456789")
BOOLEAN_MAP = frozenset({"0", "1"})

#: Outputs that mean "cannot be changed on this host" (accepted, then skipped).
CAPABILITY_OUTPUTS: dict[str, frozenset[str]] = {
    "power_led": frozenset({"-1"}),  # S8 get_leds (Requirement 6.4)
}


# --------------------------------------------------------------------------
# Oracle
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Oracle:
    """Output map of one Check_Task.

    kind:
      ``map``      rc 0 and trimmed stdout in ``keys`` (or the overclock keys)
      ``any``      rc 0, any output (string-valued Options)
      ``batch``    rc 0 and one ``<label> <value>`` line per batch label
      ``expand``   rc 0 and ``<0|1> <free bytes>`` (A1)
      ``shadow``   rc 0 and a ``getent shadow`` line with a hash field (S3)
      ``rc``       rc in ``rcs``, any output (S3 password verification)
      ``l4``       rc 0 with any output, or rc 1 with empty output (L4, C9b)
      ``never``    precondition read whose result a later assert judges (S1)
    """

    kind: str
    keys: frozenset[str] = frozenset()
    dynamic: Optional[str] = None
    labels: tuple[str, ...] = ()
    rcs: frozenset[int] = frozenset()


def _overclock_keys(pi_model: int) -> frozenset[str]:
    """P1: ``0`` (arm_freq absent) plus the arm_freq of every profile of the model."""
    return frozenset({"0"} | {str(v) for v in OVERCLOCK_PROFILES.get(pi_model, {}).values()})


#: Check_Tasks whose output map is not the plain boolean map, from the design's
#: Option inventory. Keyed by register name.
EXPLICIT: dict[str, Oracle] = {
    # S1: systemctl is-active; "Require NetworkManager" asserts on its rc.
    "raspi_config__check_wifi_nm": Oracle("never"),
    # S1: the script prints 0 (match) or 1 (none).
    "raspi_config__check_wifi": Oracle("map", BOOLEAN_MAP),
    # S3: getent shadow <user>, then perl crypt(): rc 0 verified, 1 not verified.
    "raspi_config__check_password_shadow": Oracle("shadow"),
    "raspi_config__check_password": Oracle("rc", rcs=frozenset({0, 1})),
    # S4: get_hostname -> string.
    "raspi_config__check_hostname": Oracle("any"),
    # S5: get_boot_cli 0 console, 1 desktop.
    "raspi_config__check_boot_behavior": Oracle("map", BOOLEAN_MAP),
    # S9: get_browser -> chromium, firefox or "".
    "raspi_config__check_browser": Oracle("map", frozenset({"", "chromium", "firefox"})),
    # D3: get_vnc_resolution -> string ("" when no file).
    "raspi_config__check_vnc_resolution": Oracle("any"),
    # D6: get_squeekboard 0/1/2 (raspi_config__squeekboard_outputs).
    "raspi_config__check_onscreen_keyboard": Oracle("map", frozenset(SQUEEKBOARD_OUTPUTS)),
    # D7: get_squeek_output -> string.
    "raspi_config__check_onscreen_keyboard_output": Oracle("any"),
    # I2: get_rpi_connect 0 active, 1 inactive.
    "raspi_config__check_rpi_connect": Oracle("map", BOOLEAN_MAP),
    # P1: get_config_var arm_freq -> 0 or a profile arm_freq of the Pi_Model.
    "raspi_config__check_overclock": Oracle("map", dynamic="overclock"),
    # L4: rc 0 -> code; rc 1 with empty output -> unset (C9b).
    "raspi_config__check_wifi_country": Oracle("l4"),
    # A1: "<can_expand> <free_bytes>".
    "raspi_config__check_expand_filesystem": Oracle("expand"),
}


def _bit(v: str) -> bool:
    return v in BOOLEAN_MAP


def _uint(v: str) -> bool:
    return bool(v) and set(v) <= DIGITS


def _int(v: str) -> bool:
    return _uint(v[1:] if v.startswith("-") else v)


#: Value domain per batch function (first word of the batch label).
BATCH_DOMAINS: dict[str, tuple[Callable[[str], bool], Callable[[], st.SearchStrategy]]] = {
    "get_overlay_conf": (_bit, lambda: st.sampled_from(["0", "1"])),
    "get_bootro_conf": (_bit, lambda: st.sampled_from(["0", "1"])),
    "get_overlay_now": (_bit, lambda: st.sampled_from(["0", "1"])),
    "get_fan": (_bit, lambda: st.sampled_from(["0", "1"])),
    "get_fan_gpio": (_uint, lambda: st.integers(0, 40).map(str)),
    "get_fan_temp": (_int, lambda: st.integers(-20, 150).map(str)),
    "get_overscan_kms": (_bit, lambda: st.sampled_from(["0", "1"])),
}


def _batch_ok(labels: tuple[str, ...], text: str) -> bool:
    lines = text.split("\n")
    if len(lines) != len(labels):
        return False
    for label, line in zip(labels, lines):
        if not line.startswith(label + " "):
            return False
        if not BATCH_DOMAINS[label.split()[0]][0](line[len(label) + 1:]):
            return False
    return True


def accepted(oracle: Oracle, rc: int, stdout: str, pi_model: int) -> bool:
    """True when the Check_Task must not fail on this result."""
    out = stdout.strip()  # Jinja ``trim`` is ``str.strip()``
    kind = oracle.kind
    if kind == "never":
        return True
    if kind == "rc":
        return rc in oracle.rcs
    if kind == "l4":
        return rc == 0 or (rc == 1 and out == "")
    if rc != 0:
        return False
    if kind == "any":
        return True
    if kind == "map":
        keys = _overclock_keys(pi_model) if oracle.dynamic == "overclock" else oracle.keys
        return out in keys
    if kind == "batch":
        return _batch_ok(oracle.labels, out)
    if kind == "expand":
        parts = out.split(" ")
        return len(parts) == 2 and parts[0] in BOOLEAN_MAP and _uint(parts[1])
    if kind == "shadow":
        return len(out.split(":")) >= 2
    raise AssertionError(f"unknown oracle kind {kind!r}")


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
@dataclass
class CheckCase:
    key: str  # TASK_NAME
    task: taskparser.ParsedTask
    block: taskparser.ParsedBlock
    oracle: Oracle
    rescue: taskparser.ParsedTask
    block_vars: dict
    capability: frozenset[str] = frozenset()
    messages: list = field(default_factory=list)  # unsupported-message tasks
    changes: list = field(default_factory=list)  # Change_Tasks of the block

    @property
    def id(self) -> str:
        return self.task.register


def _base_key(block: taskparser.ParsedBlock, stem: str) -> Optional[tuple[str, taskparser.ParsedBlock]]:
    """TASK_NAME of the innermost enclosing block that carries a base tag."""
    pattern = re.compile(rf"^raspi_config:{re.escape(stem)}:([a-z0-9_]+)$")
    for b in reversed(block.chain):
        keys = [m.group(1) for m in (pattern.match(t) for t in b.tags) if m]
        if len(keys) == 1:
            return keys[0], b
    return None


def _argv(task: taskparser.ParsedTask) -> list:
    argv = task.argv
    return [str(a) for a in argv] if isinstance(argv, list) else []


def _block_vars(task: taskparser.ParsedTask) -> dict:
    out: dict = {}
    for b in task.block_chain:
        out.update(b.raw.get("vars") or {})
    out.update(task.raw.get("vars") or {})
    return out


def _mentions(conditions: list, name: str) -> bool:
    return any(re.search(rf"\b{re.escape(name)}\b", str(c)) for c in conditions)


def _discover() -> tuple[list[CheckCase], list[str]]:
    role = taskparser.parse_role()
    tasks = [t for t in role.tasks if t.file in SUBMENU_FILES]
    checks = [
        t for t in tasks
        if str(t.register or "").startswith("raspi_config__check_") and t.short_module in RC_MODULES
    ]

    # get_* function -> output map, from the primary Check_Task of each boolean Option.
    fn_keys: dict[str, frozenset[str]] = {}
    for t in checks:
        argv = _argv(t)
        reg = str(t.register)
        key = reg[len("raspi_config__check_"):]
        entry = OPTIONS.get(key)
        if (
            isinstance(entry, dict)
            and str(entry.get("true_output")) in BOOLEAN_MAP
            and reg not in EXPLICIT
            and len(argv) == 3
            and argv[:2] == ["raspi-config", "nonint"]
        ):
            fn_keys[argv[2]] = BOOLEAN_MAP | CAPABILITY_OUTPUTS.get(key, frozenset())

    cases: list[CheckCase] = []
    problems: list[str] = []
    for t in checks:
        label = t.label()
        reg = str(t.register)
        if t.block is None:
            problems.append(f"{label}: Check_Task outside an Option block")
            continue
        found = _base_key(t.block, t.tag_prefix_file)
        if found is None:
            problems.append(f"{label}: no enclosing block with a base tag")
            continue
        key, option_block = found
        argv = _argv(t)
        if reg in EXPLICIT:
            oracle = EXPLICIT[reg]
        elif argv[:2] == ["raspi-config", "batch"] and len(argv) > 2:
            labels = tuple(argv[2:])
            unknown = [lb for lb in labels if lb.split()[0] not in BATCH_DOMAINS]
            if unknown:
                problems.append(f"{label}: no BATCH_DOMAINS entry for {unknown}")
                continue
            oracle = Oracle("batch", labels=labels)
        elif len(argv) == 3 and argv[:2] == ["raspi-config", "nonint"] and argv[2] in fn_keys:
            oracle = Oracle("map", fn_keys[argv[2]])
        else:
            problems.append(f"{label}: no output-map oracle for {reg} (add it to EXPLICIT)")
            continue

        rescues = [
            r for r in option_block.tasks
            if r.section == "rescue" and r.block is option_block and r.short_module == "fail"
        ]
        if len(rescues) != 1:
            problems.append(f"{label}: expected one rescue fail task in {option_block.name!r}, found {len(rescues)}")
            continue

        primary = reg == f"raspi_config__check_{key}"
        capability = CAPABILITY_OUTPUTS.get(key, frozenset()) if primary else frozenset()
        messages = [
            m for m in option_block.tasks
            if m.section == "block" and m.short_module == "debug" and _mentions(m.when, reg)
        ]
        if messages and not capability:
            problems.append(f"{label}: message task reads {reg} but CAPABILITY_OUTPUTS has no entry")
            continue
        if capability and not messages:
            problems.append(f"{label}: no unsupported-message task for outputs {sorted(capability)}")
            continue
        changes = [
            c for c in option_block.tasks
            if c.section == "block" and str(c.register or "").startswith("raspi_config__change_")
        ]
        cases.append(
            CheckCase(key, t, option_block, oracle, rescues[0], _block_vars(t), capability, messages, changes)
        )
    return cases, problems


CASES, DISCOVERY_PROBLEMS = _discover()
IDS = [c.id for c in CASES]

#: Check_Tasks that must be found (later Options add to the discovered set).
EXPECTED_AT_LEAST = {
    "raspi_config__check_ssh",
    "raspi_config__check_power_led",
    "raspi_config__check_hostname",
    "raspi_config__check_overclock",
    "raspi_config__check_overlayfs",
    "raspi_config__check_fan",
    "raspi_config__check_wifi_country",
    "raspi_config__check_expand_filesystem",
}


def test_check_tasks_are_discovered() -> None:
    assert not DISCOVERY_PROBLEMS, "\n".join(DISCOVERY_PROBLEMS)
    missing = EXPECTED_AT_LEAST - set(IDS)
    assert not missing, f"Check_Tasks not discovered: {sorted(missing)}"
    assert len(IDS) == len(set(IDS)), f"duplicate Check_Task registers: {IDS}"
    for case in CASES:
        entry = OPTIONS.get(case.key)
        if isinstance(entry, dict):
            assert str(case.block.name).startswith(f"{entry['menu']} "), (
                f"block {case.block.name!r} does not start with menu {entry['menu']!r}"
            )


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------
def _no_markers(s: str) -> bool:
    """Generated strings with Jinja markers would be templated as trusted vars."""
    return not any(m in s for m in ("{{", "{%", "{#"))


safe_text = st.text(max_size=30).filter(_no_markers)
rcs = st.one_of(st.just(0), st.just(0), st.just(1), st.integers(-1, 255))
whitespace = st.text(alphabet=" \t\n\r", max_size=3)


def _valid_outputs(oracle: Oracle, pi_model: int) -> st.SearchStrategy:
    kind = oracle.kind
    if kind == "map":
        keys = _overclock_keys(pi_model) if oracle.dynamic == "overclock" else oracle.keys
        return st.sampled_from(sorted(keys))
    if kind == "batch":
        parts = [BATCH_DOMAINS[lb.split()[0]][1]().map(lambda v, lb=lb: f"{lb} {v}") for lb in oracle.labels]
        return st.tuples(*parts).map("\n".join)
    if kind == "expand":
        return st.builds(lambda a, b: f"{a} {b}", st.sampled_from(["0", "1"]), st.integers(0, 2**40))
    if kind == "shadow":
        return st.just("pi:$6$abcdefgh$0123456789:19000:0:99999:7:::")
    return st.one_of(st.just(""), safe_text)


@st.composite
def stdouts(draw, oracle: Oracle, pi_model: int) -> str:
    valid = _valid_outputs(oracle, pi_model)
    kind = draw(st.sampled_from(["valid", "padded", "suffix", "double", "drop", "swapcase", "near", "text"]))
    if kind == "text":
        return draw(safe_text)
    if kind == "near":
        return draw(st.sampled_from(["", "\n", "-1", "2", "00", "0 1", "0\n1", "True", "error"]))
    v = draw(valid)
    if kind == "padded":
        return draw(whitespace) + v + draw(whitespace)
    if kind == "suffix":
        return v + draw(st.sampled_from(["x", "0", " 0", "\nextra", "\t1"]))
    if kind == "double":
        return v + v
    if kind == "drop" and v:
        i = draw(st.integers(0, len(v) - 1))
        return v[:i] + v[i + 1:]
    if kind == "swapcase":
        return v.swapcase()
    return v


def _inputs(case: CheckCase, pi_model: int, result: dict, **extra: Any) -> dict:
    return {
        **case.block_vars,
        "raspi_config__pi_model": pi_model,
        "raspi_config__board_type": 0x11,
        "raspi_config__user": "pi",
        case.task.register: result,
        **extra,
    }


def _failed_when(task: taskparser.ParsedTask) -> Any:
    """``failed_when`` as Ansible applies it (absent: fail on non-zero rc)."""
    if task.failed_when is None:
        return f"{task.register}.rc != 0"
    return task.failed_when


# --------------------------------------------------------------------------
# Property 2
# --------------------------------------------------------------------------
# Feature: raspi-config-role-completion, Property 2: Check output classification
@pytest.mark.parametrize("case", CASES, ids=IDS)
@harness.pbt_settings
@given(data=st.data())
def test_check_output_classification(render_when, render_text, case: CheckCase, data) -> None:
    """**Validates: Requirements 2.7, 2.8, 6.4, 15.4, 17.4**"""
    pi_model = data.draw(st.sampled_from(OPTION_MODELS.get(case.key, ALL_MODELS)), label="pi_model")
    rc = data.draw(rcs, label="rc")
    stdout = data.draw(stdouts(case.oracle, pi_model), label="stdout")
    stderr = data.draw(safe_text, label="stderr")
    result = {"rc": rc, "stdout": stdout, "stderr": stderr, "stdout_lines": stdout.splitlines()}
    inputs = _inputs(case, pi_model, result)

    want_ok = accepted(case.oracle, rc, stdout, pi_model)
    fails = render_when(_failed_when(case.task), inputs)
    assert fails is (not want_ok), (
        f"{case.task.label()}: failed_when={fails} for rc={rc!r} stdout={stdout!r}"
    )

    if fails:
        msg = render_text(
            case.rescue.args["msg"],
            {
                **inputs,
                "ansible_failed_task": {"name": case.task.name},
                "ansible_failed_result": {**result, "failed": True},
            },
        )
        entry = OPTIONS.get(case.key)
        if isinstance(entry, dict):
            assert str(entry["menu"]) in msg, msg
        assert str(case.block.name) in msg, msg
        if case.task.no_log:
            if case.task.register == "raspi_config__check_password_shadow" and rc == 2:
                assert "no shadow entry" in msg, msg
            else:
                assert "output hidden (no_log)" in msg, msg
        else:
            assert f"rc={rc}" in msg, msg
            assert f"stdout={stdout}" in msg, msg
            assert f"stderr={stderr}" in msg, msg
        return

    # Capability skip (6.4): message task runs, no Change_Task runs.
    if not case.capability:
        return
    unsupported = stdout.strip() in case.capability
    for message in case.messages:
        assert render_when(message.when, inputs) is unsupported, message.label()
        if unsupported:
            text = render_text(message.args.get("msg", ""), inputs)
            assert str(case.block.name) in text, text
    if unsupported:
        variable = OPTIONS[case.key]["variable"]
        for desired in (True, False):
            for change in case.changes:
                assert render_when(change.when, {**inputs, variable: desired}) is False, (
                    f"{change.label()} runs for unsupported output {stdout!r} with {variable}={desired}"
                )
