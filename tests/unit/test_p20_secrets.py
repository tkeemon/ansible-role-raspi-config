"""Property 20: Secrets stay hidden.

For all tasks whose text references ``raspi_config_wifi_password``,
``raspi_config_password``, or any proxy Role_Variable, ``no_log`` is ``true``.
For all generated passphrases and passwords, no rendered ``argv``,
``fail_msg``, or ``msg`` outside a ``no_log`` task contains the value.

How the test finds "tasks that handle a secret":

* The secret Role_Variables are the Wi-Fi passphrase, the user password and
  the five proxy variables.
* Names derived from them are secret too: entries of ``vars/main.yml`` and of
  block or task ``vars`` whose templates use a secret name (transitively), and
  the registered result of any task that handles a secret or reads the shadow
  table. A registered result may still be used for ``.rc``, ``.changed``,
  ``.failed``, ``.skipped`` and ``is <test>``, which never carry the value.
* A ``set_fact`` that stores only booleans computed from a secret (the
  validation pattern of ``tasks/validate.yml``) does not make its fact secret.
  The test checks that those facts render to booleans for every generated
  secret.
* In the ``rescue`` and ``always`` sections of a block that handles a secret,
  ``ansible_failed_result`` and ``ansible_failed_task`` count as secret (except
  ``ansible_failed_task.name`` and ``.rc``).

Only template code is searched (Jinja blocks and bare expressions such as
``when`` and ``assert`` ``that``), so a message that names a variable in plain
text is not a reference. Every task of ``tasks/`` (including ``validate.yml``
and the ``rescue`` tasks) and of ``handlers/main.yml`` is scanned.

The rendering properties use the value-independence technique of
``test_p09_wlan_validation.py``: a message is rendered with two independent
generated secret sets and must come out the same, and the generated value must
not appear in it unless the fixed reference rendering or the template text
already contains it by chance (short values such as ``0``).

**Validates: Requirements 9.2, 16.3**
"""
# Feature: raspi-config-role-completion, Property 20: Secrets stay hidden
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

import pytest
from hypothesis import example, given, strategies as st

import harness
import strategies as strat
import taskparser

WIFI_PASSWORD = "raspi_config_wifi_password"
USER_PASSWORD = "raspi_config_password"
PROXY_VARIABLES = (
    "raspi_config_http_proxy",
    "raspi_config_https_proxy",
    "raspi_config_ftp_proxy",
    "raspi_config_rsync_proxy",
    "raspi_config_no_proxy",
)
SECRET_VARIABLES = (WIFI_PASSWORD, USER_PASSWORD) + PROXY_VARIABLES

#: Attributes of a registered result (or of ``ansible_failed_task``) that never
#: carry a secret value.
SAFE_ATTRIBUTES = ("rc", "changed", "failed", "skipped", "name")
FAILURE_NAMES = ("ansible_failed_result", "ansible_failed_task")
MESSAGE_KEYS = ("msg", "fail_msg", "success_msg")
MESSAGE_MODULES = ("assert", "fail", "debug")

#: Fixed reference secrets: one set that passes validation, one that fails it.
VALID_REFERENCE = {
    WIFI_PASSWORD: "reference-passphrase",
    USER_PASSWORD: "reference-password",
    **{name: "http://reference.invalid:3128" for name in PROXY_VARIABLES},
}
INVALID_REFERENCE = {
    WIFI_PASSWORD: "short",
    USER_PASSWORD: "x",
    **{name: "has space" for name in PROXY_VARIABLES},
}

#: Context for rendering tasks outside a play.
BASE_CONTEXT = {
    "raspi_config__user": "pi",
    "raspi_config_user": "pi",
    "raspi_config__pi_model": 4,
}


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------
# The harness marks every variable as a trusted template, so a generated value
# containing Jinja delimiters would be templated instead of passed on.
def _no_jinja(value: str) -> bool:
    return not any(d in value for d in ("{{", "{%", "{#"))


def _secret(strategy: st.SearchStrategy) -> st.SearchStrategy:
    # "" is the Unmanaged_Value, not a secret; replace it instead of filtering
    # it out, so the many "" branches of the shared strategies do not starve
    # the generator.
    return strategy.map(lambda v: v or "unmanaged-replacement").filter(_no_jinja)


secret_sets = st.fixed_dictionaries(
    {
        WIFI_PASSWORD: _secret(strat.psks()),
        USER_PASSWORD: _secret(st.text(min_size=1, max_size=40)),
        **{name: _secret(strat.proxy_values()) for name in PROXY_VARIABLES},
    }
)


