"""Property 7: Enumeration, boolean, range, and per-model validation.

For any Role_Variable listed in ``raspi_config__enums``, the boolean list, or the
range list, and any value of any YAML type, the validation predicate accepts the
value if and only if a reference Python implementation accepts it:

* an enumerated value only by exact, case-sensitive membership (``""`` only where
  the list holds it),
* a boolean value only of type ``bool`` (``"yes"``, ``"true"``, ``1``, ``0`` fail),
* a range value only of type ``int``, not ``bool``, within its inclusive bounds.

``raspi_config_overclock_settings`` is checked against the profiles of the
detected Pi_Model. Every failure message names the variable, the given value and
the accepted values or range. For ``raspi_config_boot_behavior`` values
``console_autologin`` and ``desktop_autologin``, the message also names both
auto login Role_Variables.

The test drives the assert tasks of ``tasks/validate.yml`` themselves: it renders
the task ``loop``, evaluates ``that`` with Ansible's conditional semantics for each
item, and renders ``fail_msg``, all through ansible-core's ``Templar`` over
``defaults/main.yml`` < ``vars/main.yml`` < the generated value.

**Validates: Requirements 4.8, 5.2, 5.3, 5.8, 10.1, 10.6, 14.6**
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import strategies

try:  # Resolve FQCN plugins such as ``ansible.builtin.vars`` outside ansible-playbook.
    from ansible.plugins.loader import init_plugin_loader
except ImportError:  # pragma: no cover - ansible-core releases without the function
    pass
else:
    init_plugin_loader()

VALIDATE_FILE = "validate.yml"
ROLE_VARS = harness.load_role_vars()

ENUMS: dict[str, list] = {k: list(v) for k, v in ROLE_VARS["raspi_config__enums"].items()}
BOOLEAN_VARS: list[str] = list(ROLE_VARS["raspi_config__valid_boolean"])
RANGES: dict[str, tuple[int, int]] = {
    k: (int(v["low"]), int(v["high"])) for k, v in ROLE_VARS["raspi_config__ranges"].items()
}
OVERCLOCK_PROFILES: dict[int, list[str]] = {
    int(model): [str(p) for p in profiles] for model, profiles in ROLE_VARS["raspi_config__overclock_profiles"].items()
}
REMOVED_BOOT_VALUES = ["console_autologin", "desktop_autologin"]
AUTOLOGIN_VARS = ["raspi_config_enable_console_autologin", "raspi_config_enable_desktop_autologin"]

TASK_BOOLEAN = "Assert that boolean Role_Variables hold booleans"
TASK_ENUM = "Assert that enumerated Role_Variables hold accepted values"
TASK_RANGE = "Assert that ranged Role_Variables are integers within range"
TASK_OVERCLOCK = "Assert that the overclock profile fits the Pi_Model"
TASK_REMOVED = "Assert that raspi_config_boot_behavior holds no removed value"

# --------------------------------------------------------------------------
# Reference implementation
# --------------------------------------------------------------------------


def ref_enum(var: str, value: Any) -> bool:
    # Every accepted value is a string. The YAML loader returns a str subclass,
    # so the type check is isinstance, not an exact type comparison.
    return isinstance(value, str) and value in [str(a) for a in ENUMS[var]]


def ref_boolean(value: Any) -> bool:
    return type(value) is bool


def ref_range(var: str, value: Any) -> bool:
    low, high = RANGES[var]
    return type(value) is int and low <= value <= high


def ref_overclock_accepted(model: Any) -> list[str]:
    if isinstance(model, int) and not isinstance(model, bool) and model in OVERCLOCK_PROFILES:
        return ["None"] + OVERCLOCK_PROFILES[model]
    names: list[str] = []
    for profiles in OVERCLOCK_PROFILES.values():
        names += [p for p in profiles if p not in names]
    return ["None"] + names


def ref_overclock(model: Any, value: Any) -> bool:
    return isinstance(value, str) and value in ref_overclock_accepted(model)


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------


def _templatable(value: Any) -> bool:
    """Ansible templates every play variable, so a value holding a Jinja delimiter
    is a template, not data. Such values are outside the property's input space."""
    if isinstance(value, str):
        return not any(d in value for d in ("{{", "{%", "{#"))
    if isinstance(value, list):
        return all(_templatable(v) for v in value)
    return True


