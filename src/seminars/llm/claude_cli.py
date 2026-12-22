"""The ``claude-cli`` backend: Claude Code in print mode, paid by the Claude subscription.

The command line was verified with the Claude Code version recorded in
config/llm.yaml; any other version is checked before it gets page text (see
"Which client is used"). The command, with the prompt on standard input::

    claude -p --model <model> \\
      --tools "" --strict-mcp-config --disallowedTools "mcp__*" \\
      --setting-sources "" --disable-slash-commands \\
      --permission-prompts none --no-session-persistence \\
      --max-budget-usd <limit> \\
      --output-format json --json-schema '<schema>' \\
      --system-prompt '<system prompt>'

What each part is for:

* ``--tools ""`` switches every built-in tool off. It does not cover MCP
  tools, hence ``--strict-mcp-config`` (no MCP configuration is loaded) and
  ``--disallowedTools "mcp__*"``.
* ``--setting-sources ""`` reads no user, project or local settings and
  ``--disable-slash-commands`` loads no skills or commands, so nothing on
  the machine can add tools, hooks or instructions.
* ``--permission-prompts none`` denies whatever would ask for a permission.
* ``--no-session-persistence`` writes no transcript of page text to disk.
* ``--max-budget-usd`` and the timeout of the child process bound a request;
  there is no ``--max-turns``. For the same reason ``max_tokens``
  of a request cannot be passed on.
* ``--bare`` must not be used: bare mode does not read
  ``CLAUDE_CODE_OAUTH_TOKEN``.
* The schema and the system prompt are arguments; both are written by this
  project. The user prompt, which holds page text, is never an argument.

Which client is used
--------------------

CI installs the newest Claude Code that has been public for 3 days as
``claude``, because the version of the client decides which model an alias
such as ``opus`` means, and the recorded version as ``claude-verified``. The
delay is the time to withdraw a release that was tampered with; the check
below cannot find one. What the flags above switch off can change
between versions, so before the first request of a run the backend asks
``claude`` for its version:

* It is the recorded version: it is used as it is.
* It is any other version, or none can be found out: the backend sends the
  probe request (``seminars.llm.probe``), which holds no page text, with the
  same flags and reads the start event of the client, which it can print
  again with new values. The client is used only when every start event
  lists no tool but ``StructuredOutput``, which returns the answer, and no
  MCP server, slash command or skill, and when the probe is answered. A
  list that is missing counts as a failure.
* The check fails: ``claude-verified`` is used for the rest of the run, with
  a warning, if it is there and is the recorded version. The warning is
  also added to the error when that version fails. Without that version the
  request fails like any other and the chain moves on. Page text never
  reaches a client that failed the check.

The check shows that no tool is on, not that nothing else changed. What it
used is added to the usage of the first answer.

The child runs in an empty temporary working directory, removed after the
call, with an environment that holds exactly these variables
(``CHILD_ENV_NAMES``) and nothing else of this process:

* PATH, HOME, LANG, LC_ALL and TMPDIR as this process has them, the
  general variables of every child (``seminars.llm.cli`` says why each);
* CLAUDE_CODE_OAUTH_TOKEN, the login: the subscription token, stripped.
  It is the only credential the client gets;
* CLAUDE_CONFIG_DIR, a new empty temporary directory, removed after the
  call, so the client neither reads nor changes the configuration in the
  home directory and leaves nothing behind;
* DISABLE_AUTOUPDATER=1 and CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1,
  set here, not passed on: the client does not update itself and sends
  nothing on the side.

ANTHROPIC_API_KEY in particular never reaches the client: with it the
client would bill the API instead of the subscription. ``--version`` runs
with the general variables and the two set here, without a login. The
chain only builds this backend with a token. Built without one (a local
test), the client uses the login it finds itself: then a CLAUDE_CONFIG_DIR
of this process, where that login is, is passed on instead of a temporary
one.

The answer is the JSON object on standard output. It counts only when
``is_error`` is false, ``subtype`` is ``success`` and ``structured_output``
is present; the latter is validated like every answer.
"""

from __future__ import annotations

import json
import logging
import math
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel

from seminars.contracts import (
    LLMInvalidOutputError,
    LLMNetworkError,
    LLMProviderError,
    LLMTimeoutError,
)
from seminars.llm.base import Completion, ProviderBase
from seminars.llm.cli import (
    PASSED_THROUGH,
    CliRequest,
    CliResult,
    CliRunner,
    CliStartError,
    CliTimeoutError,
    child_environment,
    installed_version,
    run_cli,
)
from seminars.llm.failures import (
    failure_for_status,
    failure_for_text,
    is_model_problem,
    provider_failure,
)
from seminars.llm.probe import PROBE_SYSTEM, PROBE_USER, ProbeAnswer
from seminars.llm.schema import parse_answer, strict_json_schema

