"""Property 11: Proxy validation hides the value.

For any string, the proxy predicate accepts it if and only if it is ``""``, or it
contains no whitespace character and has at most 2048 characters. No rendered
failure message contains the given value.

The test replays the two proxy tasks of ``tasks/validate.yml``: the ``no_log``
``set_fact`` that stores ``raspi_config__valid_proxy`` (from ``vars/main.yml``)
as booleans, and the ``assert`` that loops over the stored map and reports each
variable that fails. The oracle for "whitespace character" is ``str.isspace``.

**Validates: Requirements 16.9**
"""
from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

import harness
from strategies import proxy_values

VALIDATE_FILE = "validate.yml"
CHECKED_FACT = "raspi_config__checked_proxy"
MAX_LENGTH = 2048
PROXY_VARIABLES = [
    "raspi_config_http_proxy",
    "raspi_config_https_proxy",
    "raspi_config_ftp_proxy",
    "raspi_config_rsync_proxy",
    "raspi_config_no_proxy",
]
#: A valid value used as the reference rendering: a message that does not depend
#: on the value renders the same with this value and with the generated one.
REFERENCE_VALUE = "http://reference.invalid:3128"


def expected_valid(value: str) -> bool:
    if value == "":
        return True
    return len(value) <= MAX_LENGTH and not any(c.isspace() for c in value)


@pytest.fixture(scope="session")
def check_task(parsed_role):
    tasks = [
        t for t in parsed_role.by_file(VALIDATE_FILE)
        if t.short_module == "set_fact" and isinstance(t.args, dict) and CHECKED_FACT in t.args
    ]
    assert len(tasks) == 1, f"expected one set_fact of {CHECKED_FACT} in {VALIDATE_FILE}"
    return tasks[0]


@pytest.fixture(scope="session")
def assert_task(parsed_role):
    tasks = [
        t for t in parsed_role.by_file(VALIDATE_FILE)
        if t.short_module == "assert" and CHECKED_FACT in str(t.raw.get("loop", ""))
    ]
    assert len(tasks) == 1, f"expected one assert looping over {CHECKED_FACT} in {VALIDATE_FILE}"
    return tasks[0]


def run_validation(make_templar, render_when, check_task, assert_task, inputs: dict):
    """Replay the set_fact and the looped assert.

    Returns ``{variable: (passed, fail_msg or None, loop label)}``.
    """
    checked = harness.render(make_templar(inputs), check_task.args[CHECKED_FACT])
    assert isinstance(checked, dict)
    facts = dict(inputs, **{CHECKED_FACT: checked})
    items = harness.render(make_templar(facts), assert_task.raw["loop"])
    label_template = assert_task.raw.get("loop_control", {}).get("label")
    results = {}
    for item in items:
        scoped = dict(facts, item=item)
        passed = render_when(assert_task.args["that"], scoped)
        message = None
        if not passed:
            message = harness.render_text(make_templar(scoped), assert_task.args["fail_msg"])
        label = harness.render_text(make_templar(scoped), label_template) if label_template else None
        results[str(item["key"])] = (passed, message, label)
    return results


@given(variable=st.sampled_from(PROXY_VARIABLES), value=proxy_values())
def test_proxy_predicate_matches_rule_and_hides_value(
    make_templar, render_when, check_task, assert_task, variable: str, value: str
) -> None:
    results = run_validation(make_templar, render_when, check_task, assert_task, {variable: value})
    assert set(results) == set(PROXY_VARIABLES)

    passed, message, label = results[variable]
    assert passed is expected_valid(value), (variable, value)

    # The other schemes keep their default "" and pass.
    for other in PROXY_VARIABLES:
        if other != variable:
            assert results[other][0] is True

    # The loop label is the variable name only.
    if label is not None:
        assert label == variable

    if not passed:
        assert variable in message
        # The message must not depend on the value: it renders the same with a
        # reference value in place of the generated one, so it cannot contain it.
        scoped = {variable: REFERENCE_VALUE, "item": {"key": variable, "value": False}}
        reference_message = harness.render_text(make_templar(scoped), assert_task.args["fail_msg"])
        assert message == reference_message
        if len(value) > 1 and not value.isspace():
            assert value not in message


def test_proxy_tasks_hide_the_value(check_task, assert_task) -> None:
    # The task that reads the values is no_log, so its result never shows them.
    assert check_task.no_log is True
    # The assert only reads the stored booleans and the variable names.
    for variable in PROXY_VARIABLES:
        assert variable not in assert_task.text, f"assert task reads {variable} directly"


@pytest.mark.parametrize(
    "value, valid",
    [
        ("", True),
        ("http://proxy.example:3128", True),
        ("http://proxy example:3128", False),
        ("http://proxy.example:3128\n", False),
        ("\u00a0http://proxy.example:3128", False),
        ("http://" + "a" * (MAX_LENGTH - 7), True),
        ("http://" + "a" * (MAX_LENGTH - 6), False),
    ],
)
def test_proxy_examples(make_templar, render_when, check_task, assert_task, value, valid) -> None:
    results = run_validation(
        make_templar, render_when, check_task, assert_task, {"raspi_config_no_proxy": value}
    )
    assert results["raspi_config_no_proxy"][0] is valid
