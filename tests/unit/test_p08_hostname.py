"""Property 8: Hostname validation.

For any string, ``raspi_config__valid_hostname`` is true if and only if the
string has 1 to 63 characters, contains only ASCII letters, digits, and hyphens,
and neither starts nor ends with a hyphen.

The expression from ``vars/main.yml`` and the matching assert task in
``tasks/validate.yml`` are rendered with ansible-core's Templar and compared
with an independent oracle.

**Validates: Requirements 9.11**
"""

from __future__ import annotations

import json
import string

import pytest
from hypothesis import example, given, strategies as st

import harness
import strategies as strat

ASSERT_TASK = "Assert that raspi_config_hostname is a valid hostname"

_ALLOWED = frozenset(string.ascii_letters + string.digits + "-")


def is_valid_hostname(value: str) -> bool:
    """Oracle: RFC 1123 label, written without regular expressions."""
    return (
        1 <= len(value) <= 63
        and all(c in _ALLOWED for c in value)
        and not value.startswith("-")
        and not value.endswith("-")
    )


# The harness marks every variable as a trusted template, so a generated value
# containing Jinja delimiters would be templated instead of validated. Such
# values are never valid hostnames; leaving them out keeps the test about the
# validation logic.
def _no_jinja(value: str) -> bool:
    return not any(d in value for d in ("{{", "{%", "{#"))


hostname_inputs = st.one_of(
    strat.hostnames(),
    # Non-ASCII alphanumerics that str.isalnum() accepts.
    st.text(alphabet="aZ9-éß٣Ⅻ２", min_size=1, max_size=8),
).filter(_no_jinja)


@pytest.fixture(scope="module")
def hostname_assert(parsed_role):
    by_name = {t.name: t for t in parsed_role.by_file("validate.yml")}
    assert ASSERT_TASK in by_name, f"tasks/validate.yml has no task named {ASSERT_TASK!r}"
    task = by_name[ASSERT_TASK]
    assert task.short_module == "assert", task.label()
    return task


def _as_bool(rendered) -> bool:
    if isinstance(rendered, bool):
        return rendered
    text = str(rendered).strip()
    assert text in ("True", "False"), f"expression rendered to non-boolean {rendered!r}"
    return text == "True"


@given(hostname=hostname_inputs)
@example(hostname="raspberrypi")
@example(hostname="a")
@example(hostname="a" * 63)
@example(hostname="a" * 64)
@example(hostname="")
@example(hostname="-a")
@example(hostname="a-")
@example(hostname="a.b")
@example(hostname="a_b")
@example(hostname="host\n")
@example(hostname="hóst")
@example(hostname="１２３")
def test_valid_hostname_expression_matches_oracle(render_expression, hostname):
    rendered = render_expression("raspi_config__valid_hostname", raspi_config_hostname=hostname)
    assert _as_bool(rendered) is is_valid_hostname(hostname), (hostname, rendered)


@given(hostname=hostname_inputs)
@example(hostname="")
@example(hostname="-")
@example(hostname="ok-host")
def test_hostname_assert_matches_oracle(make_templar, hostname_assert, hostname):
    templar = make_templar(raspi_config_hostname=hostname)
    passed = harness.render_when(templar, hostname_assert.args["that"])
    assert passed is is_valid_hostname(hostname), hostname
    if not passed:
        message = harness.render_text(templar, hostname_assert.args["fail_msg"])
        assert json.dumps(hostname) in message or hostname in message, message