logger: Final = logging.getLogger(__name__)

PROVIDER_ID: Final = "claude-cli"
EXECUTABLE: Final = "claude"
VERIFIED_EXECUTABLE: Final = "claude-verified"
"""The command CI links to the version recorded in config/llm.yaml, the fallback."""
TOKEN_ENV: Final = "CLAUDE_CODE_OAUTH_TOKEN"
CONFIG_DIR_ENV: Final = "CLAUDE_CONFIG_DIR"

MAX_BUDGET_USD: Final = "1.00"
"""Upper bound of one request in dollars as the CLI counts them; a runaway stop, not a price."""

QUIET_ENV: Final[dict[str, str]] = {
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}
"""Keeps a request from updating the client or sending telemetry on the side."""

CHILD_ENV_NAMES: Final = frozenset({*PASSED_THROUGH, TOKEN_ENV, CONFIG_DIR_ENV, *QUIET_ENV})
"""Every variable a claude child can get; the module docstring says why each one."""

MODEL_FALLBACK_WARNING: Final = (
    "the configured model is not available to this login; the CLI default is used"
)

ANSWER_TOOL: Final = "StructuredOutput"
"""The one tool a request has: the client uses it to return the answer to ``--json-schema``."""

_MUST_BE_EMPTY: Final = ("mcp_servers", "slash_commands", "skills")
"""Lists of a start event, next to ``tools``, that the flags have to leave empty."""

_LIMIT_SUBTYPES: Final = frozenset(
    {"error_max_budget_usd", "error_max_turns", "error_max_structured_output_retries"}
)


class _ModelUnavailableError(Exception):
    """The CLI refused the requested model."""


@dataclass(frozen=True)
class _Client:
    """The command that serves the requests of this run, and a note when it is the fallback."""

    executable: str
    note: str | None = None


def claude_argv(
    executable: str,
    *,
    model: str | None,
    system: str,
    schema: Mapping[str, Any],
    events: bool = False,
) -> tuple[str, ...]:
    """The command line of one request; see the module docstring for every flag.

    With ``events`` the client prints every event as a line of JSON, the one
    of its start included, in place of the result alone. Nothing else differs.
    """
    selection = ("--model", model) if model else ()
    output = ("stream-json", "--verbose") if events else ("json",)
    return (
        executable,
        "-p",
        *selection,
        "--tools",
        "",
        "--strict-mcp-config",
        "--disallowedTools",
        "mcp__*",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--permission-prompts",
        "none",
        "--no-session-persistence",
        "--max-budget-usd",
        MAX_BUDGET_USD,
        "--output-format",
        *output,
        "--json-schema",
        json.dumps(schema, separators=(",", ":")),
        "--system-prompt",
        system,
    )


def _result_object(stdout: str) -> dict[str, Any] | None:
    """The result the CLI printed: the whole output, or its last line that is a JSON object."""
    candidates = [stdout, *reversed(stdout.splitlines())]
    for candidate in candidates:
        try:
            document = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(document, dict):
            return document
    return None


def _events(stdout: str) -> list[dict[str, Any]]:
    """The events a client printed with ``events``: its lines that are JSON objects."""
    events: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        try:
            document = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(document, dict):
            events.append(document)
    return events


def switched_on(start: Mapping[str, Any]) -> list[str]:
    """What a start event of a client lists although the flags switch it off.

    Empty when the client has no tool but ``ANSWER_TOOL`` and no MCP server,
    slash command or skill. A list that is missing or is no list is named as
    well: then nobody can tell. Only numbers are given: this goes into an
    error, which holds no text of the client.
    """
    found: list[str] = []
    for name in ("tools", *_MUST_BE_EMPTY):
        listed = start.get(name)
        if not isinstance(listed, list):
            found.append(f"no list of {name}")
            continue
        extra = [item for item in listed if name != "tools" or item != ANSWER_TOOL]
        if extra:
            found.append(f"{len(extra)} {name} on")
    return found


def _count(value: object) -> int:
    """A token count as reported, 0 for anything that is not a non-negative integer."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _cost(value: object) -> float:
    """A cost in dollars as reported, 0 for anything that is not a finite, non-negative number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value) if math.isfinite(value) and value >= 0 else 0.0


