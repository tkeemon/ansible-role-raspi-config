"""Property 9: Wireless LAN validation.

For any Unicode SSID and passphrase, the SSID byte-count expression equals
``len(ssid.encode('utf-8'))``. The SSID check fails if and only if the SSID is
not ``""`` and has more than 32 bytes. The passphrase check fails if and only if
the passphrase is not ``""`` and has fewer than 8 or more than 63 characters.
The country check fails if and only if the SSID is not ``""`` and
``raspi_config_wifi_country`` is ``""``. No rendered failure message contains
the passphrase.

The predicates in ``vars/main.yml`` are rendered through the Wireless LAN tasks
of ``tasks/validate.yml`` (assert ``that`` lists, the ``no_log`` ``set_fact``
that stores the passphrase check, and the ``fail_msg`` templates) with
ansible-core's Templar, and compared with independent oracles.

**Validates: Requirements 9.2, 9.3, 9.10**
"""
# Feature: raspi-config-role-completion, Property 9: Wireless LAN validation
from __future__ import annotations

import re

import pytest
from hypothesis import example, given, strategies as st

import harness
import strategies as strat

SSID_PREDICATE = "raspi_config__valid_wifi_ssid"
PSK_PREDICATE = "raspi_config__valid_wifi_password"
PSK_CHECKED = "raspi_config__checked_wifi_password"
COUNTRY_PREDICATE = "raspi_config__valid_wifi_country_for_ssid"
BYTE_LENGTH = "raspi_config__wifi_ssid_byte_length"

#: Names whose use in a template means the task handles the passphrase (9.2).
SECRET_NAMES = ("raspi_config_wifi_password", PSK_PREDICATE)


# The harness marks every variable as a trusted template, so a generated value
# containing Jinja delimiters would be templated instead of validated (as it
# would be in a play). Leaving them out keeps the test about the validation logic.
def _no_jinja(value: str) -> bool:
    return not any(d in value for d in ("{{", "{%", "{#"))


ssid_inputs = strat.ssids().filter(_no_jinja)
psk_inputs = strat.psks().filter(_no_jinja)
country_inputs = st.one_of(st.just(""), st.sampled_from(["GB", "US", "DE"]), st.text(max_size=3)).filter(_no_jinja)


# --------------------------------------------------------------------------
# Oracles
# --------------------------------------------------------------------------
def ssid_ok(ssid: str) -> bool:
    return ssid == "" or len(ssid.encode("utf-8")) <= 32


def psk_ok(psk: str) -> bool:
    return psk == "" or 8 <= len(psk) <= 63


def country_ok(ssid: str, country: str) -> bool:
    return ssid == "" or country != ""


# --------------------------------------------------------------------------
# Tasks under test
# --------------------------------------------------------------------------
def _find_one(tasks, module: str, needle: str):
    found = [t for t in tasks if t.short_module == module and re.search(rf"\b{needle}\b", t.text)]
    assert len(found) == 1, f"expected one {module} task in tasks/validate.yml using {needle}, found {len(found)}"
    return found[0]


@pytest.fixture(scope="module")
def wlan_tasks(parsed_role):
    tasks = parsed_role.by_file("validate.yml")
    return {
        "ssid": _find_one(tasks, "assert", SSID_PREDICATE),
        "psk_fact": _find_one(tasks, "set_fact", PSK_PREDICATE),
        "psk": _find_one(tasks, "assert", PSK_CHECKED),
        "country": _find_one(tasks, "assert", COUNTRY_PREDICATE),
    }


def _as_bool(rendered) -> bool:
    if isinstance(rendered, bool):
        return rendered
    text = str(rendered).strip()
    assert text in ("True", "False"), f"expression rendered to non-boolean {rendered!r}"
    return text == "True"


def _inputs(ssid: str, psk: str, country: str) -> dict:
    return {
        "raspi_config_wifi_ssid": ssid,
        "raspi_config_wifi_password": psk,
        "raspi_config_wifi_country": country,
    }


def _run_checks(tasks, make_templar, render_when, inputs: dict) -> dict:
    """Evaluate the four Wireless LAN tasks in order, like the play does."""
    fact_task = tasks["psk_fact"]
    fact_value = fact_task.args[PSK_CHECKED]
    checked = _as_bool(harness.render(make_templar(inputs), fact_value))
    inputs = {**inputs, PSK_CHECKED: checked}
    return {
        "inputs": inputs,
        "ssid": render_when(tasks["ssid"].args["that"], inputs),
        "psk": render_when(tasks["psk"].args["that"], inputs),
        "country": render_when(tasks["country"].args["that"], inputs),
    }


