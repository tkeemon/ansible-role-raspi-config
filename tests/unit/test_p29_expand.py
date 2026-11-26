"""Property 29: Expand file system decision.

For any ``get_can_expand`` output, any unallocated byte count, and any value of
``raspi_config_expand_filesystem``, the A1 Change_Task runs if and only if the
variable is ``true``, the output is ``0``, and the byte count is at least
1,048,576. A1 is a one-way Option: there is no disabling Change_Task, and the
Change_Task notifies Reboot.

The test reads the raw ``vars`` of the A1 block in ``tasks/advanced.yml``
(located by its tag, not by position) and the ``when`` / ``failed_when`` values
of its inner tasks, and renders them with Ansible's own templating engine.

**Validates: Requirements 16.1**
"""
from __future__ import annotations

import re

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import harness

ADVANCED_FILE = "advanced.yml"
BASE_TAG = "raspi_config:advanced:expand_filesystem"
MIN_FREE = 1048576  # 1 MiB, Requirement 16.1

desired_values = st.sampled_from([True, False, "true", "false", "yes", "no", "True", "False"])
can_expand_values = st.sampled_from(["0", "1"])
# Byte counts concentrated around the 1 MiB threshold, plus the full range.
free_bytes = st.one_of(
    st.integers(min_value=MIN_FREE - 4, max_value=MIN_FREE + 4),
    st.integers(min_value=0, max_value=2**44),
)
padding = st.sampled_from(["", " ", "\n", " \n", "\t"])


def _as_bool(value) -> bool:
    return value is True or str(value).lower() in ("true", "yes")


def expected_change(desired: bool, can_expand: str, free: int) -> bool:
    """Requirement 16.1 written out: expand only when wanted, possible and worth it."""
    return desired and can_expand == "0" and free >= MIN_FREE


def well_formed(stdout: str) -> bool:
    """The Check_Task output format: ``<0|1> <decimal bytes>`` after trimming."""
    return re.fullmatch(r"[01] [0-9]+", stdout.strip()) is not None


# --------------------------------------------------------------------------
# Locating the A1 block and its tasks
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def a1_tasks(parsed_role):
    tasks = [
        t
        for t in parsed_role.by_file(ADVANCED_FILE)
        if t.block is not None and BASE_TAG in t.block.tags
    ]
    assert tasks, f"no block tagged {BASE_TAG!r} in tasks/{ADVANCED_FILE}"
    assert len({id(t.block) for t in tasks}) == 1, "expected exactly one A1 block"
    return tasks


@pytest.fixture(scope="module")
def a1_block_vars(a1_tasks) -> dict:
    raw_vars = a1_tasks[0].block.raw.get("vars") or {}
    for name in ("raspi_config__expand_filesystem_check_script", "raspi_config__expand_filesystem_min_free"):
        assert name in raw_vars, f"A1 block vars lack {name}"
    return dict(raw_vars)


def _by_register(tasks, register: str):
    found = [t for t in tasks if t.register == register and t.section == "block"]
    assert len(found) == 1, f"expected one A1 task registering {register}"
    return found[0]


@pytest.fixture(scope="module")
def a1(a1_tasks):
    return {
        "check": _by_register(a1_tasks, "raspi_config__check_expand_filesystem"),
        "enable": _by_register(a1_tasks, "raspi_config__change_expand_filesystem_enable"),
        "verify": _by_register(a1_tasks, "raspi_config__verify_expand_filesystem"),
    }


def _inputs(block_vars: dict, desired, stdout: str, rc: int = 0, **extra) -> dict:
    return {
        **block_vars,
        "raspi_config_expand_filesystem": desired,
        "raspi_config__check_expand_filesystem": {"stdout": stdout, "rc": rc},
        **extra,
    }


# --------------------------------------------------------------------------
# Structure: one-way Option
# --------------------------------------------------------------------------
def test_min_free_is_one_mebibyte(a1_block_vars) -> None:
    assert int(a1_block_vars["raspi_config__expand_filesystem_min_free"]) == MIN_FREE


def test_no_disabling_change_task(a1_tasks) -> None:
    registers = {t.register for t in a1_tasks if t.register}
    assert "raspi_config__change_expand_filesystem_disable" not in registers
    change_tasks = [t for t in a1_tasks if t.register and t.register.startswith("raspi_config__change_")]
    assert [t.register for t in change_tasks] == ["raspi_config__change_expand_filesystem_enable"]
    assert not any(f"{BASE_TAG}:disable" in t.tags for t in change_tasks)


