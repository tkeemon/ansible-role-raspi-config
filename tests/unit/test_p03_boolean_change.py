"""Property 3: Change decision for boolean Options.

For any boolean Option in ``raspi_config__options``, any Check_Task output in that
Option's output map, and any desired value ``true`` or ``false``, the number of
Change_Tasks whose ``when`` evaluates to true is 0 when the mapped Current_State
(``output == true_output``) equals the desired value and exactly 1 otherwise. That
one task is the enabling task when the desired value is ``true`` and the disabling
task when it is ``false``.

The test is cross-cutting. It iterates over every entry of ``raspi_config__options``
and finds the Option's tasks in the parsed task files by their registered names
(``raspi_config__check_<option>``, ``raspi_config__change_<option>_enable`` and
``raspi_config__change_<option>_disable``), so Options added later are covered
without editing this file. Only the task-level ``when`` lists are evaluated; block
gates (model gates, board exclusions) belong to Property 6.

**Validates: Requirements 2.3, 2.4, 11.3, 11.5, 12.2, 12.4, 12.5, 13.1, 13.4, 13.5,
14.4, 16.2, 16.4, 16.7, 16.8, 17.1, 17.2**
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

import pytest
from hypothesis import given, strategies as st

import harness
import taskparser

ROLE_VARS = harness.load_role_vars()
OPTIONS: dict = dict(ROLE_VARS.get("raspi_config__options") or {})
ROLE = taskparser.parse_role()
NOOP_ARGV = [str(a) for a in ROLE_VARS.get("raspi_config__noop_argv", ["/bin/true"])]

#: Options whose change decision is not the plain ``output == true_output`` rule.
#: Each one has a dedicated property test.
EXCLUDED: dict[str, str] = {
    "overlayfs": "P2 uses a composite state over three readings (Property 27, test_p27_overlayfs.py)",
    "fan": "P3 also compares pin and temperature (Property 28, test_p28_fan.py)",
    "expand_filesystem": "A1 is one-way and depends on free space (Property 29, test_p29_expand.py)",
    "console_autologin": "S6a shares do_autologin with S6b (Property 22, test_p22_autologin.py)",
    "desktop_autologin": "S6b shares do_autologin with S6a (Property 22, test_p22_autologin.py)",
}

#: Check_Task outputs that are in the output map but mean "cannot be changed on
#: this host". No Change_Task may run for them, whatever the desired value is.
UNSUPPORTED_OUTPUTS: dict[str, frozenset[str]] = {
    # S8: get_leds prints -1 when the Power LED cannot be changed (Requirement 6.4).
    "power_led": frozenset({"-1"}),
}


class Precondition:
    """Extra registered state an Option's Change_Tasks read besides the Check_Task.

    ``inputs`` draws the extra variables. ``allows(direction, extra)`` is the
    oracle's view of whether that direction may run under the drawn state.
    ``permissive`` is one drawn value under which both directions may run.
    """

    def __init__(self, inputs: st.SearchStrategy, allows: Callable[[str, Any], bool], permissive: dict):
        self.inputs = inputs
        self.allows = allows
        self.permissive = permissive


PRECONDITIONS: dict[str, Precondition] = {
    # S7: enabling needs the Plymouth pix theme; without it the Option only prints
    # a message (Requirement 11.2). Disabling does not need the theme.
    "splash_screen": Precondition(
        st.booleans().map(lambda exists: {"raspi_config__check_splash_screen_theme": {"stat": {"exists": exists}}}),
        lambda direction, extra: direction == "disable"
        or extra["raspi_config__check_splash_screen_theme"]["stat"]["exists"],
        {"raspi_config__check_splash_screen_theme": {"stat": {"exists": True}}},
    ),
}

_NO_PRECONDITION = Precondition(st.just({}), lambda direction, extra: True, {})


# --------------------------------------------------------------------------
# Locating an Option's tasks
# --------------------------------------------------------------------------


def _task(register: str) -> Optional[taskparser.ParsedTask]:
    found = [t for t in ROLE if t.register == register]
    assert len(found) <= 1, f"{register} is registered by {len(found)} tasks"
    return found[0] if found else None


def _output_map(check: taskparser.ParsedTask) -> list[str]:
    """Keys of the Check_Task output map, read from its ``failed_when``.

    The Check_Tasks fail when ``stdout | trim`` is ``not in [...]``; the list is the
    output map. Falls back to ``['0', '1']``.
    """
    text = str(check.failed_when or "")
    match = re.search(r"not in \[([^\]]*)\]", text)
    if not match:
        return ["0", "1"]
    keys = [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", match.group(1))]
    return keys or ["0", "1"]


def _scoped_vars(task: taskparser.ParsedTask) -> dict:
    """``vars`` of the enclosing blocks and the task itself (inner wins)."""
    merged: dict = {}
    for block in task.block_chain:
        merged.update(block.raw.get("vars") or {})
    merged.update(task.raw.get("vars") or {})
    return merged


def _option_params() -> list:
    params = []
    for name, entry in OPTIONS.items():
        marks = []
        if name in EXCLUDED:
            marks.append(pytest.mark.skip(reason=f"excluded: {EXCLUDED[name]}"))
        elif (entry or {}).get("true_output") is None:
            marks.append(pytest.mark.skip(reason="true_output is null: state is not a single 0/1 output"))
        params.append(pytest.param(name, id=name, marks=marks))
    return params


class OptionTasks:
    def __init__(self, name: str):
        self.name = name
        self.entry = OPTIONS[name]
        self.variable = self.entry["variable"]
        self.true_output = str(self.entry["true_output"])
        self.check = _task(f"raspi_config__check_{name}")
        self.enable = _task(f"raspi_config__change_{name}_enable")
        self.disable = _task(f"raspi_config__change_{name}_disable")

    def require(self) -> None:
        if self.check is None and self.enable is None and self.disable is None:
            pytest.skip(f"Option {self.entry.get('menu')} {self.name} is not implemented yet")
        assert self.check is not None, f"{self.name}: no task registers raspi_config__check_{self.name}"
        assert self.enable is not None, f"{self.name}: no enabling Change_Task"
        assert self.disable is not None, f"{self.name}: no disabling Change_Task"


def _inputs(opt: OptionTasks, desired: Any, stdout: str, extra: dict, check_mode: bool) -> dict:
    inputs: dict = {}
    inputs.update(_scoped_vars(opt.enable))
    inputs.update(_scoped_vars(opt.disable))
    inputs.update(extra)
    inputs[opt.variable] = desired
    inputs[f"raspi_config__check_{opt.name}"] = {
        "rc": 0,
        "stdout": stdout,
        "stderr": "",
        "changed": False,
        "failed": False,
    }
    inputs["ansible_check_mode"] = check_mode
    return inputs


@st.composite
def _check_stdout(draw, keys: list[str]) -> tuple[str, str]:
    """A map key and the raw stdout the Check_Task may print for it (trim applies)."""
    key = draw(st.sampled_from(keys))
    lead = draw(st.sampled_from(["", " ", "\t"]))
    tail = draw(st.sampled_from(["", "\n", " \n", "\r\n"]))
    return key, lead + key + tail


# --------------------------------------------------------------------------
# Property 3
# --------------------------------------------------------------------------


@pytest.mark.parametrize("option", _option_params())
@given(data=st.data())
def test_boolean_change_decision(option: str, data, make_templar) -> None:
    opt = OptionTasks(option)
    opt.require()
    keys = _output_map(opt.check)
    assert opt.true_output in keys, f"{option}: true_output {opt.true_output!r} not in output map {keys}"

    pre = PRECONDITIONS.get(option, _NO_PRECONDITION)
    desired = data.draw(st.booleans(), label="desired")
    key, stdout = data.draw(_check_stdout(keys), label="check_stdout")
    extra = data.draw(pre.inputs, label="extra")
    check_mode = data.draw(st.booleans(), label="ansible_check_mode")

    templar = make_templar(_inputs(opt, desired, stdout, extra, check_mode))
    runs_enable = harness.render_when(templar, opt.enable.when)
    runs_disable = harness.render_when(templar, opt.disable.when)

    # Oracle.
    current = key == opt.true_output
    supported = key not in UNSUPPORTED_OUTPUTS.get(option, frozenset())
    expect_enable = supported and desired and not current and pre.allows("enable", extra)
    expect_disable = supported and (not desired) and current and pre.allows("disable", extra)

    assert not (runs_enable and runs_disable), f"{option}: both Change_Tasks run"
    assert runs_enable == expect_enable, (
        f"{option}: enable when={opt.enable.when} -> {runs_enable}, expected {expect_enable} "
        f"(desired={desired}, stdout={stdout!r}, true_output={opt.true_output!r}, extra={extra})"
    )
    assert runs_disable == expect_disable, (
        f"{option}: disable when={opt.disable.when} -> {runs_disable}, expected {expect_disable} "
        f"(desired={desired}, stdout={stdout!r}, true_output={opt.true_output!r}, extra={extra})"
    )
    if supported and pre.allows("enable", extra) and pre.allows("disable", extra):
        # The exact statement of Property 3: 0 tasks when state matches, else exactly 1.
        assert int(runs_enable) + int(runs_disable) == (0 if current == desired else 1)

    # argv: noop in check mode, the real raspi-config call otherwise; the two
    # directions make different calls.
    enable_argv = harness.render_argv(templar, opt.enable)
    disable_argv = harness.render_argv(templar, opt.disable)
    if check_mode:
        assert enable_argv == NOOP_ARGV
        assert disable_argv == NOOP_ARGV
    else:
        for argv in (enable_argv, disable_argv):
            assert argv[:2] == ["raspi-config", "nonint"], f"{option}: argv {argv}"
            assert argv[2].startswith("do_"), f"{option}: argv {argv}"
        assert enable_argv[2] == disable_argv[2], f"{option}: directions call different functions"
        assert enable_argv != disable_argv, f"{option}: enable and disable argv are identical"


@pytest.mark.parametrize("option", _option_params())
def test_unmanaged_value_skips_both_change_tasks(option: str, make_templar) -> None:
    """Where a boolean Role_Variable accepts ``""`` (Unmanaged_Value), no Change_Task runs.

    Boolean Role_Variables currently require a real boolean, so the validation
    predicate rejects ``""`` and the case does not arise; the test then only
    confirms that.
    """
    opt = OptionTasks(option)
    opt.require()
    predicate = (ROLE_VARS.get("raspi_config__valid_boolean") or {}).get(opt.variable)
    if predicate is not None:
        accepts_unmanaged = harness.render(make_templar({opt.variable: ""}), predicate)
        if not (accepts_unmanaged is True or str(accepts_unmanaged) == "True"):
            return  # "" is rejected by validation before any Change_Task.
    pre = PRECONDITIONS.get(option, _NO_PRECONDITION)
    for key in _output_map(opt.check):
        templar = make_templar(_inputs(opt, "", key, pre.permissive, False))
        assert not harness.render_when(templar, opt.enable.when), (option, key)
        assert not harness.render_when(templar, opt.disable.when), (option, key)


def test_every_boolean_option_is_classified() -> None:
    """Exclusions only name existing Options, so a renamed Option cannot silently drop out."""
    assert OPTIONS, "raspi_config__options is empty"
    assert set(EXCLUDED) <= set(OPTIONS)
    assert set(UNSUPPORTED_OUTPUTS) <= set(OPTIONS)
    assert set(PRECONDITIONS) <= set(OPTIONS)