# --------------------------------------------------------------------------
# Finding template code and references
# --------------------------------------------------------------------------
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_EXPR_KEYS = ("when", "changed_when", "failed_when", "until")


def _jinja_in(value: Any) -> list[str]:
    out: list[str] = []
    for text in harness.flatten(value):
        out.extend(_JINJA.findall(str(text)))
    return out


def _expressions(task: taskparser.ParsedTask) -> list[str]:
    """Template code a task evaluates: Jinja in any string of the task, bare
    conditionals, ``assert`` ``that``, and an environment inherited from a block."""
    exprs = _jinja_in(task.raw)
    for key in _EXPR_KEYS:
        exprs.extend(str(v) for v in harness.flatten(task.raw.get(key)))
    if task.short_module == "assert" and isinstance(task.args, dict):
        exprs.extend(str(v) for v in harness.flatten(task.args.get("that")))
    if "environment" not in task.raw and task.environment is not None:
        exprs.extend(_jinja_in(task.environment))
    return exprs


def _value_pattern(name: str) -> re.Pattern:
    return re.compile(rf"\b{re.escape(name)}\b")


def _result_pattern(name: str) -> re.Pattern:
    """Use of a registered result other than its safe attributes or a test."""
    safe = "|".join(SAFE_ATTRIBUTES)
    return re.compile(rf"\b{re.escape(name)}\b(?!\s*\.\s*(?:{safe})\b)(?!\s+is\s)")


def _references(exprs: Iterable[str], values: Iterable[str], results: Iterable[str]) -> list[str]:
    exprs = list(exprs)
    found = []
    for name in values:
        if any(_value_pattern(name).search(e) for e in exprs):
            found.append(name)
    for name in results:
        if any(_result_pattern(name).search(e) for e in exprs):
            found.append(name)
    return found


def _rendered_is_boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, str):
        return value.strip() in ("True", "False")
    if isinstance(value, dict):
        return all(_rendered_is_boolean(v) for v in value.values())
    return False


# --------------------------------------------------------------------------
# Role model
# --------------------------------------------------------------------------
def block_body(block: taskparser.ParsedBlock) -> list[taskparser.ParsedTask]:
    """Tasks of a block outside its own ``rescue`` and ``always`` sections."""
    return [t for t in block.tasks if not (t.block is block and t.section in ("rescue", "always"))]


def block_handlers(block: taskparser.ParsedBlock) -> list[taskparser.ParsedTask]:
    """Tasks of a block's own ``rescue`` and ``always`` sections."""
    return [t for t in block.tasks if t.block is block and t.section in ("rescue", "always")]