def test_change_task_notifies_reboot_and_has_only_enable_tag(a1) -> None:
    enable = a1["enable"]
    assert "Reboot" in enable.notify
    assert enable.tags == frozenset({f"{BASE_TAG}:enable"})


def test_change_task_calls_do_expand_rootfs(a1, a1_block_vars, render_argv, role_variables) -> None:
    inputs = _inputs(a1_block_vars, True, f"0 {MIN_FREE}")
    assert render_argv(a1["enable"], inputs) == ["raspi-config", "nonint", "do_expand_rootfs"]
    noop = render_argv(a1["enable"], {**inputs, "ansible_check_mode": True})
    assert noop == [str(x) for x in role_variables["raspi_config__noop_argv"]]


# --------------------------------------------------------------------------
# Property 29
# --------------------------------------------------------------------------
# Feature: raspi-config-role-completion, Property 29: Expand file system decision
@harness.pbt_settings
@given(
    desired=desired_values,
    can_expand=can_expand_values,
    free=free_bytes,
    lead=padding,
    trail=padding,
    verify_can_expand=can_expand_values,
    verify_free=free_bytes,
)
@example(desired=True, can_expand="0", free=MIN_FREE, lead="", trail="\n",
         verify_can_expand="1", verify_free=0)
@example(desired=True, can_expand="0", free=MIN_FREE - 1, lead="", trail="\n",
         verify_can_expand="1", verify_free=0)
def test_expand_filesystem_decision(
    a1, a1_block_vars, render_when, desired, can_expand, free, lead, trail,
    verify_can_expand, verify_free,
) -> None:
    """**Validates: Requirements 16.1**"""
    stdout = f"{lead}{can_expand} {free}{trail}"
    inputs = _inputs(a1_block_vars, desired, stdout)
    want_bool = _as_bool(desired)

    # The block runs only when the variable is true.
    assert render_when(a1["check"].block.effective_when, inputs) is want_bool

    # The Check_Task accepts well-formed output with rc 0.
    assert render_when(a1["check"].failed_when, inputs) is False

    # The Change_Task runs exactly when the oracle says so.
    runs = render_when(a1["enable"].effective_when, inputs)
    assert runs is expected_change(want_bool, can_expand, free)

    # Verify_Task: runs after a change and fails while 1 MiB or more is still free.
    verify_inputs = {
        **inputs,
        "raspi_config__change_expand_filesystem_enable": {"changed": True} if runs
        else {"changed": False, "skipped": True},
        "raspi_config__verify_expand_filesystem": {"stdout": f"{verify_can_expand} {verify_free}\n", "rc": 0},
    }
    assert render_when(a1["verify"].effective_when, verify_inputs) is runs
    assert render_when(a1["verify"].failed_when, verify_inputs) is (verify_free >= MIN_FREE)


# --------------------------------------------------------------------------
# Malformed output or a non-zero rc fails the Check_Task and the Verify_Task
# --------------------------------------------------------------------------
@st.composite
def any_outputs(draw) -> str:
    kind = draw(st.sampled_from(["text", "near"]))
    if kind == "text":
        return draw(st.text(max_size=40))
    first = draw(st.sampled_from(["0", "1", "2", "", "00", "x", "-1"]))
    sep = draw(st.sampled_from([" ", "  ", "\t", "", ":"]))
    second = draw(st.sampled_from(["", "-1", "1x", "1.5", "1048576B"]) | st.integers(0, 2**40).map(str))
    return f"{first}{sep}{second}"


@harness.pbt_settings
@given(desired=desired_values, stdout=any_outputs(), rc=st.integers(-1, 255))
def test_check_and_verify_reject_bad_output(a1, a1_block_vars, render_when, desired, stdout, rc) -> None:
    """**Validates: Requirements 16.1**"""
    inputs = _inputs(a1_block_vars, desired, stdout, rc=rc)
    bad = rc != 0 or not well_formed(stdout)
    assert render_when(a1["check"].failed_when, inputs) is bad
    if bad:
        verify_inputs = {
            **inputs,
            "raspi_config__verify_expand_filesystem": {"stdout": stdout, "rc": rc},
        }
        assert render_when(a1["verify"].failed_when, verify_inputs) is True
