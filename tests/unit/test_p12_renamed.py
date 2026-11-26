"""Property 12: Renamed variables always fail.

For any value of any type, including ``""``, ``null`` and ``false``, defining
``raspi_config_enable_serial_port`` or ``raspi_config_enable_wayland`` makes the
renamed-variable assertion fail. The message names that variable and every
replacement listed in ``raspi_config__renamed_variables``.

The test drives the assert task of ``tasks/validate.yml``: it renders the task
``loop`` (the ``raspi_config__valid_renamed`` predicates of ``vars/main.yml``),
evaluates ``that`` for each item with Ansible's conditional semantics, and
renders ``fail_msg``, all through ansible-core's ``Templar`` over
``defaults/main.yml`` < ``vars/main.yml`` < the generated play variables.

**Validates: Requirements 5.7**
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import strategies

VALIDATE_FILE = "validate.yml"
TASK_RENAMED = "Assert that no renamed variable is defined"

RENAMED: dict[str, list[str]] = {
    entry["name"]: [str(r) for r in entry["replacements"]]
    for entry in harness.load_role_vars().get("raspi_config__renamed_variables") or []
}
EXPECTED = {
    "raspi_config_enable_serial_port": ["raspi_config_enable_serial_console", "raspi_config_enable_serial_hardware"],
    "raspi_config_enable_wayland": ["raspi_config_desktop_backend"],
}


def _templatable(value: Any) -> bool:
    """Ansible templates every play variable, so a value holding a Jinja delimiter
    is a template, not data. Such values are outside the property's input space."""
    if isinstance(value, str):
        return not any(d in value for d in ("{{", "{%", "{#"))
    if isinstance(value, list):
        return all(_templatable(v) for v in value)
    return True


_VALUES = st.one_of(strategies.yaml_values(), st.sampled_from(["", None, False])).filter(_templatable)
#: A non-empty subset of the renamed variables, each with an arbitrary value.
_DEFINED = st.dictionaries(st.sampled_from(sorted(EXPECTED)), _VALUES, min_size=1, max_size=len(EXPECTED))


def _names(message: str, name: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", message) is not None


@pytest.fixture(scope="module")
def renamed_task(parsed_role):
    tasks = parsed_role.by_file(VALIDATE_FILE)
    matching = [t for t in tasks if t.name == TASK_RENAMED]
    assert len(matching) == 1, f"tasks/validate.yml must hold one task named {TASK_RENAMED!r}"
    assert matching[0].short_module == "assert"
    return matching[0]


def run_assert(task, render_expression, render_when, render_text, inputs: dict) -> dict[str, tuple[bool, str]]:
    """``{loop key: (passed, fail_msg)}``; ``fail_msg`` is rendered only on failure."""
    loop = str(task.raw["loop"]).strip().removeprefix("{{").removesuffix("}}").strip()
    results: dict[str, tuple[bool, str]] = {}
    for item in render_expression(loop, inputs):
        scope = {**inputs, "item": item}
        passed = render_when(task.args["that"], scope)
        results[item["key"]] = (passed, "" if passed else render_text(task.args["fail_msg"], scope))
    return results


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------


def test_renamed_list_matches_the_requirements() -> None:
    assert RENAMED == EXPECTED


def test_renamed_assert_is_the_first_validation_task(parsed_role, renamed_task) -> None:
    assert parsed_role.by_file(VALIDATE_FILE)[0] is renamed_task


# --------------------------------------------------------------------------
# Property 12
# --------------------------------------------------------------------------


@given(defined=_DEFINED)
def test_defined_renamed_variables_always_fail(
    renamed_task, render_expression, render_when, render_text, defined
) -> None:
    results = run_assert(renamed_task, render_expression, render_when, render_text, defined)
    assert set(results) == set(EXPECTED)
    for name, replacements in EXPECTED.items():
        passed, message = results[name]
        if name in defined:
            assert not passed, f"{name}={defined[name]!r} passed validation"
            assert _names(message, name), message
            for replacement in replacements:
                assert _names(message, replacement), message
        else:
            assert passed, f"{name} failed although it is not defined: {message}"


def test_nothing_fails_when_no_renamed_variable_is_defined(
    renamed_task, render_expression, render_when, render_text
) -> None:
    results = run_assert(renamed_task, render_expression, render_when, render_text, {})
    assert all(passed for passed, _ in results.values()), results
