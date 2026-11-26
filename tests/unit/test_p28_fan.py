"""Property 28: Fan decision.

For any fan state, current pin, current temperature, desired enable flag,
desired pin in 2 to 27, and desired temperature in 60 to 120, the enable
Change_Task runs if and only if the desired flag is ``true`` and the fan is
disabled or the pin differs or the temperature differs. The disable Change_Task
runs if and only if the desired flag is ``false`` and the fan is enabled,
whatever the pin and temperature are.

The test reads the raw ``vars`` of the P3 block in ``tasks/performance.yml``
(located by its tag, not by position) and the ``when`` / ``failed_when`` values
of its inner tasks (located by register name), and renders them with Ansible's
own templating engine. Gate behaviour (Pi_Model and board exclusion) is tested
separately.

**Validates: Requirements 14.3, 14.5**
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness

PERFORMANCE_FILE = "performance.yml"
BASE_TAG = "raspi_config:performance:fan"
BATCH_NAMES = ("get_fan", "get_fan_gpio", "get_fan_temp")

fan_states = st.sampled_from(["0", "1"])
desired_flags = st.booleans()
desired_pins = st.integers(2, 27)
desired_temps = st.integers(60, 120)


@st.composite
def current_readings(draw, pin: int, temp: int) -> tuple[str, int, int]:
    """Fan state, pin and temperature, often equal to the desired pin/temp."""
    state = draw(fan_states)
    cur_pin = draw(st.one_of(st.just(pin), st.integers(0, 40)))
    cur_temp = draw(st.one_of(st.just(temp), st.integers(-20, 150)))
    return state, cur_pin, cur_temp


def _batch_output(state: str, pin: int, temp: int) -> str:
    return "\n".join(f"{name} {value}" for name, value in zip(BATCH_NAMES, (state, pin, temp)))


def expected_enable(desired: bool, pin: int, temp: int, state: str, cur_pin: int, cur_temp: int) -> bool:
    return desired and (state != "0" or cur_pin != pin or cur_temp != temp)


def expected_disable(desired: bool, state: str) -> bool:
    return (not desired) and state == "0"


# --------------------------------------------------------------------------
# Locating the P3 block and its tasks
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def p3_tasks(parsed_role):
    tasks = [
        t
        for t in parsed_role.by_file(PERFORMANCE_FILE)
        if t.block is not None and BASE_TAG in t.block.tags
    ]
    assert tasks, f"no block tagged {BASE_TAG!r} in tasks/{PERFORMANCE_FILE}"
    blocks = {id(t.block) for t in tasks}
    assert len(blocks) == 1, "expected exactly one P3 block"
    return tasks


@pytest.fixture(scope="module")
def p3_block_vars(p3_tasks) -> dict:
    raw_vars = p3_tasks[0].block.raw.get("vars") or {}
    for name in (
        "raspi_config__fan_stdout",
        "raspi_config__fan_readings",
        "raspi_config__fan_enable_needed",
        "raspi_config__fan_disable_needed",
        "raspi_config__fan_pattern",
    ):
        assert name in raw_vars, f"P3 block vars lack {name}"
    return dict(raw_vars)


def _by_register(tasks, register: str):
    found = [t for t in tasks if t.register == register and t.section == "block"]
    assert len(found) == 1, f"expected one P3 task registering {register}"
    return found[0]


@pytest.fixture(scope="module")
def p3(p3_tasks):
    return {
        "check": _by_register(p3_tasks, "raspi_config__check_fan"),
        "enable": _by_register(p3_tasks, "raspi_config__change_fan_enable"),
        "disable": _by_register(p3_tasks, "raspi_config__change_fan_disable"),
        "verify": _by_register(p3_tasks, "raspi_config__verify_fan"),
    }


def _inputs(block_vars: dict, desired, pin, temp, stdout: str, rc: int = 0, **extra) -> dict:
    return {
        **block_vars,
        "raspi_config_enable_gpio_fan": desired,
        "raspi_config_gpio_fan_pin": pin,
        "raspi_config_gpio_fan_temp": temp,
        "raspi_config__check_fan": {"stdout": stdout, "rc": rc},
        **extra,
    }


def test_check_and_verify_read_the_fan_batch(p3, render_argv) -> None:
    expected = ["raspi-config", "batch", *BATCH_NAMES]
    assert render_argv(p3["check"], {}) == expected
    assert render_argv(p3["verify"], {}) == expected


def test_disable_task_calls_do_fan_1(p3, p3_block_vars, render_argv) -> None:
    inputs = _inputs(p3_block_vars, False, 14, 80, _batch_output("0", 14, 80))
    assert render_argv(p3["disable"], inputs) == ["raspi-config", "nonint", "do_fan", "1"]


# --------------------------------------------------------------------------
# Property 28
# --------------------------------------------------------------------------


@st.composite
def fan_cases(draw):
    desired = draw(desired_flags)
    pin = draw(desired_pins)
    temp = draw(desired_temps)
    current = draw(current_readings(pin, temp))
    verify = draw(current_readings(pin, temp))
    return desired, pin, temp, current, verify


# Feature: raspi-config-role-completion, Property 28: Fan decision
@harness.pbt_settings
@given(case=fan_cases())
def test_fan_decision(p3, p3_block_vars, render_expression, render_when, render_argv, case) -> None:
    """**Validates: Requirements 14.3, 14.5**"""
    desired, pin, temp, (state, cur_pin, cur_temp), verify = case
    stdout = _batch_output(state, cur_pin, cur_temp)
    inputs = _inputs(p3_block_vars, desired, pin, temp, stdout)

    # The Check_Task accepts well-formed batch output with rc 0.
    assert render_when(p3["check"].failed_when, inputs) is False

    # Readings in batch order.
    assert render_expression("raspi_config__fan_readings", inputs) == {
        "enabled": state,
        "pin": str(cur_pin),
        "temp": str(cur_temp),
    }

    want_enable = expected_enable(desired, pin, temp, state, cur_pin, cur_temp)
    want_disable = expected_disable(desired, state)
    # Own ``when`` only: the block's Model_Gate and board exclusion are gate tests.
    enable_runs = render_when(p3["enable"].when, inputs)
    disable_runs = render_when(p3["disable"].when, inputs)
    assert enable_runs is want_enable
    assert disable_runs is want_disable
    assert not (enable_runs and disable_runs)

    # The enable Change_Task passes the desired pin and temperature to do_fan.
    assert render_argv(p3["enable"], inputs) == [
        "raspi-config", "nonint", "do_fan", "0", str(pin), str(temp),
    ]

    # Verify_Task: runs after a change and judges its own output by the same rule.
    changed = {"changed": True}
    skipped = {"changed": False, "skipped": True}
    v_state, v_pin, v_temp = verify
    verify_inputs = {
        **inputs,
        **(p3["verify"].raw.get("vars") or {}),
        "raspi_config__change_fan_enable": changed if enable_runs else skipped,
        "raspi_config__change_fan_disable": changed if disable_runs else skipped,
        "raspi_config__verify_fan": {"stdout": _batch_output(v_state, v_pin, v_temp), "rc": 0},
    }
    assert render_when(p3["verify"].when, verify_inputs) is (enable_runs or disable_runs)
    verify_fails = render_when(p3["verify"].failed_when, verify_inputs)
    still_needed = expected_enable(desired, pin, temp, v_state, v_pin, v_temp) or expected_disable(
        desired, v_state
    )
    assert verify_fails is still_needed


# --------------------------------------------------------------------------
# Malformed batch output fails the Check_Task and the Verify_Task
# --------------------------------------------------------------------------


@st.composite
def malformed_outputs(draw) -> str:
    values = [draw(fan_states), str(draw(st.integers(0, 40))), str(draw(st.integers(-20, 150)))]
    lines = [f"{n} {v}" for n, v in zip(BATCH_NAMES, values)]
    kind = draw(st.sampled_from(["drop", "extra", "swap", "value", "name", "space", "text"]))
    if kind == "drop":
        del lines[draw(st.integers(0, 2))]
    elif kind == "extra":
        lines.insert(draw(st.integers(0, 3)), draw(st.sampled_from(["get_fan 0", "extra", "error: x"])))
    elif kind == "swap":
        i = draw(st.integers(0, 1))
        lines[i], lines[i + 1] = lines[i + 1], lines[i]
    elif kind == "value":
        i = draw(st.integers(0, 2))
        bad = {
            0: ["2", "", "00", "-1", "x"],
            1: ["", "-1", "x", "1.5"],
            2: ["", "x", "80.5", "--1"],
        }[i]
        lines[i] = f"{BATCH_NAMES[i]} {draw(st.sampled_from(bad))}"
    elif kind == "name":
        i = draw(st.integers(0, 2))
        lines[i] = f"get_other {values[i]}"
    elif kind == "space":
        i = draw(st.integers(0, 2))
        lines[i] = lines[i].replace(" ", draw(st.sampled_from(["  ", "\t", "=", ""])))
    else:
        return draw(st.text(max_size=80))
    return "\n".join(lines)


@harness.pbt_settings
@given(desired=desired_flags, pin=desired_pins, temp=desired_temps, stdout=malformed_outputs())
def test_malformed_batch_output_fails(p3, p3_block_vars, render_when, desired, pin, temp, stdout) -> None:
    """**Validates: Requirements 14.3, 14.5**"""
    inputs = _inputs(p3_block_vars, desired, pin, temp, stdout)
    assert render_when(p3["check"].failed_when, inputs) is True
    verify_inputs = {
        **inputs,
        **(p3["verify"].raw.get("vars") or {}),
        "raspi_config__verify_fan": {"stdout": stdout, "rc": 0},
    }
    assert render_when(p3["verify"].failed_when, verify_inputs) is True


@harness.pbt_settings
@given(
    desired=desired_flags,
    pin=desired_pins,
    temp=desired_temps,
    state=fan_states,
    rc=st.integers(-1, 255).filter(bool),
)
def test_nonzero_rc_fails_the_check_task(p3, p3_block_vars, render_when, desired, pin, temp, state, rc) -> None:
    """**Validates: Requirements 14.3, 14.5**"""
    inputs = _inputs(p3_block_vars, desired, pin, temp, _batch_output(state, pin, temp), rc=rc)
    assert render_when(p3["check"].failed_when, inputs) is True