# --------------------------------------------------------------------------
# Byte count and pass/fail decisions (9.3, 9.10)
# --------------------------------------------------------------------------
@harness.pbt_settings_large
@given(ssid=ssid_inputs)
@example(ssid="")
@example(ssid="a" * 32)
@example(ssid="a" * 33)
@example(ssid="é" * 16)
@example(ssid="é" * 17)
@example(ssid="😀" * 8)
@example(ssid="%41/ +?&=~._-")
def test_ssid_byte_length_matches_utf8(render_expression, ssid) -> None:
    rendered = render_expression(BYTE_LENGTH, raspi_config_wifi_ssid=ssid)
    assert int(str(rendered).strip()) == len(ssid.encode("utf-8"))


@harness.pbt_settings_large
@given(ssid=ssid_inputs, psk=psk_inputs, country=country_inputs)
@example(ssid="a" * 33, psk="", country="GB")
@example(ssid="", psk="1234567", country="")
@example(ssid="", psk="12345678", country="")
@example(ssid="", psk="x" * 63, country="")
@example(ssid="", psk="x" * 64, country="")
@example(ssid="home", psk="12345678", country="")
@example(ssid="home", psk="12345678", country="GB")
def test_wlan_checks_fail_exactly_when_rules_are_broken(
    wlan_tasks, make_templar, render_when, ssid, psk, country
) -> None:
    result = _run_checks(wlan_tasks, make_templar, render_when, _inputs(ssid, psk, country))
    assert result["ssid"] == ssid_ok(ssid)
    assert result["psk"] == psk_ok(psk)
    assert result["country"] == country_ok(ssid, country)


# --------------------------------------------------------------------------
# Messages name the variable and rule, never the passphrase (9.2, 9.3, 9.10)
# --------------------------------------------------------------------------
EXPECTED_WORDS = {
    "ssid": ("raspi_config_wifi_ssid", "32 bytes"),
    "psk": ("raspi_config_wifi_password", "8 to 63 characters"),
    "country": ("raspi_config_wifi_country", "WLAN country is required"),
}


@harness.pbt_settings_large
@given(ssid=ssid_inputs, psk=psk_inputs, other_psk=psk_inputs, country=country_inputs)
@example(ssid="a" * 40, psk="hunter2hunter2", other_psk="", country="")
def test_failure_messages_name_the_rule_and_hide_the_passphrase(
    wlan_tasks, make_templar, render_text, ssid, psk, other_psk, country
) -> None:
    inputs = _inputs(ssid, psk, country)
    other = _inputs(ssid, other_psk, country)
    checked = {PSK_CHECKED: psk_ok(psk)}
    for key, (variable, rule) in EXPECTED_WORDS.items():
        template = wlan_tasks[key].args["fail_msg"]
        message = render_text(template, {**inputs, **checked})
        assert variable in message, f"{key} message does not name {variable}: {message!r}"
        assert rule in message, f"{key} message does not state the rule {rule!r}: {message!r}"
        # The message does not depend on the passphrase at all ...
        assert message == render_text(template, {**other, **checked})
        # ... so it can only contain the passphrase if the fixed text does.
        # A one-character passphrase (e.g. "0" in "value has 0 bytes.") can occur
        # in the value-independent text by chance; the equality check above
        # already proves it is hidden.
        other_message = render_text(template, {**_inputs(ssid, "", country), **checked})
        if len(psk) > 1 and psk not in str(template) and psk not in other_message:
            assert psk not in message


# --------------------------------------------------------------------------
# no_log on every task that handles the passphrase (9.2)
# --------------------------------------------------------------------------
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_EXPR_KEYS = ("when", "changed_when", "failed_when", "until", "loop", "with_items")


def _expressions(task) -> list[str]:
    """Template code of a task: Jinja blocks in any string, plus bare expressions."""
    exprs = _JINJA.findall(task.text)
    for key in _EXPR_KEYS:
        exprs.extend(str(v) for v in harness.flatten(task.raw.get(key)))
    if task.short_module == "assert" and isinstance(task.args, dict):
        exprs.extend(str(v) for v in harness.flatten(task.args.get("that")))
    return exprs


def _handles_secret(task) -> bool:
    return any(re.search(rf"\b{name}\b", e) for e in _expressions(task) for name in SECRET_NAMES)


def test_tasks_handling_the_passphrase_use_no_log(parsed_role) -> None:
    handling = [t for t in parsed_role.tasks if _handles_secret(t)]
    assert handling, "no task handles raspi_config_wifi_password"
    missing = [t.label() for t in handling if t.no_log is not True]
    assert not missing, f"tasks that handle the passphrase without no_log: true: {missing}"


def test_passphrase_assert_does_not_touch_the_value(wlan_tasks) -> None:
    # A no_log task hides its fail_msg, so the assert that reports the failure
    # must work from the stored boolean only.
    assert not _handles_secret(wlan_tasks["psk"])
    assert wlan_tasks["psk_fact"].no_log is True
