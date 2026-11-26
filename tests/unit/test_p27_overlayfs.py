"""Property 27: Overlay file system state rule.

For any triple of ``get_overlay_conf``, ``get_bootro_conf``, and
``get_overlay_now`` outputs in {0, 1} and any desired value, the P2 state matches
the desired value exactly as the P2 state rule defines (design, Performance, and
clarification C6). The Change_Task runs if and only if the state does not match.

The test reads the raw ``vars`` of the P2 block in ``tasks/performance.yml``
(located by its tag, not by position) and the ``when`` / ``failed_when`` values
of its inner tasks, and renders them with Ansible's own templating engine.

**Validates: Requirements 14.2**
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness

PERFORMANCE_FILE = "performance.yml"
BASE_TAG = "raspi_config:performance:overlayfs"
BATCH_NAMES = ("get_overlay_conf", "get_bootro_conf", "get_overlay_now")

bits = st.sampled_from(["0", "1"])
# Desired value as a YAML boolean or a string that Ansible's ``bool`` filter accepts.
desired_values = st.sampled_from([True, False, "true", "false", "yes", "no", "True", "False"])


def _as_bool(value) -> bool:
    return value is True or str(value).lower() in ("true", "yes")


def _batch_output(conf: str, bootro: str, now: str) -> str:
    return "\n".join(f"{name} {value}" for name, value in zip(BATCH_NAMES, (conf, bootro, now)))


def expected_match(desired: bool, conf: str, bootro: str, now: str) -> bool:
    """P2 state rule written out from the design (Performance, C6)."""
    want = "0" if desired else "1"
    return conf == want and (bootro == want or now == "0")


# --------------------------------------------------------------------------
# Locating the P2 block and its tasks
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def p2_tasks(parsed_role):
    tasks = [
        t
        for t in parsed_role.by_file(PERFORMANCE_FILE)
        if t.block is not None and BASE_TAG in t.block.tags
    ]
    assert tasks, f"no block tagged {BASE_TAG!r} in tasks/{PERFORMANCE_FILE}"
    blocks = {id(t.block) for t in tasks}
    assert len(blocks) == 1, "expected exactly one P2 block"
    return tasks


@pytest.fixture(scope="module")
def p2_block_vars(p2_tasks) -> dict:
    raw_vars = p2_tasks[0].block.raw.get("vars") or {}
    for name in (
        "raspi_config__overlayfs_stdout",
        "raspi_config__overlayfs_readings",
        "raspi_config__overlayfs_matches",
        "raspi_config__overlayfs_pattern",
    ):
        assert name in raw_vars, f"P2 block vars lack {name}"
    return dict(raw_vars)


def _by_register(tasks, register: str):
    found = [t for t in tasks if t.register == register and t.section == "block"]
    assert len(found) == 1, f"expected one P2 task registering {register}"
    return found[0]


@pytest.fixture(scope="module")
def p2(p2_tasks):
    return {
        "check": _by_register(p2_tasks, "raspi_config__check_overlayfs"),
        "enable": _by_register(p2_tasks, "raspi_config__change_overlayfs_enable"),
        "disable": _by_register(p2_tasks, "raspi_config__change_overlayfs_disable"),
        "verify": _by_register(p2_tasks, "raspi_config__verify_overlayfs"),
    }


def _inputs(block_vars: dict, desired, stdout: str, rc: int = 0, **extra) -> dict:
    return {
        **block_vars,
        "raspi_config_enable_overlayfs": desired,
        "raspi_config__check_overlayfs": {"stdout": stdout, "rc": rc},
        **extra,
    }


def test_change_tasks_call_do_overlayfs_in_their_direction(p2, p2_block_vars, render_argv) -> None:
    inputs = _inputs(p2_block_vars, True, _batch_output("1", "1", "1"))
    assert render_argv(p2["enable"], inputs) == ["raspi-config", "nonint", "do_overlayfs", "0"]
    assert render_argv(p2["disable"], inputs) == ["raspi-config", "nonint", "do_overlayfs", "1"]


# --------------------------------------------------------------------------
# Property 27
# --------------------------------------------------------------------------


# Feature: raspi-config-role-completion, Property 27: Overlay file system state rule
@harness.pbt_settings
@given(desired=desired_values, conf=bits, bootro=bits, now=bits, verify=st.tuples(bits, bits, bits))
def test_overlayfs_state_rule(
    p2, p2_block_vars, render_expression, render_when, desired, conf, bootro, now, verify
) -> None:
    """**Validates: Requirements 14.2**"""
    stdout = _batch_output(conf, bootro, now)
    inputs = _inputs(p2_block_vars, desired, stdout)
    want = expected_match(_as_bool(desired), conf, bootro, now)

    # The Check_Task accepts well-formed batch output with rc 0.
    assert render_when(p2["check"].failed_when, inputs) is False

    # Readings in batch order, and the state rule.
    assert render_expression("raspi_config__overlayfs_readings", inputs) == {
        "conf": conf,
        "bootro": bootro,
        "now": now,
    }
    assert bool(render_expression("raspi_config__overlayfs_matches", inputs)) is want

    # Exactly one direction runs when the state does not match, none when it does.
    enable_runs = render_when(p2["enable"].effective_when, inputs)
    disable_runs = render_when(p2["disable"].effective_when, inputs)
    if want:
        assert not enable_runs and not disable_runs
    else:
        assert enable_runs != disable_runs
        assert enable_runs is _as_bool(desired)

    # Verify_Task: runs after a change, and judges its own output by the same rule.
    changed = {"changed": True}
    skipped = {"changed": False, "skipped": True}
    verify_stdout = _batch_output(*verify)
    verify_inputs = {
        **inputs,
        **(p2["verify"].raw.get("vars") or {}),
        "raspi_config__change_overlayfs_enable": changed if enable_runs else skipped,
        "raspi_config__change_overlayfs_disable": changed if disable_runs else skipped,
        "raspi_config__verify_overlayfs": {"stdout": verify_stdout, "rc": 0},
    }
    assert render_when(p2["verify"].effective_when, verify_inputs) is (enable_runs or disable_runs)
    verify_fails = render_when(p2["verify"].failed_when, verify_inputs)
    assert verify_fails is not expected_match(_as_bool(desired), *verify)


# --------------------------------------------------------------------------
# Malformed batch output fails the Check_Task and the Verify_Task
# --------------------------------------------------------------------------


@st.composite
def malformed_outputs(draw) -> str:
    values = [draw(bits) for _ in BATCH_NAMES]
    lines = [f"{n} {v}" for n, v in zip(BATCH_NAMES, values)]
    kind = draw(st.sampled_from(["drop", "extra", "swap", "digit", "name", "space", "text"]))
    if kind == "drop":
        del lines[draw(st.integers(0, 2))]
    elif kind == "extra":
        lines.insert(draw(st.integers(0, 3)), draw(st.sampled_from(["get_overlay_now 0", "extra", "error: x"])))
    elif kind == "swap":
        i = draw(st.integers(0, 1))
        lines[i], lines[i + 1] = lines[i + 1], lines[i]
    elif kind == "digit":
        i = draw(st.integers(0, 2))
        lines[i] = f"{BATCH_NAMES[i]} {draw(st.sampled_from(['2', '', '00', '-1', 'x']))}"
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
@given(desired=desired_values, stdout=malformed_outputs())
def test_malformed_batch_output_fails(p2, p2_block_vars, render_when, desired, stdout) -> None:
    """**Validates: Requirements 14.2**"""
    inputs = _inputs(p2_block_vars, desired, stdout)
    assert render_when(p2["check"].failed_when, inputs) is True

    verify_inputs = {
        **inputs,
        **(p2["verify"].raw.get("vars") or {}),
        "raspi_config__verify_overlayfs": {"stdout": stdout, "rc": 0},
    }
    assert render_when(p2["verify"].failed_when, verify_inputs) is True


@harness.pbt_settings
@given(desired=desired_values, triple=st.tuples(bits, bits, bits), rc=st.integers(-1, 255).filter(bool))
def test_nonzero_rc_fails_the_check_task(p2, p2_block_vars, render_when, desired, triple, rc) -> None:
    """**Validates: Requirements 14.2**"""
    inputs = _inputs(p2_block_vars, desired, _batch_output(*triple), rc=rc)
    assert render_when(p2["check"].failed_when, inputs) is True