def _values(*extra: st.SearchStrategy) -> st.SearchStrategy:
    return st.one_of(strategies.yaml_values(), *extra).filter(_templatable)


_NUMERIC_NEAR = st.one_of(
    st.integers(-5, 130),
    st.integers(-5, 130).map(float),
    st.integers(-5, 130).map(str),
)

_OVERCLOCK_NAMES = sorted({p for profiles in OVERCLOCK_PROFILES.values() for p in profiles} | {"None"})
_UNDEFINED = object()

# --------------------------------------------------------------------------
# Running the assert tasks
# --------------------------------------------------------------------------


class _Tasks(dict):
    """Tasks by name, with a short repr for Hypothesis failure reports."""

    def __repr__(self) -> str:
        return f"<{len(self)} tasks of {VALIDATE_FILE}>"


@pytest.fixture(scope="module")
def validate_tasks(parsed_role) -> dict[str, Any]:
    by_name = _Tasks((t.name, t) for t in parsed_role.by_file(VALIDATE_FILE))
    for name in (TASK_BOOLEAN, TASK_ENUM, TASK_RANGE, TASK_OVERCLOCK, TASK_REMOVED):
        assert name in by_name, f"tasks/validate.yml has no task named {name!r}"
        assert by_name[name].short_module == "assert"
    return by_name


def _loop_expression(task) -> str:
    return str(task.raw["loop"]).strip().removeprefix("{{").removesuffix("}}").strip()


def run_assert(task, render_expression, render_when, render_text, inputs: dict) -> dict[str, tuple[bool, str]]:
    """Evaluate an assert task: ``{loop key (or task name): (passed, fail_msg)}``.

    ``fail_msg`` is rendered only when the assertion fails.
    """
    that = task.args["that"]
    items = (
        [(item["key"], {"item": item}) for item in render_expression(_loop_expression(task), inputs)]
        if "loop" in task.raw
        else [(task.name, {})]
    )
    results: dict[str, tuple[bool, str]] = {}
    for key, extra in items:
        scope = {**inputs, **extra}
        passed = render_when(that, scope)
        message = "" if passed else render_text(task.args["fail_msg"], scope)
        results[key] = (passed, message)
    return results


def _json_forms(value: Any) -> list[str]:
    return [json.dumps(value), json.dumps(value, ensure_ascii=False)]


def _shows_value(message: str, value: Any) -> bool:
    return any(form in message for form in _json_forms(value))


def _check_others_pass(results: dict, var: str) -> None:
    for key, (passed, message) in results.items():
        if key != var:
            assert passed, f"{key} failed at its default value: {message}"


# --------------------------------------------------------------------------
# Enumerations (Requirements 4.8, 5.2, 10.1)
# --------------------------------------------------------------------------


@st.composite
def _enum_case(draw):
    var = draw(st.sampled_from(sorted(ENUMS)))
    value = draw(_values(strategies.enum_values(var, ENUMS[var])))
    return var, value


@harness.pbt_settings_large
@given(case=_enum_case())
def test_enum_predicate_matches_reference(validate_tasks, render_expression, render_when, render_text, case) -> None:
    var, value = case
    results = run_assert(validate_tasks[TASK_ENUM], render_expression, render_when, render_text, {var: value})

    assert set(results) == set(ENUMS)
    _check_others_pass(results, var)
    passed, message = results[var]
    assert passed is ref_enum(var, value), f"{var}={value!r}"
    if not passed:
        assert var in message
        assert _shows_value(message, value), message
        for accepted in ENUMS[var]:
            assert json.dumps(accepted) in message, f"accepted value {accepted!r} missing: {message}"


