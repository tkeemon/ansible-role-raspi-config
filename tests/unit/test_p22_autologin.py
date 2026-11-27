"""Property 22: Auto login codes change only their own part.

For any current console state, current desktop state, and desired value, the
S6a code ``desired_console + 2 x current_desktop`` decodes to the desired
console state and the unchanged desktop state. The S6b code
``desired_console + 2 x desired_desktop`` decodes to both desired states.
Every code is in 0 to 3.

The test reads the raw ``vars`` of the S6a and S6b blocks in
``tasks/system.yml`` (located by tag, not by position) and the ``when``,
``argv`` and ``failed_when`` of their inner tasks (located by register name),
and renders them with Ansible's own templating engine. The oracle decodes a
code the way the pinned ``do_autologin`` does: console auto login is enabled
for codes 1 and 3, desktop auto login for codes 2 and 3.

**Validates: Requirements 10.4, 10.5**
"""
from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness

SYSTEM_FILE = "system.yml"
S5_TAG = "raspi_config:system:boot_behavior"
S6A_TAG = "raspi_config:system:console_autologin"
S6B_TAG = "raspi_config:system:desktop_autologin"

#: get_autologin_cli / get_autologin_desktop print 0 when enabled, 1 when disabled.
ENABLED = "0"
DISABLED = "1"

CHANGED = {"changed": True}
SKIPPED = {"changed": False, "skipped": True}


# --------------------------------------------------------------------------
# Oracle (from the design and the pinned do_autologin)
# --------------------------------------------------------------------------
def decode(code: int) -> tuple[bool, bool]:
    """(console, desktop) that do_autologin sets for ``code``."""
    return code in (1, 3), code in (2, 3)


def lightdm_present(fact: bool, install: dict | None) -> bool:
    return fact or bool(install and install.get("changed"))


# --------------------------------------------------------------------------
# Locating the blocks and tasks
# --------------------------------------------------------------------------
def _block_tasks(parsed_role, tag: str):
    """Tasks of the one block whose own tags include ``tag``."""
    tasks = [
        t
        for t in parsed_role.by_file(SYSTEM_FILE)
        if t.block is not None and tag in t.block.tags and t.section == "block"
    ]
    # The lightdm install block also carries the S5 / S6b tags; keep only the
    # block that registers a Check_Task for this Option.
    blocks: dict[int, list] = {}
    for t in tasks:
        blocks.setdefault(id(t.block), []).append(t)
    candidates = [
        group
        for group in blocks.values()
        if any((t.register or "").startswith("raspi_config__check_") for t in group)
    ]
    assert len(candidates) == 1, f"expected one block tagged {tag!r} with a Check_Task"
    return candidates[0]


def _by_register(tasks, register: str):
    found = [t for t in tasks if t.register == register]
    assert len(found) == 1, f"expected one task registering {register}"
    return found[0]


@pytest.fixture(scope="module")
def s6a(parsed_role):
    tasks = _block_tasks(parsed_role, S6A_TAG)
    return {
        "block": tasks[0].block,
        "vars": dict(tasks[0].block.raw.get("vars") or {}),
        "check": _by_register(tasks, "raspi_config__check_console_autologin"),
        "check_desktop": _by_register(tasks, "raspi_config__check_console_autologin_desktop"),
        "enable": _by_register(tasks, "raspi_config__change_console_autologin_enable"),
        "disable": _by_register(tasks, "raspi_config__change_console_autologin_disable"),
        "verify": _by_register(tasks, "raspi_config__verify_console_autologin"),
    }


@pytest.fixture(scope="module")
def s6b(parsed_role):
    tasks = _block_tasks(parsed_role, S6B_TAG)
    return {
        "block": tasks[0].block,
        "vars": dict(tasks[0].block.raw.get("vars") or {}),
        "check": _by_register(tasks, "raspi_config__check_desktop_autologin"),
        "enable": _by_register(tasks, "raspi_config__change_desktop_autologin_enable"),
        "disable": _by_register(tasks, "raspi_config__change_desktop_autologin_disable"),
        "verify": _by_register(tasks, "raspi_config__verify_desktop_autologin"),
    }


@pytest.fixture(scope="module")
def s5(parsed_role):
    tasks = _block_tasks(parsed_role, S5_TAG)
    return {
        "vars": dict(tasks[0].block.raw.get("vars") or {}),
        "change": _by_register(tasks, "raspi_config__change_boot_behavior"),
    }


