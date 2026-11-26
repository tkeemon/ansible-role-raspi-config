"""Property 31: Wi-Fi and password inputs are passed safely.

For any SSID and passphrase, including spaces, quotes, ``$``, backslashes, and
non-ASCII characters, the rendered S1 Change_Task ``argv`` contains the SSID and
passphrase as two separate, unmodified list elements. The S1 Check_Task and
verify task receive them only through ``environment`` (``RC_SSID``, ``RC_PSK``);
their shell text does not depend on them. For any inventory host name, user
name, and password, the S3 salt is 16 characters from ``[0-9a-f]``, rendering
the new hash twice with the same inputs gives the same string, the perl check
receives the password and stored hash only through ``environment``, and a
verified password passes the stored hash back unchanged.

The blocks in ``tasks/system.yml`` are rendered with ansible-core's Templar.

**Validates: Requirements 9.1, 9.7**
"""

from __future__ import annotations

import hashlib
import string

import pytest
from hypothesis import example, given, strategies as st
from passlib.hash import sha512_crypt

import harness
import strategies as strat

S1_BLOCK = "S1 Wireless LAN"
S1_CHECK = "Read Wireless LAN state (S1)"
S1_CHANGE = "Set Wireless LAN credentials (S1)"
S1_VERIFY = "Verify Wireless LAN state (S1)"
S3_BLOCK = "S3 Password"
S3_VERIFY = "Verify password against stored hash (S3)"
S3_CHANGE = "Set password (S3)"

_HEX = frozenset(string.hexdigits.lower())


# The harness marks every variable as a trusted template, so a generated value
# containing Jinja delimiters would be templated instead of passed through.
# Sibling tests leave such values out; this test does the same.
def _no_jinja(value: str) -> bool:
    return not any(d in value for d in ("{{", "{%", "{#"))


_META = st.text(alphabet=" \t\n'\"$`\\;|&<>()*?!#~[]{}é€😀", min_size=1, max_size=20)

ssid_inputs = st.one_of(strat.ssids(), _META).filter(lambda s: s != "" and _no_jinja(s))
psk_inputs = st.one_of(strat.psks(), _META).filter(_no_jinja)
# Linux passwords are C strings, so NUL cannot be part of one (passlib rejects it).
password_inputs = st.one_of(st.text(min_size=1, max_size=40), _META).filter(
    lambda s: s != "" and "\x00" not in s and _no_jinja(s)
)
name_inputs = st.text(max_size=20).filter(_no_jinja)
stored_hashes = st.sampled_from(
    [
        "$y$j9T$R0VJ7z6m1aG3wq2t4Zb8c.$Xu7a1b2c3d4e5f6g7h8i9j0kLmNoPqRsTuVwXyZ12345",
        "$6$abcdefgh12345678$" + "x" * 86,
        "!",
        "*",
        "",
    ]
)


@pytest.fixture(scope="module")
def system_tasks(parsed_role):
    return {t.name: t for t in parsed_role.by_file("system.yml")}


@pytest.fixture(scope="module")
def s1_vars(system_tasks):
    block = system_tasks[S1_CHANGE].block
    assert block is not None and block.name == S1_BLOCK
    return dict(block.raw.get("vars") or {})


@pytest.fixture(scope="module")
def s3_vars(system_tasks):
    block = system_tasks[S3_CHANGE].block
    assert block is not None and block.name == S3_BLOCK
    return dict(block.raw.get("vars") or {})


def _shell_text(task) -> str:
    args = task.args
    if isinstance(args, str):
        return args
    return args.get("_raw_params") or args.get("cmd") or args.get("free_form")


# --------------------------------------------------------------------------
# S1 Wireless LAN
# --------------------------------------------------------------------------


@given(ssid=ssid_inputs, psk=psk_inputs)
@example(ssid="my net", psk="pass word")
@example(ssid="\"'$(reboot)`id`", psk="a;b|c&d>e")
@example(ssid="back\\slash", psk="$HOME\\n")
@example(ssid="line\nbreak", psk="tab\there")
@example(ssid="12345678", psk="12345678")
@example(ssid="true", psk="None")
@example(ssid="[1, 2]", psk="{'a': 1}")
@example(ssid=" lead", psk="trail ")
@example(ssid="Café€😀", psk="")
def test_s1_change_argv_passes_values_verbatim(make_templar, system_tasks, s1_vars, ssid, psk):
    task = system_tasks[S1_CHANGE]
    inputs = dict(s1_vars, raspi_config_wifi_ssid=ssid, raspi_config_wifi_password=psk)

    rendered = harness.render(make_templar(inputs, ansible_check_mode=False), task.argv)
    assert isinstance(rendered, list), rendered
    assert all(isinstance(item, str) for item in rendered), rendered
    assert rendered == ["raspi-config", "nonint", "do_wifi_ssid_passphrase", ssid, psk]

    noop = harness.render(make_templar(inputs, ansible_check_mode=True), task.argv)
    assert noop == harness.load_role_vars()["raspi_config__noop_argv"]


