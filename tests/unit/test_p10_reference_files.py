"""Property 10: Reference-file validation.

For any generated ``iso3166.tab`` content and code, the WLAN country predicate is
true if and only if some non-comment line starts with the code followed by a tab.
For any generated ``SUPPORTED`` content and locale, the locale predicate is true
if and only if some line's first whitespace-separated field equals the locale.
For any generated ``base.lst`` content and layout code, the keyboard predicate is
true if and only if the code is the first field of a line in the ``! layout``
section; codes in the ``! variant``, ``! model``, and ``! option`` sections do not
match. For any time zone string, the path predicate rejects every value that has
``..`` as a path component. When the reference file is reported absent, each
predicate fails with a message naming the file and the Role_Variable.

The test does not re-implement the role. It runs the tasks of each section of
``tasks/validate.yml`` in order with ansible-core's Templar: a host read
(``slurp``/``stat``) registers a generated result, a ``set_fact`` task adds its
rendered facts, and an ``assert`` task renders its ``that`` list (which reads the
``raspi_config__valid_*`` predicates of ``vars/main.yml``) and, on failure, its
``fail_msg``. The outcome is the first failing assert, as in a real play.

**Validates: Requirements 5.4, 5.5, 5.6, 5.9, 15.6**
"""

from __future__ import annotations

import base64
import json
from typing import Any, Optional

import pytest
from hypothesis import given, strategies as st

import harness
import strategies as strat

try:  # Resolve FQCN plugins (b64decode, vars lookup) outside ansible-playbook.
    from ansible.plugins.loader import init_plugin_loader
except ImportError:  # pragma: no cover - ansible-core releases without the function
    pass
else:
    init_plugin_loader()

VALIDATE_FILE = "validate.yml"
HOST = harness.DEFAULT_CONTEXT["inventory_hostname"]

ISO3166 = "/usr/share/zoneinfo/iso3166.tab"
SUPPORTED = "/usr/share/i18n/SUPPORTED"
BASE_LST = "/usr/share/X11/xkb/rules/base.lst"
ZONEINFO = "/usr/share/zoneinfo/"

#: Task names of each section of tasks/validate.yml, in document order.
SECTIONS: dict[str, list[str]] = {
    "raspi_config_wifi_country": [
        "Read the WLAN country list",
        "Assert that the WLAN country list could be read",
        "Decode the WLAN country list",
        "Assert that raspi_config_wifi_country is a listed country code",
    ],
    "raspi_config_time_zone": [
        "Assert that raspi_config_time_zone has no parent directory component",
        "Check the time zone file",
        "Assert that raspi_config_time_zone names a time zone file",
    ],
    "raspi_config_locale": [
        "Read the supported locales",
        "Assert that the supported locales could be read",
        "Decode the supported locales",
        "Assert that raspi_config_locale is a supported locale",
    ],
    "raspi_config_keyboard_layout": [
        "Read the XKB layout list",
        "Assert that the XKB layout list could be read",
        "Decode the XKB layout list",
        "Assert that raspi_config_keyboard_layout is an installed layout",
    ],
}
#: Reference file read by each slurp section.
FILE_OF = {
    "raspi_config_wifi_country": ISO3166,
    "raspi_config_locale": SUPPORTED,
    "raspi_config_keyboard_layout": BASE_LST,
}
#: Predicate in vars/main.yml behind each section.
PREDICATE_OF = {
    "raspi_config_wifi_country": "raspi_config__valid_wifi_country",
    "raspi_config_locale": "raspi_config__valid_locale",
    "raspi_config_keyboard_layout": "raspi_config__valid_keyboard_layout",
    "raspi_config_time_zone": "raspi_config__valid_time_zone_path",
}

READ_ERRORS = [
    {"failed": True, "msg": "file not found: {path}"},
    {"failed": True, "msg": "file is not readable: {path}"},
    {"failed": True, "msg": "unable to slurp file: {path}"},
]


# --------------------------------------------------------------------------
# Section runner
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sections(parsed_role) -> dict[str, list[Any]]:
    tasks = parsed_role.by_file(VALIDATE_FILE)
    by_name: dict[str, list[Any]] = {}
    for task in tasks:
        by_name.setdefault(task.name, []).append(task)
    result = {}
    for var, names in SECTIONS.items():
        found = []
        for name in names:
            assert len(by_name.get(name, [])) == 1, f"tasks/validate.yml needs exactly one task named {name!r}"
            found.append(by_name[name][0])
        indexes = [t.index for t in found]
        assert indexes == sorted(indexes), f"tasks for {var} are out of order"
        result[var] = found
    return result


def _slurp_ok(content: str) -> dict:
    return {"changed": False, "content": base64.b64encode(content.encode("utf-8")).decode("ascii"), "encoding": "base64"}


def _read_error(index: int, path: str) -> dict:
    err = dict(READ_ERRORS[index])
    err["msg"] = err["msg"].format(path=path)
    return err