def _code(argv: list[str]) -> int:
    assert argv[:3] == ["raspi-config", "nonint", "do_autologin"], argv
    assert len(argv) == 4, argv
    return int(argv[3])


# --------------------------------------------------------------------------
# Examples
# --------------------------------------------------------------------------
@pytest.mark.parametrize("behavior, code", [("console", "B1"), ("desktop", "B2")])
def test_boot_target_codes(s5, render_argv, behavior, code) -> None:
    """S5 uses do_boot_target B1 / B2; auto login is left to S6a and S6b."""
    inputs = {
        **s5["vars"],
        "raspi_config_boot_behavior": behavior,
        "raspi_config__check_boot_behavior": {"stdout": "x", "rc": 0},
    }
    assert render_argv(s5["change"], inputs) == ["raspi-config", "nonint", "do_boot_target", code]


def test_console_enable_keeps_desktop_on(s6a, render_argv) -> None:
    inputs = {
        **s6a["vars"],
        "ansible_facts": {"packages": {"lightdm": [{"version": "1"}]}},
        "raspi_config_enable_console_autologin": True,
        "raspi_config__check_console_autologin": {"stdout": DISABLED, "rc": 0},
        "raspi_config__check_console_autologin_desktop": {"stdout": ENABLED, "rc": 0},
    }
    assert render_argv(s6a["enable"], inputs) == ["raspi-config", "nonint", "do_autologin", "3"]


# --------------------------------------------------------------------------
# Property 22
# --------------------------------------------------------------------------
states = st.sampled_from([ENABLED, DISABLED])
padding = st.sampled_from(["", "\n", " ", "\n\n", "\t"])
install_results = st.sampled_from([None, CHANGED, {"changed": False}, SKIPPED])


@st.composite
def autologin_cases(draw):
    return {
        "cur_console": draw(states),
        "cur_desktop": draw(states),
        "pad": draw(padding),
        "lightdm_fact": draw(st.booleans()),
        "facts_without_packages": draw(st.booleans()),
        "install": draw(install_results),
        "want_console": draw(st.booleans()),
        "want_desktop": draw(st.booleans()),
        "verify_console": draw(states),
        "verify_desktop": draw(states),
    }


def _common(case: dict) -> dict:
    if case["lightdm_fact"]:
        facts = {"packages": {"lightdm": [{"version": "1.32.0"}]}}
    elif case["facts_without_packages"]:
        facts = {}
    else:
        facts = {"packages": {"openssh-server": [{"version": "1"}]}}
    inputs = {
        "ansible_facts": facts,
        "raspi_config_enable_console_autologin": case["want_console"],
        "raspi_config_enable_desktop_autologin": case["want_desktop"],
    }
    if case["install"] is not None:
        inputs["raspi_config__install_lightdm"] = case["install"]
    return inputs


# Feature: raspi-config-role-completion, Property 22: Auto login codes change only their own part
@harness.pbt_settings
@given(case=autologin_cases())
def test_console_autologin_code(s6a, render_when, render_argv, case) -> None:
    """**Validates: Requirements 10.4, 10.5**"""
    present = lightdm_present(case["lightdm_fact"], case["install"])
    inputs = {
        **s6a["vars"],
        **_common(case),
        "raspi_config__check_console_autologin": {"stdout": case["cur_console"] + case["pad"], "rc": 0},
    }

    # The desktop state is read only when lightdm is present.
    assert render_when(s6a["check_desktop"].when, inputs) is present
    if present:
        inputs["raspi_config__check_console_autologin_desktop"] = {
            "stdout": case["pad"] + case["cur_desktop"],
            "rc": 0,
        }
        assert render_when(s6a["check_desktop"].failed_when, inputs) is False
    else:
        inputs["raspi_config__check_console_autologin_desktop"] = SKIPPED
    assert render_when(s6a["check"].failed_when, inputs) is False

    # Without lightdm the desktop part is off.
    effective_desktop = present and case["cur_desktop"] == ENABLED
    console_on = case["cur_console"] == ENABLED
    want = case["want_console"]

    enable_runs = render_when(s6a["enable"].when, inputs)
    disable_runs = render_when(s6a["disable"].when, inputs)
    assert enable_runs is (want and not console_on)
    assert disable_runs is (not want and console_on)

    for task in (s6a["enable"], s6a["disable"]):
        code = _code(render_argv(task, inputs))
        assert 0 <= code <= 3
        assert code == (1 if task is s6a["enable"] else 0) + 2 * int(effective_desktop)
        if (task is s6a["enable"] and enable_runs) or (task is s6a["disable"] and disable_runs):
            # The code sets the desired console part and keeps the desktop part.
            assert decode(code) == (want, effective_desktop)

    # Verify_Task: runs after a change and fails unless the console part is reached.
    verify_inputs = {
        **inputs,
        "raspi_config__change_console_autologin_enable": CHANGED if enable_runs else SKIPPED,
        "raspi_config__change_console_autologin_disable": CHANGED if disable_runs else SKIPPED,
        "raspi_config__verify_console_autologin": {"stdout": case["verify_console"], "rc": 0},
    }
    assert render_when(s6a["verify"].when, verify_inputs) is (enable_runs or disable_runs)
    reached = (case["verify_console"] == ENABLED) is want
    assert render_when(s6a["verify"].failed_when, verify_inputs) is (not reached)