def test_unmanaged_value_passes_where_the_enum_accepts_it(
    validate_tasks, render_expression, render_when, render_text
) -> None:
    """Requirement 4.8: "" passes exactly where the Option accepts the Unmanaged_Value."""
    for var, accepted in ENUMS.items():
        results = run_assert(validate_tasks[TASK_ENUM], render_expression, render_when, render_text, {var: ""})
        assert results[var][0] is ("" in accepted), var


# --------------------------------------------------------------------------
# Booleans (Requirements 5.8, 10.1)
# --------------------------------------------------------------------------


@st.composite
def _boolean_case(draw):
    var = draw(st.sampled_from(BOOLEAN_VARS))
    value = draw(_values(st.booleans(), st.sampled_from(strategies.COERCIBLE)))
    return var, value


@harness.pbt_settings_large
@given(case=_boolean_case())
def test_boolean_predicate_matches_reference(
    validate_tasks, render_expression, render_when, render_text, case
) -> None:
    var, value = case
    results = run_assert(validate_tasks[TASK_BOOLEAN], render_expression, render_when, render_text, {var: value})

    assert set(results) == set(BOOLEAN_VARS)
    _check_others_pass(results, var)
    passed, message = results[var]
    assert passed is ref_boolean(value), f"{var}={value!r}"
    if not passed:
        assert var in message
        assert _shows_value(message, value), message
        assert "true" in message and "false" in message


@pytest.mark.parametrize("value", ["yes", "no", "true", "True", "false", "on", "off", "0", "1", 0, 1, None, ""])
def test_coercible_values_are_not_booleans(validate_tasks, render_expression, render_when, render_text, value) -> None:
    var = "raspi_config_enable_ssh"
    results = run_assert(validate_tasks[TASK_BOOLEAN], render_expression, render_when, render_text, {var: value})
    assert results[var][0] is False


# --------------------------------------------------------------------------
# Ranges (Requirement 5.3)
# --------------------------------------------------------------------------


@st.composite
def _range_case(draw):
    var = draw(st.sampled_from(sorted(RANGES)))
    value = draw(_values(_NUMERIC_NEAR, st.booleans()))
    return var, value


@harness.pbt_settings_large
@given(case=_range_case())
def test_range_predicate_matches_reference(validate_tasks, render_expression, render_when, render_text, case) -> None:
    var, value = case
    results = run_assert(validate_tasks[TASK_RANGE], render_expression, render_when, render_text, {var: value})

    assert set(results) == set(RANGES)
    _check_others_pass(results, var)
    passed, message = results[var]
    assert passed is ref_range(var, value), f"{var}={value!r}"
    if not passed:
        low, high = RANGES[var]
        assert var in message
        assert _shows_value(message, value), message
        assert str(low) in message and str(high) in message


@pytest.mark.parametrize(
    ("var", "value", "ok"),
    [
        ("raspi_config_gpio_fan_pin", 2, True),
        ("raspi_config_gpio_fan_pin", 27, True),
        ("raspi_config_gpio_fan_pin", 1, False),
        ("raspi_config_gpio_fan_pin", 28, False),
        ("raspi_config_gpio_fan_pin", 14.0, False),
        ("raspi_config_gpio_fan_pin", "14", False),
        ("raspi_config_gpio_fan_temp", 60, True),
        ("raspi_config_gpio_fan_temp", 120, True),
        ("raspi_config_gpio_fan_temp", 59, False),
        ("raspi_config_gpio_fan_temp", 121, False),
        ("raspi_config_gpio_fan_temp", True, False),
    ],
)
def test_range_bounds(validate_tasks, render_expression, render_when, render_text, var, value, ok) -> None:
    results = run_assert(validate_tasks[TASK_RANGE], render_expression, render_when, render_text, {var: value})
    assert results[var][0] is ok