def run_section(make_templar, tasks, inputs: dict, host_result: Optional[dict]) -> Optional[tuple[str, str]]:
    """Run one validate.yml section; return ``(task name, fail_msg)`` of the first failing assert.

    ``host_result`` is what the section's ``slurp``/``stat`` task registers when it runs.
    """
    variables = dict(inputs)
    for task in tasks:
        templar = make_templar(variables)
        if not harness.render_when(templar, task.effective_when):
            if task.register:
                variables[task.register] = {"changed": False, "skipped": True, "skip_reason": "Conditional result was False"}
            continue
        module = task.short_module
        if module in ("slurp", "stat"):
            assert task.register, task.label()
            variables[task.register] = host_result
        elif module == "set_fact":
            for key, value in task.args.items():
                variables[key] = harness.render(templar, value)
        elif module == "assert":
            if not harness.render_when(templar, task.args["that"]):
                return task.name, harness.render_text(templar, task.args["fail_msg"])
        else:  # pragma: no cover - the section lists only these modules
            raise AssertionError(f"unexpected module {module} in {task.label()}")
    return None


def _json(value: str) -> list[str]:
    """Forms in which ``to_json`` may print ``value``."""
    return [json.dumps(value), json.dumps(value, ensure_ascii=False)]


# --------------------------------------------------------------------------
# Oracles (the property statements, read off the generated content)
# --------------------------------------------------------------------------


def iso_accepts(content: str, code: str) -> bool:
    is_code = len(code) == 2 and code.isascii() and code.isalpha() and code.isupper()
    return is_code and any(
        not line.startswith("#") and line.startswith(code + "\t") for line in content.split("\n")
    )


def supported_accepts(content: str, locale: str) -> bool:
    return any(line.split()[:1] == [locale] for line in content.split("\n"))


def layout_codes(content: str) -> set[str]:
    codes: set[str] = set()
    section = None
    for line in content.split("\n"):
        if line.startswith("!"):
            section = line[1:].strip()
        elif section == "layout" and line.split():
            codes.add(line.split()[0])
    return codes


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------

_FREE = st.text(max_size=8).filter(bool)


def _candidates(ref: strat.ReferenceFile, extra: list[str]) -> st.SearchStrategy:
    parts = [st.sampled_from(extra), _FREE]
    if ref.members:
        parts.append(st.sampled_from(sorted(ref.members)))
    if ref.lookalikes:
        parts.append(st.sampled_from(sorted(ref.lookalikes)))
    return st.one_of(*parts)


_TZ_SEGMENTS = st.sampled_from(["..", ".", "...", "..x", "x..", "Europe", "London", "America", "Etc", "", " .."])
time_zones = st.one_of(
    st.lists(_TZ_SEGMENTS, min_size=1, max_size=4).map("/".join),
    st.text(alphabet="./abAB", max_size=10),
    st.text(max_size=15),
)

STAT_RESULTS = {
    "regular": {"changed": False, "stat": {"exists": True, "isreg": True, "isdir": False, "islnk": False}},
    "link_to_regular": {"changed": False, "stat": {"exists": True, "isreg": True, "isdir": False, "islnk": False, "lnk_source": "/usr/share/zoneinfo/Etc/UTC"}},
    "directory": {"changed": False, "stat": {"exists": True, "isreg": False, "isdir": True, "islnk": False}},
    "missing": {"changed": False, "stat": {"exists": False}},
    "error": {"changed": False, "failed": True, "msg": "Permission denied"},
}


# --------------------------------------------------------------------------
# WLAN country (Requirements 5.4, 5.9)
# --------------------------------------------------------------------------


@harness.pbt_settings_large
@given(ref=strat.tab_files(), data=st.data())
def test_wifi_country_matches_a_non_comment_row(make_templar, sections, ref, data) -> None:
    code = data.draw(_candidates(ref, ["GB", "gb", "G", "GBR", "#GB", "GB\t", " GB", "É1"]), label="code")
    var = "raspi_config_wifi_country"
    outcome = run_section(make_templar, sections[var], {var: code}, _slurp_ok(ref.content))

    expected = iso_accepts(ref.content, code)
    assert (outcome is None) == expected, outcome
    if code in ref.members:
        assert outcome is None
    if code in ref.lookalikes:
        assert outcome is not None
    if outcome is not None:
        name, message = outcome
        assert name == SECTIONS[var][-1]
        assert var in message
        assert any(form in message for form in _json(code)), message


# --------------------------------------------------------------------------
# Locale (Requirements 5.6, 5.9)
# --------------------------------------------------------------------------


@harness.pbt_settings_large
@given(ref=strat.supported_files(), data=st.data())
def test_locale_matches_the_first_field_of_a_line(make_templar, sections, ref, data) -> None:
    locale = data.draw(
        _candidates(ref, ["en_GB.UTF-8", "en_GB", "UTF-8", "en_GB.UTF-8 ", "en_gb.utf-8", "#"]), label="locale"
    )
    var = "raspi_config_locale"
    outcome = run_section(make_templar, sections[var], {var: locale}, _slurp_ok(ref.content))

    assert (outcome is None) == supported_accepts(ref.content, locale), outcome
    if locale in ref.members:
        assert outcome is None
    if locale in ref.lookalikes:
        assert outcome is not None
    if outcome is not None:
        name, message = outcome
        assert name == SECTIONS[var][-1]
        assert var in message
        assert any(form in message for form in _json(locale)), message