class SecretModel:
    """Secret names of the role and the tasks that handle them."""

    def __init__(self, parsed_role: taskparser.ParsedRole, role_vars: dict, make_templar):
        handlers, _ = taskparser.parse_task_file(harness.ROLE_ROOT / "handlers" / "main.yml")
        self.tasks: list[taskparser.ParsedTask] = list(parsed_role.tasks) + list(handlers)
        self.blocks = list(parsed_role.blocks)
        self.values: set[str] = set(SECRET_VARIABLES)
        self.results: set[str] = set()
        #: set_fact facts computed from a secret that store booleans only.
        self.declassified: dict[str, tuple[taskparser.ParsedTask, str]] = {}
        self._make_templar = make_templar
        self._secret_blocks: Optional[list[taskparser.ParsedBlock]] = None

        # Definitions that may carry a secret: vars/main.yml, block vars, task vars.
        definitions: dict[str, list[str]] = {}
        for name, value in role_vars.items():
            definitions.setdefault(str(name), []).extend(_jinja_in(value))
        for block in self.blocks:
            for name, value in (block.raw.get("vars") or {}).items():
                definitions.setdefault(str(name), []).extend(_jinja_in(value))
        for task in self.tasks:
            for name, value in (task.raw.get("vars") or {}).items():
                definitions.setdefault(str(name), []).extend(_jinja_in(value))

        # Fixpoint: derived variables, registered results, set_fact facts.
        changed = True
        while changed:
            changed = False
            for name, exprs in definitions.items():
                if name not in self.values and _references(exprs, self.values, self.results):
                    self.values.add(name)
                    changed = True
            for task in self.tasks:
                if not self._own_handles(task):
                    continue
                if task.register and task.register not in self.results:
                    self.results.add(str(task.register))
                    changed = True
                if task.short_module == "set_fact" and isinstance(task.args, dict):
                    for fact, value in task.args.items():
                        if fact in self.values or fact in self.declassified or fact == "cacheable":
                            continue
                        if self._stores_booleans(value):
                            self.declassified[fact] = (task, fact)
                        else:
                            self.values.add(str(fact))
                            changed = True
            for task in self.tasks:
                if task.register and task.register not in self.results and self._reads_shadow(task):
                    self.results.add(str(task.register))
                    changed = True

        self.handling = [t for t in self.tasks if self.handles(t)]

    # -- classification ----------------------------------------------------
    @staticmethod
    def _reads_shadow(task: taskparser.ParsedTask) -> bool:
        argv = task.argv
        if isinstance(argv, list):
            return "shadow" in [str(a) for a in argv]
        return task.short_module == "getent" and isinstance(task.args, dict) and \
            str(task.args.get("database")) == "shadow"

    def _stores_booleans(self, value: Any) -> bool:
        for reference in (VALID_REFERENCE, INVALID_REFERENCE):
            try:
                rendered = harness.render(self._make_templar({**BASE_CONTEXT, **reference}), value)
            except Exception:
                return False
            if not _rendered_is_boolean(rendered):
                return False
        return True

    def _own_handles(self, task: taskparser.ParsedTask) -> bool:
        return bool(_references(_expressions(task), self.values, self.results))

    def secret_blocks(self) -> list[taskparser.ParsedBlock]:
        """Blocks with a ``rescue`` or ``always`` whose ``block`` section handles a secret."""
        if self._secret_blocks is None:
            self._secret_blocks = [
                block for block in self.blocks
                if (block.raw.get("rescue") or block.raw.get("always"))
                and any(self._own_handles(t) for t in block_body(block))
            ]
        return self._secret_blocks

    def _in_secret_failure_handler(self, task: taskparser.ParsedTask) -> bool:
        if task.block is None or task.section not in ("rescue", "always"):
            return False
        return task.block in self.secret_blocks()

    def references(self, task: taskparser.ParsedTask) -> list[str]:
        results = set(self.results)
        if self._in_secret_failure_handler(task):
            results |= set(FAILURE_NAMES)
        return _references(_expressions(task), self.values, results)

    def handles(self, task: taskparser.ParsedTask) -> bool:
        return bool(self.references(task))


@pytest.fixture(scope="module")
def model(parsed_role, role_vars, make_templar) -> SecretModel:
    return SecretModel(parsed_role, role_vars, make_templar)


# --------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------
def _render(make_templar, value: Any, variables: dict) -> Any:
    return harness.render(make_templar({**BASE_CONTEXT, **variables}), value)


def _text(value: Any) -> str:
    return " ".join(str(v) for v in harness.flatten(value))


def _assert_hidden(secrets: dict, rendered: str, template: Any, reference: str, where: str) -> None:
    """``rendered`` contains no secret, unless the fixed template text or the
    reference rendering already contains that string by chance."""
    template_text = _text(template)
    for name, value in secrets.items():
        if len(value) <= 1 or value.isspace() or value in template_text or value in reference:
            continue
        assert value not in rendered, f"{where} shows the value of {name} ({value!r}): {rendered!r}"


def _messages(task: taskparser.ParsedTask) -> dict[str, Any]:
    if not isinstance(task.args, dict):
        return {}
    return {k: task.args[k] for k in MESSAGE_KEYS if k in task.args}


def _replay_facts(make_templar, tasks, variables: dict) -> dict:
    """Apply the ``set_fact`` tasks of a file in order (skipping those that need
    host data), like the play does."""
    facts = dict(variables)
    for task in tasks:
        if task.short_module != "set_fact" or not isinstance(task.args, dict):
            continue
        for fact, value in task.args.items():
            if fact == "cacheable":
                continue
            try:
                facts[fact] = _render(make_templar, value, facts)
            except Exception:
                pass
    return facts


def _render_message_task(make_templar, task, facts: dict) -> list[tuple[str, Any, str]]:
    """Render the messages (and loop labels/items) of a task.

    Returns ``(where, template, rendered)`` tuples. Raises when the task needs
    data the test does not provide.
    """
    out = []
    if "loop" in task.raw:
        items = _render(make_templar, task.raw["loop"], facts)
        label = (task.raw.get("loop_control") or {}).get("label")
        for index, item in enumerate(items):
            scoped = {**facts, "item": item}
            if label is not None:
                out.append((f"loop label {index}", label, str(_render(make_templar, label, scoped))))
            else:
                out.append((f"loop item {index}", "", _text(item)))
            for key, template in _messages(task).items():
                out.append((f"{key} for item {index}", template,
                            str(_render(make_templar, template, scoped))))
    else:
        for key, template in _messages(task).items():
            out.append((key, template, str(_render(make_templar, template, facts))))
    return out