@given(ssid=ssid_inputs, psk=psk_inputs)
@example(ssid="\"'$(reboot)`id`", psk="'; rm -rf / #")
@example(ssid="line\nbreak", psk="x\ny")
@example(ssid="12345678", psk="12345678")
@example(ssid="true", psk="")
def test_s1_check_and_verify_use_environment_only(make_templar, system_tasks, s1_vars, ssid, psk):
    inputs = dict(s1_vars, raspi_config_wifi_ssid=ssid, raspi_config_wifi_password=psk)
    templar = make_templar(inputs)
    baseline = make_templar(dict(s1_vars, raspi_config_wifi_ssid="x", raspi_config_wifi_password="y"))

    for name in (S1_CHECK, S1_VERIFY):
        task = system_tasks[name]
        assert task.short_module == "shell", task.label()
        assert task.no_log is True, task.label()
        command = _shell_text(task)
        # The shell text is the same whatever the inputs are, so the values
        # never become part of the script.
        assert harness.render(templar, command) == harness.render(baseline, command), task.label()
        assert "raspi_config_wifi" not in command, task.label()
        assert "raspi_config_wifi" not in str(s1_vars["raspi_config__wifi_check_script"])

        env = harness.render(templar, task.environment)
        assert env == {"RC_SSID": ssid, "RC_PSK": psk}, task.label()
        assert all(isinstance(v, str) for v in env.values()), env


# --------------------------------------------------------------------------
# S3 Password
# --------------------------------------------------------------------------


def _s3_inputs(s3_vars, host, user, password, shadow_hash, verified):
    return dict(
        s3_vars,
        inventory_hostname=host,
        raspi_config__user=user,
        raspi_config_password=password,
        raspi_config__check_password_shadow={
            "rc": 0,
            "stdout": f"{user}:{shadow_hash}:19000:0:99999:7:::\n",
        },
        raspi_config__check_password={"rc": 0 if verified else 1},
    )


@given(host=name_inputs, user=name_inputs.filter(lambda u: ":" not in u), password=password_inputs)
@example(host="testhost", user="pi", password="raspberry")
@example(host="", user="", password="x")
@example(host="h", user="u", password="pa ss'\"$`\\\nword")
def test_s3_salt_and_new_hash_are_stable(make_templar, system_tasks, s3_vars, host, user, password):
    task = system_tasks[S3_CHANGE]
    inputs = _s3_inputs(s3_vars, host, user, password, "$y$old", verified=False)

    salt = harness.render_expression(make_templar(inputs), "raspi_config__password_salt")
    assert isinstance(salt, str) and len(salt) == 16 and set(salt) <= _HEX, salt
    assert salt == hashlib.sha256((host + user).encode("utf-8")).hexdigest()[:16]

    # Each SHA-512 hash takes ansible-core's default 656000 rounds, so the
    # second rendering uses a fresh Templar and the oracle salt: equal results
    # show the hash is stable across runs and uses the expected salt. With
    # libxcrypt, ansible-core feeds the salt to crypt_gensalt as input bytes, so
    # the salt field of the hash is derived from the salt, not equal to it.
    first = harness.render(make_templar(inputs), task.args["password"])
    second = harness.render_expression(
        make_templar(raspi_config_password=password, rc_salt=salt),
        "raspi_config_password | string | password_hash('sha512', rc_salt)",
    )
    assert isinstance(first, str) and first.startswith("$6$"), first
    assert first == second
    assert sha512_crypt.identify(first)


@given(user=name_inputs.filter(lambda u: ":" not in u), password=password_inputs, shadow_hash=stored_hashes)
@example(user="pi", password="'; echo pwned #", shadow_hash="$6$abcdefgh12345678$" + "x" * 86)
def test_s3_check_uses_environment_and_keeps_verified_hash(
    make_templar, system_tasks, s3_vars, user, password, shadow_hash
):
    verify = system_tasks[S3_VERIFY]
    assert verify.no_log is True, verify.label()
    inputs = _s3_inputs(s3_vars, "testhost", user, password, shadow_hash, verified=True)
    templar = make_templar(inputs)

    argv = harness.render_argv(templar, verify)
    baseline = harness.render_argv(
        make_templar(_s3_inputs(s3_vars, "testhost", "u", "p", "h", verified=True)), verify
    )
    assert argv == baseline, argv
    assert argv[:2] == ["perl", "-e"], argv
    assert "raspi_config_password" not in str(verify.argv)

    env = harness.render(templar, verify.environment)
    assert env == {"RC_PW": password, "RC_HASH": shadow_hash}, env

    change = system_tasks[S3_CHANGE]
    assert change.no_log is True, change.label()
    kept = harness.render(templar, change.args["password"])
    assert kept == shadow_hash, kept