# --------------------------------------------------------------------------
# Keyboard layout (Requirements 15.6, 5.9)
# --------------------------------------------------------------------------


@harness.pbt_settings_large
@given(ref=strat.base_lst(), data=st.data())
def test_keyboard_layout_matches_only_the_layout_section(make_templar, sections, ref, data) -> None:
    layout = data.draw(_candidates(ref, ["gb", "us", "!", "layout", "! layout", "pc105"]), label="layout")
    var = "raspi_config_keyboard_layout"
    outcome = run_section(make_templar, sections[var], {var: layout}, _slurp_ok(ref.content))

    assert layout_codes(ref.content) == set(ref.members)
    assert (outcome is None) == (layout in ref.members), outcome
    if layout in ref.lookalikes:  # codes of the model, variant and option sections
        assert outcome is not None
    if outcome is not None:
        name, message = outcome
        assert name == SECTIONS[var][-1]
        assert any(form in message for form in _json(layout)), message


# --------------------------------------------------------------------------
# Time zone (Requirements 5.5, 5.9)
# --------------------------------------------------------------------------


@harness.pbt_settings_large
@given(tz=time_zones, stat=st.sampled_from(sorted(STAT_RESULTS)))
def test_time_zone_rejects_parent_components_and_needs_a_regular_file(make_templar, sections, tz, stat) -> None:
    var = "raspi_config_time_zone"
    outcome = run_section(make_templar, sections[var], {var: tz}, STAT_RESULTS[stat])
    has_parent = ".." in tz.split("/")

    if tz == "":
        assert outcome is None
    elif has_parent:
        assert outcome is not None
        assert outcome[0] == SECTIONS[var][0]  # rejected before the stat runs
    else:
        assert (outcome is None) == (stat in ("regular", "link_to_regular")), outcome
    if outcome is not None:
        name, message = outcome
        assert var in message
        assert any(form in message for form in _json(tz)), message
        if name == SECTIONS[var][-1]:
            assert ZONEINFO in message
            assert HOST in message


@harness.pbt_settings_large
@given(tz=time_zones)
def test_time_zone_path_predicate(render_expression, tz) -> None:
    rendered = render_expression(PREDICATE_OF["raspi_config_time_zone"], raspi_config_time_zone=tz)
    accepted = rendered is True or str(rendered).strip() == "True"
    assert accepted == (tz == "" or ".." not in tz.split("/"))


# --------------------------------------------------------------------------
# Missing or unreadable reference files (Requirement 5.9)
# --------------------------------------------------------------------------

_VALUES = {
    "raspi_config_wifi_country": st.one_of(st.sampled_from(["GB", "US", "DE"]), _FREE),
    "raspi_config_locale": st.one_of(st.sampled_from(["en_GB.UTF-8", "C.UTF-8"]), _FREE),
    "raspi_config_keyboard_layout": st.one_of(st.sampled_from(["gb", "us"]), _FREE),
}


@harness.pbt_settings
@given(
    var=st.sampled_from(sorted(FILE_OF)),
    error=st.integers(0, len(READ_ERRORS) - 1),
    data=st.data(),
)
def test_unreadable_reference_file_fails_naming_file_and_variable(make_templar, sections, var, error, data) -> None:
    value = data.draw(_VALUES[var], label="value")
    outcome = run_section(make_templar, sections[var], {var: value}, _read_error(error, FILE_OF[var]))

    assert outcome is not None
    name, message = outcome
    assert name == SECTIONS[var][1]  # the read check fails before the predicate runs
    assert FILE_OF[var] in message
    assert var in message
    assert HOST in message


@harness.pbt_settings
@given(var=st.sampled_from(sorted(FILE_OF)), error=st.integers(0, len(READ_ERRORS) - 1))
def test_unmanaged_value_skips_the_reference_file(make_templar, sections, var, error) -> None:
    """With ``""`` the file is never read, so an absent file does not fail the play."""
    assert run_section(make_templar, sections[var], {var: ""}, _read_error(error, FILE_OF[var])) is None


def test_unmanaged_time_zone_skips_the_stat(make_templar, sections) -> None:
    var = "raspi_config_time_zone"
    assert run_section(make_templar, sections[var], {var: ""}, STAT_RESULTS["error"]) is None


@pytest.mark.parametrize("var", sorted(FILE_OF))
def test_predicate_is_false_without_reference_content(render_expression, var) -> None:
    """A predicate never passes a managed value when its file content is undefined."""
    value = {"raspi_config_wifi_country": "GB", "raspi_config_locale": "en_GB.UTF-8",
             "raspi_config_keyboard_layout": "gb"}[var]
    rendered = render_expression(PREDICATE_OF[var], {var: value})
    assert str(rendered).strip() == "False"


def test_host_reads_are_read_only_and_never_fail_on_their_own(sections) -> None:
    for var, tasks in sections.items():
        for task in tasks:
            if task.short_module in ("slurp", "stat"):
                assert task.failed_when is False, task.label()
                assert task.check_mode is False, task.label()
                assert task.register, task.label()