# --------------------------------------------------------------------------
# no_log on every task that handles a secret (9.2, 16.3)
# --------------------------------------------------------------------------
def test_secret_variables_are_found(model) -> None:
    # Sanity: the scan sees the secret Options and the validation tasks.
    files = {t.file for t in model.handling}
    assert "system.yml" in files, "no S1/S3 task in tasks/system.yml handles a secret"
    assert "validate.yml" in files, "no task in tasks/validate.yml handles a secret"
    assert "raspi_config__valid_wifi_password" in model.values
    assert "raspi_config__valid_proxy" in model.values


def test_tasks_handling_secrets_use_no_log(model) -> None:
    missing = [
        f"{t.label()} uses {', '.join(model.references(t))}"
        for t in model.handling
        if t.no_log is not True
    ]
    assert not missing, "tasks that handle a secret without no_log: true:\n" + "\n".join(missing)


def test_debug_tasks_never_print_secrets(model) -> None:
    leaking = [
        f"{t.label()} uses {', '.join(model.references(t))}"
        for t in model.tasks
        if t.short_module == "debug" and model.handles(t)
    ]
    assert not leaking, "debug tasks that print a secret:\n" + "\n".join(leaking)


def test_rescue_of_secret_options_is_visible_and_reads_no_output(model) -> None:
    # The rescue message of a secret Option stays visible (no_log would replace
    # it) and therefore must not read the failed result or the secret.
    blocks = model.secret_blocks()
    assert blocks, "no block with a rescue handles a secret"
    for block in blocks:
        for task in block_handlers(block):
            assert not model.handles(task), (
                f"{task.label()} reads {', '.join(model.references(task))} in the rescue of a "
                "secret Option"
            )


# --------------------------------------------------------------------------
# Declassified validation facts hold booleans only (9.2, 16.3)
# --------------------------------------------------------------------------
@harness.pbt_settings
@given(secrets=secret_sets)
def test_validation_facts_store_only_booleans(model, make_templar, secrets) -> None:
    assert model.declassified, "no set_fact stores a validation result of a secret"
    for fact, (task, key) in model.declassified.items():
        rendered = _render(make_templar, task.args[key], secrets)
        assert _rendered_is_boolean(rendered), f"{task.label()} stores {fact} = {rendered!r}"
        _assert_hidden(secrets, _text(rendered), task.args[key], "True False", f"fact {fact}")


# --------------------------------------------------------------------------
# Validation messages do not depend on the secrets (9.2, 9.10, 16.3, 16.9)
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def validation_targets(parsed_role, make_templar) -> tuple[list, dict]:
    """Message tasks of validate.yml (outside no_log) that render with the
    reference secrets, with the reference renderings used as vocabulary."""
    tasks = parsed_role.by_file("validate.yml")
    targets = []
    vocabulary: dict[int, str] = {}
    for task in tasks:
        if task.short_module not in MESSAGE_MODULES or task.no_log is True or not _messages(task):
            continue
        texts = []
        try:
            for reference in (VALID_REFERENCE, INVALID_REFERENCE):
                facts = _replay_facts(make_templar, tasks, reference)
                texts.extend(r for _, _, r in _render_message_task(make_templar, task, facts))
        except Exception:
            continue
        targets.append(task)
        vocabulary[task.index] = " ".join(texts)
    names = " ".join(str(t.name) for t in targets)
    assert WIFI_PASSWORD in names, "the passphrase assert of validate.yml does not render"
    assert "proxy" in names, "the proxy assert of validate.yml does not render"
    return targets, vocabulary


@harness.pbt_settings_large
@given(secrets=secret_sets, other=secret_sets)
@example(
    secrets={**VALID_REFERENCE, WIFI_PASSWORD: "hunter2hunter2", USER_PASSWORD: "s3cr3t pw"},
    other=INVALID_REFERENCE,
)
def test_validation_messages_hide_secrets(parsed_role, validation_targets, make_templar, secrets, other) -> None:
    tasks = parsed_role.by_file("validate.yml")
    targets, vocabulary = validation_targets
    facts = _replay_facts(make_templar, tasks, secrets)
    other_facts = _replay_facts(make_templar, tasks, other)
    for task in targets:
        rendered = _render_message_task(make_templar, task, facts)
        for where, template, text in rendered:
            _assert_hidden(secrets, text, template, vocabulary[task.index], f"{task.label()} {where}")
        # Messages and labels render the same with independent secrets.
        others = {w: t for w, _, t in _render_message_task(make_templar, task, other_facts)}
        for where, _, text in rendered:
            if where.startswith("loop item"):
                continue  # items carry the booleans, checked for absence above
            assert text == others.get(where), f"{task.label()} {where} depends on a secret value"