def _usage(document: Mapping[str, Any]) -> tuple[int, int, float]:
    """Input tokens (cached ones included), output tokens and cost of a result."""
    usage = document.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    tokens_in = sum(
        _count(usage.get(name))
        for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return tokens_in, _count(usage.get("output_tokens")), _cost(document.get("total_cost_usd"))


class ClaudeCliProvider(ProviderBase):
    """``Provider`` over the Claude Code CLI; see the module docstring.

    ``token`` is the value of ``CLAUDE_CODE_OAUTH_TOKEN`` or ``None`` to use
    the login of the client itself. ``env`` is the environment of this
    process, from which only the general variables are passed on.
    ``verified_version`` is the version recorded in config/llm.yaml; any
    other installed version is checked before the first request, and with
    ``None`` every version is.
    """

    def __init__(
        self,
        *,
        model: str | None,
        token: str | None,
        timeout: float,
        env: Mapping[str, str],
        verified_version: str | None = None,
        runner: CliRunner = run_cli,
        executable: str = EXECUTABLE,
    ) -> None:
        self._model = model or None
        self._token = (token or "").strip() or None
        self._timeout = timeout
        self._env = dict(env)
        self._verified_version = verified_version
        self._runner = runner
        self._executable = executable
        self._lock = threading.Lock()
        self._client: _Client | None = None
        self._check_usage = (0, 0, 0.0)
        self._use_default_model = False

    @property
    def name(self) -> str:
        return PROVIDER_ID

    @property
    def model(self) -> str | None:
        return self._model

    def _child_env(self, scratch: Path | None) -> dict[str, str]:
        """The environment of a child; see the module docstring for every variable.

        ``scratch`` is the temporary directory of a request, ``None`` for
        ``--version``, which needs no login.
        """
        extra = dict(QUIET_ENV)
        if scratch is None:
            return child_environment(self._env, extra)
        if self._token is not None:
            config_dir = scratch / "config"
            config_dir.mkdir()
            extra[TOKEN_ENV] = self._token
            extra[CONFIG_DIR_ENV] = str(config_dir)
        elif self._env.get(CONFIG_DIR_ENV):
            extra[CONFIG_DIR_ENV] = self._env[CONFIG_DIR_ENV]
        return child_environment(self._env, extra)

    def _installed(self, executable: str) -> str | None:
        """The version of ``executable``; ``None`` when it cannot be found out."""
        with tempfile.TemporaryDirectory(prefix="seminars-claude-") as work:
            return installed_version(self._runner, executable, self._child_env(None), Path(work))

    def _ready(self) -> _Client:
        """The client of this run, chosen once; see "Which client is used" in the module."""
        with self._lock:
            if self._client is None:
                self._client = self._choose()
            return self._client

    def _choose(self) -> _Client:
        """``claude`` when it is the recorded version or passes the check, else the fallback.

        Raises the ``LLMProviderError`` of the check when there is no fallback.
        """
        verified = self._verified_version
        found = self._installed(self._executable)
        if found is not None and found == verified:
            return _Client(self._executable)
        try:
            self._check(self._executable)
        except LLMProviderError as error:
            if verified is None or self._installed(VERIFIED_EXECUTABLE) != verified:
                raise
            self._use_default_model = False
            reason = str(error).removeprefix(f"{self.name}: ")
            note = (
                f"Claude Code {found or 'of unknown version'} did not pass the check: {reason}; "
                f"the verified version {verified} is used"
            )
            logger.warning("%s", note)
            return _Client(VERIFIED_EXECUTABLE, note)
        logger.info("Claude Code %s passed the check", found or "of unknown version")
        return _Client(self._executable)

    def _check(self, executable: str) -> None:
        """Send the probe request and require that the client started without any tool.

        Raises an ``LLMProviderError`` when something is on, when the client
        does not say what is on, and when the probe is not answered. What is
        on comes first: it says more about the version than a failed request.
        """
        schema = strict_json_schema(ProbeAnswer)

        def probe() -> dict[str, Any]:
            model = self._requested_model()
            result = self._run(executable, PROBE_SYSTEM, PROBE_USER, schema, events=True)
            events = _events(result.stdout)
            starts = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
            problems = dict.fromkeys(found for start in starts for found in switched_on(start))
            if problems:
                raise provider_failure(LLMProviderError, self.name, "; ".join(problems))
            answers = [json.dumps(e) for e in events if e.get("type") == "result"]
            answer = CliResult(result.returncode, "".join(answers[-1:]), result.stderr)
            document = self._structured(answer, model=model)
            if not starts:
                detail = "the client did not say which tools are on"
                raise provider_failure(LLMProviderError, self.name, detail)
            return document

        try:
            document = self._with_model_fallback(probe)
            parse_answer(document["structured_output"], ProbeAnswer, provider=self.name)
        except LLMInvalidOutputError:
            detail = "the probe got no valid answer"
            raise provider_failure(LLMProviderError, self.name, detail) from None
        self._check_usage = _usage(document)

    def _failure(self, text: str, status: object, returncode: int) -> LLMProviderError:
        detail = f"exit status {returncode}"
        if isinstance(status, int) and not isinstance(status, bool):
            return provider_failure(failure_for_status(status, text), self.name, f"HTTP {status}")
        return provider_failure(failure_for_text(text) or LLMProviderError, self.name, detail)

    def _structured(self, result: CliResult, *, model: str | None) -> dict[str, Any]:
        """The result object of a successful run; the matching error for any other outcome."""
        document = _result_object(result.stdout)
        if document is None:
            if result.returncode == 0:
                raise LLMInvalidOutputError("the CLI printed no result object", provider=self.name)
            raise self._failure(result.stderr, None, result.returncode)
        if document.get("is_error") or document.get("subtype") != "success":
            if document.get("subtype") in _LIMIT_SUBTYPES:
                raise LLMInvalidOutputError(
                    "the request hit the budget, turn or retry limit of the CLI",
                    provider=self.name,
                )
            if document.get("stop_reason") == "refusal":
                raise LLMInvalidOutputError("the model declined the request", provider=self.name)
            text = f"{document.get('result', '')}\n{result.stderr}"
            if model is not None and is_model_problem(text):
                raise _ModelUnavailableError
            raise self._failure(text, document.get("api_error_status"), result.returncode)
        if document.get("structured_output") is None:
            raise LLMInvalidOutputError("the result has no structured output", provider=self.name)
        return document

    def _requested_model(self) -> str | None:
        return None if self._use_default_model else self._model

    def _with_model_fallback(self, attempt: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """``attempt``, once more with the default model when the configured one is refused."""
        try:
            return attempt()
        except _ModelUnavailableError:
            self._use_default_model = True  # for the rest of the run
            return attempt()

    def _run(
        self,
        executable: str,
        system: str,
        user: str,
        schema: Mapping[str, Any],
        *,
        events: bool = False,
    ) -> CliResult:
        """Run ``executable`` once in fresh temporary directories."""
        argv = claude_argv(
            executable, model=self._requested_model(), system=system, schema=schema, events=events
        )
        with tempfile.TemporaryDirectory(prefix="seminars-claude-") as scratch:
            work = Path(scratch) / "work"
            work.mkdir()
            request = CliRequest(
                argv=argv,
                stdin=user,
                env=self._child_env(Path(scratch)),
                cwd=work,
                timeout=self._timeout,
            )
            try:
                return self._runner(request)
            except CliTimeoutError:
                detail = f"{self._timeout:g} s"
                raise provider_failure(LLMTimeoutError, self.name, detail) from None
            except CliStartError:
                detail = "the claude command could not be started"
                raise provider_failure(LLMNetworkError, self.name, detail) from None

    def complete[T: BaseModel](
        self, system: str, user: str, schema: type[T], *, max_tokens: int
    ) -> Completion[T]:
        """One request. ``max_tokens`` cannot be passed to the CLI; see the module docstring."""
        strict = strict_json_schema(schema)
        client = self._ready()

        def ask() -> dict[str, Any]:
            model = self._requested_model()
            return self._structured(self._run(client.executable, system, user, strict), model=model)

        try:
            document = self._with_model_fallback(ask)
        except LLMProviderError as error:
            if client.note is None:
                raise
            reason = str(error).removeprefix(f"{self.name}: ")
            raise type(error)(f"{reason}; {client.note}", provider=self.name) from None
        warnings = [client.note] if client.note else []
        if self._use_default_model:
            warnings.append(MODEL_FALLBACK_WARNING)
        value = parse_answer(document["structured_output"], schema, provider=self.name)
        tokens_in, tokens_out, cost = _usage(document)
        with self._lock:
            check_in, check_out, check_cost = self._check_usage
            self._check_usage = (0, 0, 0.0)
        return Completion(
            value=value,
            input_tokens=tokens_in + check_in,
            output_tokens=tokens_out + check_out,
            cost_usd=cost + check_cost,
            warnings=tuple(warnings),
        )