# --------------------------------------------------------------------------
# Overclock per Pi_Model (Requirement 14.6)
# --------------------------------------------------------------------------


@st.composite
def _overclock_case(draw):
    model = draw(st.one_of(strategies.pi_models(include_invalid=True), st.just(_UNDEFINED)))
    names = st.sampled_from(_OVERCLOCK_NAMES)
    value = draw(
        _values(
            names,
            names.flatmap(lambda n: st.sampled_from([n.lower(), n.upper(), n.swapcase(), " " + n, n + "\n"])),
        )
    )
    return model, value


@harness.pbt_settings_large
@given(case=_overclock_case())
def test_overclock_predicate_matches_reference(
    validate_tasks, render_expression, render_when, render_text, case
) -> None:
    model, value = case
    inputs = {"raspi_config_overclock_settings": value}
    if model is not _UNDEFINED:
        inputs["raspi_config__pi_model"] = model
    results = run_assert(validate_tasks[TASK_OVERCLOCK], render_expression, render_when, render_text, inputs)

    passed, message = results[TASK_OVERCLOCK]
    ref_model = None if model is _UNDEFINED else model
    assert passed is ref_overclock(ref_model, value), f"model={ref_model!r} value={value!r}"
    if not passed:
        assert "raspi_config_overclock_settings" in message
        assert _shows_value(message, value), message
        assert ("unknown" if model is _UNDEFINED else str(model)) in message
        assert json.dumps(ref_overclock_accepted(ref_model)) in message, message


@pytest.mark.parametrize(
    ("model", "value", "ok"),
    [
        (1, "Turbo", True),
        (1, "Modest", True),
        (2, "High", True),
        (2, "Turbo", False),
        (2, "Modest", False),
        (2, "None", True),
        (4, "None", True),
        (4, "Turbo", True),  # gated off: any known profile name passes
        (4, "turbo", False),
        (1, None, False),
    ],
)
def test_overclock_examples(validate_tasks, render_expression, render_when, render_text, model, value, ok) -> None:
    inputs = {"raspi_config_overclock_settings": value, "raspi_config__pi_model": model}
    results = run_assert(validate_tasks[TASK_OVERCLOCK], render_expression, render_when, render_text, inputs)
    assert results[TASK_OVERCLOCK][0] is ok


# --------------------------------------------------------------------------
# Removed boot behavior values (Requirement 10.6)
# --------------------------------------------------------------------------


@harness.pbt_settings
@given(
    value=_values(
        st.sampled_from(REMOVED_BOOT_VALUES),
        strategies.enum_values("raspi_config_boot_behavior", ENUMS["raspi_config_boot_behavior"]),
    )
)
def test_removed_boot_behavior_values_name_the_autologin_variables(
    validate_tasks, render_expression, render_when, render_text, value
) -> None:
    inputs = {"raspi_config_boot_behavior": value}
    removed = run_assert(validate_tasks[TASK_REMOVED], render_expression, render_when, render_text, inputs)
    passed, message = removed[TASK_REMOVED]

    is_removed = isinstance(value, str) and value in REMOVED_BOOT_VALUES
    assert passed is not is_removed, f"raspi_config_boot_behavior={value!r}"
    if is_removed:
        assert value in message
        assert "raspi_config_boot_behavior" in message
        for name in AUTOLOGIN_VARS:
            assert name in message
        # The generic enumeration check rejects the value as well.
        enum = run_assert(validate_tasks[TASK_ENUM], render_expression, render_when, render_text, inputs)
        assert enum["raspi_config_boot_behavior"][0] is False


def test_removed_values_come_before_the_enumeration(parsed_role) -> None:
    names = [t.name for t in parsed_role.by_file(VALIDATE_FILE)]
    assert names.index(TASK_REMOVED) < names.index(TASK_ENUM)