# Feature: raspi-config-role-completion, Property 22: Auto login codes change only their own part
@harness.pbt_settings
@given(case=autologin_cases())
def test_desktop_autologin_code(s6b, render_when, render_argv, case) -> None:
    """**Validates: Requirements 10.4, 10.5**"""
    present = lightdm_present(case["lightdm_fact"], case["install"])
    want_console = case["want_console"]
    want_desktop = case["want_desktop"]
    inputs = {
        **s6b["vars"],
        **_common(case),
        "raspi_config__check_desktop_autologin": {"stdout": case["cur_desktop"] + case["pad"], "rc": 0},
    }

    # S6b is skipped when desktop auto login is off and lightdm is absent.
    assert render_when(s6b["block"].when, inputs) is (want_desktop or present)
    assert render_when(s6b["check"].failed_when, inputs) is False

    desktop_on = case["cur_desktop"] == ENABLED
    enable_runs = render_when(s6b["enable"].when, inputs)
    disable_runs = render_when(s6b["disable"].when, inputs)
    assert enable_runs is (want_desktop and not desktop_on)
    assert disable_runs is (not want_desktop and desktop_on)

    for task in (s6b["enable"], s6b["disable"]):
        code = _code(render_argv(task, inputs))
        assert 0 <= code <= 3
        desktop_part = task is s6b["enable"]
        assert code == int(want_console) + 2 * int(desktop_part)
        if (task is s6b["enable"] and enable_runs) or (task is s6b["disable"] and disable_runs):
            # The code sets both parts to their desired values.
            assert decode(code) == (want_console, want_desktop)

    verify_inputs = {
        **inputs,
        "raspi_config__change_desktop_autologin_enable": CHANGED if enable_runs else SKIPPED,
        "raspi_config__change_desktop_autologin_disable": CHANGED if disable_runs else SKIPPED,
        "raspi_config__verify_desktop_autologin": {"stdout": case["verify_desktop"], "rc": 0},
    }
    assert render_when(s6b["verify"].when, verify_inputs) is (enable_runs or disable_runs)
    reached = (case["verify_desktop"] == ENABLED) is want_desktop
    assert render_when(s6b["verify"].failed_when, verify_inputs) is (not reached)


# --------------------------------------------------------------------------
# Malformed Check_Task output fails
# --------------------------------------------------------------------------
def _no_jinja(value: str) -> bool:
    return not any(d in value for d in ("{{", "{%", "{#"))


@harness.pbt_settings
@given(
    stdout=st.one_of(
        st.sampled_from(["", "2", "-1", "00", "01", "enabled", "0 1"]),
        st.text(max_size=20),
    )
    .filter(lambda s: s.strip() not in (ENABLED, DISABLED))
    .filter(_no_jinja),
    rc=st.integers(0, 3),
)
def test_malformed_check_output_fails(s6a, s6b, render_when, stdout, rc) -> None:
    """**Validates: Requirements 10.4, 10.5**"""
    result = {"stdout": stdout, "rc": rc}
    inputs = {
        **s6a["vars"],
        **s6b["vars"],
        "ansible_facts": {"packages": {"lightdm": [{"version": "1"}]}},
        "raspi_config_enable_console_autologin": False,
        "raspi_config_enable_desktop_autologin": False,
        "raspi_config__check_console_autologin": result,
        "raspi_config__check_console_autologin_desktop": result,
        "raspi_config__check_desktop_autologin": result,
    }
    for task in (s6a["check"], s6a["check_desktop"], s6b["check"]):
        assert render_when(task.failed_when, inputs) is True
