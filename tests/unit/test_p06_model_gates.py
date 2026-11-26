"""Property 6: Model gates and gate messages.

*For any* Pi_Model in 0 to 5, any board type code, any gated Option, and any
value of its Role_Variable, the Option's block ``when`` is false whenever the
Pi_Model is outside ``raspi_config__option_models[option]`` or the board type is
in ``raspi_config__board_exclusions[option]``. The gate message task runs if and
only if the gate excludes the Option and the value is neither ``""`` nor the
value in ``raspi_config__fresh_install_defaults``. The rendered message contains
the Option name, the detected Pi_Model, and the allowed Pi_Model values.

Gated Options are discovered from the parsed task files: every top-level block
whose own ``when`` references ``raspi_config__option_models`` or
``raspi_config__board_exclusions``. Each block is paired with the nearest
top-level ``debug`` task in front of it that carries the block's base tag. The
oracle is built from ``vars/main.yml`` only.

**Validates: Requirements 6.2, 6.3, 12.4, 12.5, 14.1, 14.3, 14.4, 17.3**
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import strategies
import taskparser

ROLE_VARS = harness.load_role_vars()
ALL_MODELS = [int(m) for m in ROLE_VARS.get("raspi_config__all_models") or []]
OPTION_MODELS = {k: [int(m) for m in v] for k, v in (ROLE_VARS.get("raspi_config__option_models") or {}).items()}
BOARD_EXCLUSIONS = {
    k: [int(b) for b in v] for k, v in (ROLE_VARS.get("raspi_config__board_exclusions") or {}).items()
}
BOOLEAN_OPTIONS = ROLE_VARS.get("raspi_config__options") or {}
FRESH_DEFAULTS = ROLE_VARS.get("raspi_config__fresh_install_defaults") or {}

#: Gated Options that must be found (later conversions add to the discovered set).
EXPECTED_AT_LEAST = {"overclock", "fan", "composite"}

_GATE_REF = re.compile(
    r"raspi_config__(?:option_models|board_exclusions)"
    r"(?:\.([A-Za-z0-9_]+)|\[\s*['\"]([A-Za-z0-9_]+)['\"]\s*\])"
)


class GatedOption(NamedTuple):
    key: str  # TASK_NAME, key of the gate tables
    block: taskparser.ParsedBlock
    message: taskparser.ParsedTask
    check: taskparser.ParsedTask
    variable: str
    base_tag: str


def _gate_keys(when: list) -> set[str]:
    keys: set[str] = set()
    for cond in when:
        for m in _GATE_REF.finditer(str(cond)):
            keys.add(m.group(1) or m.group(2))
    return keys


def _variable_for(key: str) -> str:
    """Role_Variable of an Option, from vars/main.yml only."""
    entry = BOOLEAN_OPTIONS.get(key)
    if isinstance(entry, dict) and entry.get("variable"):
        return str(entry["variable"])
    candidates = [name for name in FRESH_DEFAULTS if key in name]
    assert len(candidates) == 1, f"cannot pick the Role_Variable of gated Option {key!r}: {candidates}"
    return candidates[0]


def _discover() -> tuple[list[GatedOption], list[str]]:
    role = taskparser.parse_role()
    found: list[GatedOption] = []
    problems: list[str] = []
    for block in role.blocks:
        if block.parent is not None:
            continue
        keys = _gate_keys(block.when)
        if not keys:
            continue
        label = f"{block.file}:{block.line} {block.name}"
        if len(keys) != 1:
            problems.append(f"{label}: block gate references several Options {sorted(keys)}")
            continue
        key = next(iter(keys))
        base = sorted(block.tags)
        if len(base) != 1:
            problems.append(f"{label}: block must carry exactly one base tag, has {base}")
            continue
        base_tag = base[0]
        if not block.tasks:
            problems.append(f"{label}: empty block")
            continue
        first = block.tasks[0].index
        before = [
            t for t in role.by_file(block.file)
            if t.block is None and t.index < first and base_tag in t.tags and t.short_module == "debug"
        ]
        if not before:
            problems.append(f"{label}: no gate message task in front of the block")
            continue
        checks = [t for t in block.tasks if str(t.register or "").startswith("raspi_config__check_")]
        if not checks:
            problems.append(f"{label}: no Check_Task in the block")
            continue
        found.append(GatedOption(key, block, before[-1], checks[0], _variable_for(key), base_tag))
    return found, problems


GATED, DISCOVERY_PROBLEMS = _discover()
IDS = [g.key for g in GATED]


def _excluded(key: str, pi_model: int, board_type: int) -> bool:
    allowed = OPTION_MODELS.get(key, ALL_MODELS)
    return pi_model not in allowed or board_type in BOARD_EXCLUSIONS.get(key, [])


def _no_template_markers(value: Any) -> bool:
    """Generated strings with Jinja markers would be templated as trusted play vars."""
    return not any(marker in s for s in harness.flatten(value) for marker in ("{{", "{%", "{#"))


def _values_for(variable: str) -> st.SearchStrategy:
    return st.one_of(
        strategies.yaml_values().filter(_no_template_markers),
        st.just(""),
        st.just(FRESH_DEFAULTS.get(variable)),
        st.booleans(),
    )


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


def test_gated_options_are_discovered() -> None:
    assert not DISCOVERY_PROBLEMS, "\n".join(DISCOVERY_PROBLEMS)
    keys = {g.key for g in GATED}
    assert EXPECTED_AT_LEAST <= keys, f"missing gated Options: {sorted(EXPECTED_AT_LEAST - keys)}"
    assert len(IDS) == len(set(IDS)), f"an Option has more than one gated block: {IDS}"
    for g in GATED:
        assert g.key in OPTION_MODELS or g.key in BOARD_EXCLUSIONS, g.key
        assert g.variable in FRESH_DEFAULTS, g.variable


# --------------------------------------------------------------------------
# Message task shape (Requirements 6.2, 6.3)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("gated", GATED, ids=IDS)
def test_message_task_reports_ok_and_runs_under_the_option_tags(gated: GatedOption) -> None:
    msg_task = gated.message
    assert msg_task.short_module == "debug", msg_task.label()
    assert isinstance(msg_task.args, dict) and "msg" in msg_task.args, msg_task.label()
    assert msg_task.changed_when in (None, False), msg_task.label()
    assert msg_task.failed_when in (None, False), msg_task.label()
    assert "always" not in msg_task.effective_tags, msg_task.label()

    expected_own = {gated.base_tag}
    if gated.key in BOOLEAN_OPTIONS:
        expected_own |= {gated.base_tag + ":enable", gated.base_tag + ":disable"}
    # The Check_Task runs under the base tag and (for booleans) both suffix tags.
    assert expected_own <= gated.check.effective_tags, gated.check.label()
    assert msg_task.effective_tags == gated.check.effective_tags, (
        f"{msg_task.label()} tags {sorted(msg_task.effective_tags)} "
        f"!= Check_Task tags {sorted(gated.check.effective_tags)}"
    )


# --------------------------------------------------------------------------
# Gate and message (Property 6)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("gated", GATED, ids=IDS)
@given(data=st.data(), pi_model=strategies.pi_models(), board_type=strategies.board_types())
def test_model_gate_and_gate_message(
    render_when, render_text, gated: GatedOption, data, pi_model: int, board_type: int
) -> None:
    value = data.draw(_values_for(gated.variable), label=gated.variable)
    inputs = {
        "raspi_config__pi_model": pi_model,
        "raspi_config__board_type": board_type,
        gated.variable: value,
    }
    excluded = _excluded(gated.key, pi_model, board_type)

    # Block gate: every task of the Option is skipped when excluded (6.3).
    block_runs = render_when(gated.block.effective_when, inputs)
    assert block_runs == (not excluded), (
        f"{gated.block.name}: block when={block_runs} for Pi_Model {pi_model}, board {board_type}"
    )
    for task in gated.block.tasks:
        assert task.effective_when[: len(gated.block.effective_when)] == gated.block.effective_when

    # Message task: runs iff excluded and the value is managed and not the default (6.2).
    default = FRESH_DEFAULTS[gated.variable]
    expect_message = excluded and value != "" and value != default
    message_runs = render_when(gated.message.effective_when, inputs)
    assert message_runs == expect_message, (
        f"{gated.message.label()}: when={message_runs}, expected {expect_message} "
        f"for {gated.variable}={value!r}, Pi_Model {pi_model}, board {board_type}"
    )

    if message_runs:
        text = render_text(gated.message.args["msg"], inputs)
        allowed = OPTION_MODELS.get(gated.key, ALL_MODELS)
        assert gated.block.name in text, f"Option name {gated.block.name!r} missing: {text}"
        assert re.search(rf"\bPi_Model is {pi_model}\b", text), f"detected Pi_Model {pi_model} missing: {text}"
        assert ", ".join(str(m) for m in allowed) in text, f"allowed Pi_Model values {allowed} missing: {text}"