# --------------------------------------------------------------------------
# Rescue messages of the secret Options (9.2, 16.3)
# --------------------------------------------------------------------------
def _failure_context(block: taskparser.ParsedBlock, failed: taskparser.ParsedTask,
                     secrets: dict, rc: int) -> dict:
    """Variables a rescue sees after ``failed`` failed: every registered result
    of the block and the failed result carry the secrets."""
    payload = ":".join(secrets.values())
    result = {
        "rc": rc,
        "stdout": f"pi:{payload}:19000:0:99999:7:::",
        "stderr": payload,
        "stdout_lines": [payload],
        "msg": payload,
        "cmd": list(secrets.values()),
        "changed": False,
        "failed": True,
    }
    context = dict(secrets)
    context.update(block.raw.get("vars") or {})
    for task in block.tasks:
        if task.register:
            context[str(task.register)] = dict(result)
    context["ansible_failed_task"] = {"name": failed.name, "action": failed.module}
    context["ansible_failed_result"] = dict(result)
    return context


@pytest.fixture(scope="module")
def rescue_targets(model) -> list[tuple]:
    out = []
    for block in model.secret_blocks():
        failing = block_body(block)
        for task in block_handlers(block):
            if task.no_log is True or not _messages(task):
                continue
            out.append((block, task, failing))
    assert out, "no visible rescue message for a secret Option"
    return out


@harness.pbt_settings
@given(secrets=secret_sets, other=secret_sets, rc=st.sampled_from([0, 1, 2, 4]))
@example(
    secrets={**VALID_REFERENCE, WIFI_PASSWORD: "hunter2hunter2", USER_PASSWORD: "s3cr3t pw"},
    other=INVALID_REFERENCE,
    rc=2,
)
def test_rescue_messages_hide_secrets(rescue_targets, make_templar, secrets, other, rc) -> None:
    for block, task, failing in rescue_targets:
        for failed in failing:
            for key, template in _messages(task).items():
                where = f"{task.label()} {key} after '{failed.name}' failed (rc={rc})"
                message = str(_render(make_templar, template, _failure_context(block, failed, secrets, rc)))
                reference = str(_render(make_templar, template,
                                        _failure_context(block, failed, VALID_REFERENCE, rc)))
                _assert_hidden(secrets, message, template, reference, where)
                other_message = str(_render(make_templar, template,
                                            _failure_context(block, failed, other, rc)))
                assert message == other_message, f"{where} depends on a secret value"


# --------------------------------------------------------------------------
# argv of tasks without no_log, and debug messages (9.2, 16.3)
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def visible_targets(model, make_templar) -> list[tuple]:
    """argv of tasks without no_log and debug messages that render outside a
    play with the reference secrets. Others need host data; the static tests
    above cover them."""
    out = []
    for task in model.tasks:
        fields: dict[str, Any] = {}
        if task.no_log is not True and task.argv is not None:
            fields["argv"] = task.argv
        if task.short_module == "debug":
            fields.update(_messages(task))
        for key, template in fields.items():
            try:
                reference = _text(_render(make_templar, template, VALID_REFERENCE))
            except Exception:
                continue
            out.append((task, key, template, reference))
    assert out, "no argv or debug message renders outside a play"
    return out


@harness.pbt_settings
@given(secrets=secret_sets, other=secret_sets)
def test_visible_argv_and_debug_hide_secrets(visible_targets, make_templar, secrets, other) -> None:
    for task, key, template, reference in visible_targets:
        try:
            rendered = _text(_render(make_templar, template, secrets))
        except Exception:
            continue  # the template rejects the generated value; nothing is shown
        _assert_hidden(secrets, rendered, template, reference, f"{task.label()} {key}")
        try:
            other_rendered: Optional[str] = _text(_render(make_templar, template, other))
        except Exception:
            other_rendered = None
        if other_rendered is not None:
            assert rendered == other_rendered, f"{task.label()} {key} depends on a secret value"
