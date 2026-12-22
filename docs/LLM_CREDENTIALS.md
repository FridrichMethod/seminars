English | [&#20013;&#25991;](LLM_CREDENTIALS.zh-CN.md)

# LLM credentials

The daily run can use a large language model for two jobs:

* **Field tagging** of the events that the rules cannot decide. The answer is a closed
  vocabulary: the field ids of `config/taxonomy.yaml` and a yes or no for "is this a talk".
* **Reading pages without structure**: sources with `adapter: llm_page` or
  `llm_fallback: true`, whose page gives no feed and no markup to parse. The answer is
  text copied from the page.

Neither job is required. Without any LLM the pipeline runs on its rules and completes
normally. This document says which providers exist, how to set, change and remove their
credentials, how to switch the LLM off, what each route costs, how long each credential
lasts, and how the two command line providers are locked down. Where the LLM fits into a
run is described in [ARCHITECTURE.md](ARCHITECTURE.md).

## Providers

| Provider | Billed to | Credential | Runs | Used for |
|---|---|---|---|---|
| `claude-cli` | Claude subscription (Pro, Max, Team, Enterprise) | secret `CLAUDE_CODE_OAUTH_TOKEN`, made by `claude setup-token` | CI and local | tagging and page reading |
| `codex-cli` | ChatGPT subscription credits | the ChatGPT login of the local codex CLI; no secret | local only, opt-in | tagging only |
| `anthropic` | Anthropic API, per token | secret `ANTHROPIC_API_KEY` | CI and local | tagging and page reading |
| `openai` | OpenAI API (Responses API), per token | secret `OPENAI_API_KEY` | CI and local | tagging and page reading |
| `openai-compat` | the service you choose | secret `LLM_API_KEY`, variables `LLM_BASE_URL` and `LLM_MODEL_OPENAI_COMPAT` | CI and local | tagging and page reading |
| `none` | nothing | nothing | everywhere | rules only |

Models are named in `config/llm.yaml`, never in code. A repository variable
`LLM_MODEL_<PROVIDER>` (for example `LLM_MODEL_CLAUDE_CLI`) overrides one. When a
subscription login may not use the configured model, the CLI provider falls back to the
default model of the CLI and the run report shows a warning.

## The provider chain

The providers are tried in this order:

```
claude-cli -> codex-cli -> anthropic -> openai -> openai-compat -> none
```

* Only a provider whose credential is configured joins the chain. `anthropic` and `openai`
  also need a model, `openai-compat` needs its address and its model.
* `codex-cli` joins only when it is named explicitly, and never inside GitHub Actions. In
  CI the chain is therefore `claude-cli -> anthropic -> openai -> openai-compat -> none`.
* The repository variable `LLM_PROVIDERS` (comma separated) replaces the order or selects
  providers, for example `claude-cli,anthropic`. `none` in the list ends it, so
  `LLM_PROVIDERS=none` switches the LLM off.
* The first provider is probed once per run: the first request of the run is that probe,
  and a run that sends no request at all, because every answer came from the cache, sends
  one small probe request when the run report is made. So an expired credential shows up
  in the health data also on a day without new events. When a provider fails with an
  authentication failure, an exhausted quota, a rate limit, a timeout or a network error,
  it is marked unavailable for the rest of the run and the request goes to the next
  provider. When all of them have failed, the run goes on without a provider: the answers
  stored in `data/llm_cache/` by earlier runs still apply (see "Switching the LLM off"),
  and the rest comes from the rules.
* An answer that does not match the expected format is discarded. That is not a reason to
  switch providers.
* Every failure is recorded in the health data. When the same provider fails twice in a
  row, an `llm-auth` issue for that provider says which secret to replace and which command
  to run; it is closed when the provider works again.

Credentials are read from the environment, stripped of surrounding whitespace, handed only
to the provider that needs them, and never logged, not even a prefix.

## How GitHub Actions passes credentials

* Only `update.yml` receives LLM secrets, and only in two steps: the step of the `fetch`
  job that runs `seminars run`, and the probe step of the `llm-smoke` job, which runs
  `seminars llm-smoke`. `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`
  and `LLM_API_KEY` are passed as environment variables there (empty when a secret does
  not exist). `ci.yml` and `digest.yml` get no LLM secret.
* The jobs that hold LLM secrets cannot write to the repository. The `fetch` job hands
  `data/` on to the `commit` job, which pushes it; that job holds no LLM secret, installs
  nothing and runs no project code, only git.
* Before a step that holds a secret, a step of its own without one installs the locked
  dependencies and builds the project (`uv sync --locked`); the build backend is pinned in
  `pyproject.toml`. Every action of the workflows is pinned to the commit of a release.
* `LLM_PROVIDERS`, `LLM_MODEL_<PROVIDER>` and `LLM_BASE_URL` are repository variables, not
  secrets.
* Claude Code is installed only when `CLAUDE_CODE_OAUTH_TOKEN` exists, in two versions: the
  newest one that has been public for 3 days as `claude` and the one recorded under
  `cli_versions` in `config/llm.yaml` as `claude-verified` (see "Which version is used").
  The jobs that run it hold secrets; the 3 days (`npm install --before`) leave time to find
  and withdraw a release that was tampered with. npm runs no install script
  (`--ignore-scripts`); the workflow links the binary of the platform package
  (`@anthropic-ai/claude-code-linux-x64`) in place of the placeholder that the skipped
  script of the package would replace.
* There is no Codex step in any workflow: Codex is not installed and no Codex login is
  stored as a secret.
* These workflows start only on `schedule` and `workflow_dispatch`, never on pull requests,
  so code from a fork never runs with the secrets. GitHub: "With the exception of
  `GITHUB_TOKEN`, secrets are not passed to the runner when a workflow is triggered from a
  forked repository."

## Setting and changing credentials

Use `scripts/set-llm-credential.sh`. It needs the GitHub CLI (`gh`), logged in with the
right to change the secrets of the repository, and it works on the repository of the
current checkout (or the one given with `--repo OWNER/NAME`).

How the value travels: without `--from-file`, `gh` asks for it and does not show what you
type or paste. With `--from-file PATH` the script removes the line endings of the file and
pipes the rest into `gh secret set` on standard input. The value is never an argument of a
command, never printed and never written anywhere else. A file that the group or others may
read or write is refused (`chmod 600 PATH` fixes that), and so is an empty file.

### claude-cli

1. Create a token: `claude setup-token`. It needs a Pro, Max, Team or Enterprise plan, is
   valid for one year and can only make model requests.
2. Either keep it in a file that only you can read, for example `~/.secrets/claude-token`
   with `chmod 600`, or have it ready to paste.
3. Upload it:

   ```
   scripts/set-llm-credential.sh claude-cli --from-file ~/.secrets/claude-token
   ```

   or, to paste it, `scripts/set-llm-credential.sh claude-cli`.
4. Optionally check it right away: add `--smoke` (see "Checking" below).

After a change of plan, run `claude setup-token` again and then the script again. The code
does not change.

For a local run, export the token in the shell that runs the pipeline:
`CLAUDE_CODE_OAUTH_TOKEN="$(cat ~/.secrets/claude-token)" seminars run`.

### anthropic and openai

```
scripts/set-llm-credential.sh anthropic --from-file ~/.secrets/anthropic-key
scripts/set-llm-credential.sh openai --from-file ~/.secrets/openai-key
```

The model comes from `config/llm.yaml`; `--model NAME` sets `LLM_MODEL_ANTHROPIC` or
`LLM_MODEL_OPENAI` instead.

### openai-compat

Any service with an OpenAI style chat completions endpoint:

```
scripts/set-llm-credential.sh openai-compat --from-file ~/.secrets/llm-key \
  --base-url https://llm.example.org/v1 --model <model>
```

This sets the secret `LLM_API_KEY` and the variables `LLM_BASE_URL` and
`LLM_MODEL_OPENAI_COMPAT`. There is no default model for this provider.

`LLM_BASE_URL` (or `base_url` in `config/llm.yaml`) must be an `https://` address, because
`LLM_API_KEY` goes there with every request. Plain `http://` is accepted only for this
machine, `localhost` or a loopback address such as `127.0.0.1`; any other address is a
configuration error and the run does not start.

### codex-cli (local only)

1. Log in: `codex login` and choose "Sign in with ChatGPT".
2. Check the local state: `scripts/set-llm-credential.sh codex-cli`. It reports whether
   `codex` is installed, whether it is logged in with ChatGPT and whether its version is
   the one recorded in `config/llm.yaml`. It sets no GitHub secret.
3. Enable it for a run, because it is never enabled by itself:

   ```
   LLM_PROVIDERS=claude-cli,codex-cli seminars run
   ```

   or `seminars run --llm codex-cli`. Even then it only tags fields; page reading skips it.

### Removing a secret, choosing the order

* Remove a secret you no longer use: `scripts/set-llm-credential.sh openai --delete`.
* Set the order of the chain: add `--providers claude-cli,anthropic` to any call. Go back
  to the order of `config/llm.yaml` with `gh variable delete LLM_PROVIDERS`.

### Checking

`--smoke` starts the `llm-smoke` mode of `update.yml` after the change, which is the same
as `gh workflow run update.yml -f mode=llm-smoke`. It sends one cheap request to every
configured provider and reports each result; it does not fetch or publish anything. Locally
the same check is `seminars llm-smoke`.

## Switching the LLM off

* In CI: `scripts/set-llm-credential.sh none`, which sets the variable
  `LLM_PROVIDERS=none`. Switch it on again with `gh variable delete LLM_PROVIDERS`, or set
  an order with `--providers`.
* Locally: `seminars run --no-llm`, or `LLM_PROVIDERS=none seminars run`.

Without a provider (no credential, or `LLM_PROVIDERS=none`), nothing new is asked, but the
answers stored in `data/llm_cache/` by earlier runs still apply: an event that an answer
tagged or ruled out as no talk keeps that answer, and a page that was read keeps giving the
talks read from it, as long as its text stays the same. That holds for each page of a
source, and for each piece of a long page, on its own: when one page of a source has
changed, the others still give their talks. A run whose credential is refused gives the same
data, and so does the rest of a run that has used up `max_calls_per_run`. Nothing is added
to the cache then and nothing is removed; a hit only renews the date of its entry, as every
hit does. Every other field tag comes from the rules, and a page (or a piece of one) that
needs reading and has changed yields no events until a provider is back.
`seminars run --no-llm` uses the rules alone and does not read the cache either.

## What it costs

| Route | How it is paid |
|---|---|
| `claude-cli` | Counts against the usage limits of the Claude subscription; there is no bill per request. The CLI reports an equivalent price: about $0.02 for one tagging request with Opus 5.6 (measured on 2026-12-21). |
| `codex-cli` | Uses the credits of the ChatGPT plan. Every request carries about 23k input tokens of fixed overhead (the system prompt and tool definitions of the CLI), dozens of times the size of a `claude-cli` request. |
| `anthropic`, `openai` | Billed per token at the API price of the configured model. The defaults in `config/llm.yaml` cost about $0.10 per million input tokens and $0.50 per million output tokens (price pages, 2026-11). |
| `openai-compat` | Whatever the chosen service charges. |
| `none` | Nothing. |

What keeps the cost down, all set in `config/llm.yaml`:

* `batch_size` (20): events per tagging request, answered as one JSON list. Only events
  with fields from their source share a request, and an answer from such a request that
  does not say what the source says is asked again for its event alone (see "Page text is
  data"). An event the rules cannot place has no fields from its source, so each of those
  is asked alone, in a request of its own: over an empty cache the first run makes about
  one request per open event, up to `max_calls_per_run`, and the next runs ask for the
  rest. After that only new and changed events are asked.
* `max_calls_per_run` (60): requests in one run; the rest is skipped and reported.
* `max_input_chars` (12000): the longest prompt that is sent; a long page is read in
  pieces of this size, at most six pieces per source. An event too long for any request
  and the page text after those six pieces are skipped and reported.
* The cache in `data/llm_cache/`: the key is the SHA-256 of the prompt version, the task and
  the normalized input. Model and provider are not part of it, so a new key, plan or model
  never repeats a request. An entry that has not been used for `cache_ttl_days` (180) is
  removed. A page reading is stored with only the text values that are on the page, so
  whatever else a page makes the model write never reaches the committed cache. Nor does a
  text value in which the secret scan finds a credential-shaped string, even one that the
  page itself shows: it is left out before the answer is stored, and the rest of the talk
  is kept.

The run report lists the requests, the tokens and the result of every provider, and the
cost where the backend reports one, which only `claude-cli` does. `codex-cli` and the API
routes (`anthropic`, `openai`, `openai-compat`) report token counts only, so their cost in
the report is 0; what they cost is on the billing page of the service.

## How long credentials last

* `CLAUDE_CODE_OAUTH_TOKEN`: one year from `claude setup-token`. When it expires or is
  revoked, `claude-cli` fails with an authentication failure, which shows up as an
  `llm-auth` issue after the second failure. Create a new token and run the script again; a reminder
  about eleven months after creating it avoids the gap.
* API keys: until they are revoked. An exhausted balance shows up the same way, as a quota
  failure and an `llm-auth` issue.
* The ChatGPT login of `codex-cli` is renewed by the CLI on the local machine. When it has
  lapsed, run `codex login` again.

## How the two command line providers are locked down

The input is text from web pages, and both CLIs are agents that can use tools. Both are
run the same way:

* the command is a list of arguments and never goes through a shell;
* the prompt with the page text goes to standard input, never into an argument;
* the environment holds only `PATH`, `HOME`, `LANG`, `LC_ALL`, `TMPDIR` and what the
  provider itself needs (see the next section), so no other credential is visible to the
  CLI;
* the working directory is a new, empty temporary directory;
* a timeout (`timeout_seconds`, 120 s) ends the CLI and everything it started;
* only the final JSON on standard output is read, and the answer must match the schema;
* standard error is read only to tell an expired credential from a rate limit and is then
  dropped: it can name the account, so it never reaches a log, a report or an error message.

### What the CLIs get of the environment

The environment of a CLI is an allow-list: of the environment of `seminars run` it gets
only the variables in this table, and only those that are set and not empty. The same
holds for `--version` and `codex login status`.

| Variable | `claude-cli` | `codex-cli` | Why |
|---|---|---|---|
| `PATH` | yes | yes | to find the CLI and whatever it starts |
| `HOME` | yes | yes | the home directory; `codex-cli` finds its login in `~/.codex` there unless `CODEX_HOME` is set |
| `LANG`, `LC_ALL` | yes | yes | the locale, so that the page text and the answer are read and written as UTF-8 |
| `TMPDIR` | yes | yes | the place for temporary files |
| `CLAUDE_CODE_OAUTH_TOKEN` | yes | no | the login of `claude-cli`, and the only credential a CLI gets |
| `CLAUDE_CONFIG_DIR` | yes | no | a new, empty temporary directory, removed after the request: the CLI neither reads nor changes the configuration in the home directory |
| `DISABLE_AUTOUPDATER`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | yes | no | set to 1 by `seminars`, not passed on: no self-update, nothing sent on the side |
| `CODEX_HOME` | no | when set | the directory of the ChatGPT login of `codex-cli` (`auth.json`) |

`--version` of `claude-cli` gets neither the token nor `CLAUDE_CONFIG_DIR`. Everything else
stays out, in particular:

* `GITHUB_TOKEN` and `GH_TOKEN`. The update workflow gives `GITHUB_TOKEN` to `seminars run`
  for the health issues; no CLI ever sees it.
* `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `LLM_API_KEY`, the keys of the API providers.
  With an API key in its environment a CLI would bill the API instead of the subscription.
* What would send a CLI elsewhere or let someone else read its traffic: `ANTHROPIC_BASE_URL`,
  `OPENAI_BASE_URL`, `HTTPS_PROXY` and the other proxy variables (a proxy address can hold
  a password), `SSL_CERT_FILE` and `NODE_EXTRA_CA_CERTS`. A network that needs a proxy or
  its own certificate authority cannot use the CLI providers, just as the HTTP client of
  this project ignores these variables.
* `NODE_OPTIONS`, which can load code into a program that runs on node, and the sockets of
  agents and key rings, such as `SSH_AUTH_SOCK` and `DBUS_SESSION_BUS_ADDRESS`.

The tests start both CLIs, replaced by stand-ins, from an environment that holds all of
these and compare what each child process gets with this table.

### claude-cli: Claude Code

```
claude -p --model <model> \
  --tools "" --strict-mcp-config --disallowedTools "mcp__*" \
  --setting-sources "" --disable-slash-commands \
  --permission-prompts none --no-session-persistence \
  --max-budget-usd 1.00 \
  --output-format json --json-schema '<schema>' \
  --system-prompt '<system prompt>' < prompt
```

* `--tools ""` switches every built-in tool off. It does not cover MCP tools, hence
  `--strict-mcp-config` (no MCP configuration is loaded) and `--disallowedTools "mcp__*"`.
* `--setting-sources ""` reads no user, project or local settings, and
  `--disable-slash-commands` loads no skills or commands.
* `--permission-prompts none` denies anything that would ask for a permission.
* `--no-session-persistence` keeps no transcript of the page text on disk.
* `--max-budget-usd` and the timeout bound one request; there is no `--max-turns`.
* `--bare` is not used: bare mode does not read `CLAUDE_CODE_OAUTH_TOKEN`.
* With a token, `CLAUDE_CONFIG_DIR` points to a temporary directory that is removed after
  the request. `DISABLE_AUTOUPDATER=1` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` keep
  the CLI from updating itself or sending anything on the side.
* An answer counts only when `is_error` is false, `subtype` is `success` and
  `structured_output` is present.

#### Which version is used

The command line was verified with the version recorded in `config/llm.yaml`. CI installs the
newest version that has been public for 3 days as well, because the client decides which model
the alias `opus` means; a new Opus is therefore used about 3 days after the client that knows
it. Before the first request of a run, the backend asks `claude` for its version. If it is not
the recorded one, the client has to pass a check:

* The backend sends the probe request, which holds no page text, with the flags above and
  `--output-format stream-json --verbose`, and reads the start event of the client, which it
  can print again with new values.
* The client passes when every start event lists no tool but `StructuredOutput` (which returns
  the answer) and no MCP server, slash command or skill, and when the probe is answered. A
  list that is missing counts as a failure.
* A client that does not pass never gets page text. `claude-verified` is used for the rest of
  the run if it is the recorded version, and the run report and the log say why. Without it
  the provider has failed, and the chain moves on.

The check shows that no tool is on; it cannot show every other change of a new version. A new
number under `cli_versions` is needed only when the warning stays from run to run, or when
the recorded version is too old for the service. The recorded version is installed whatever
its age, so record one that has been public for at least 3 days.

### codex-cli: Codex CLI 0.167.0

```
codex exec --sandbox read-only --skip-git-repo-check --ephemeral \
  --ignore-user-config --ignore-rules \
  --disable shell_tool --disable unified_exec --disable apps --disable plugins \
  --disable multi_agent --disable image_generation --disable view_image \
  --disable goals --disable sleep_tool --disable memories --disable browser_use \
  --disable computer_use --disable in_app_browser --disable skill_search \
  --disable tool_suggest --disable hooks --disable remote_plugin \
  -c 'web_search="disabled"' \
  --color never --json -C <empty temporary directory> \
  --output-schema <schema.json> -o <answer.json> -m <model> - < prompt
```

* Without the `--disable` flags the model is offered about 26 tools, among them a shell, a
  patch tool, web access, sub-agents, MCP and plugin tools.
* With them it still has `functions.exec` and `functions.wait`,
  `functions.request_user_input` and the `collaboration.*` tools. There is no documented
  switch for "no tools", and the features `code_mode_host` and `collaboration_modes` do not
  remove the rest.
* Each `--disable` flag was left out on its own once and the result checked with
  `codex debug prompt-input` (it renders the tools without a model call, but reads the user
  configuration): with 0.167.0 only `shell_tool`, `view_image` and `sleep_tool` change the
  tools on offer, and `apps` and `plugins` change the instructions; the other twelve change
  nothing today. The whole list is kept on purpose, as defence in depth: a feature that is
  off by default now can be on by default in a later version, and a flag too many costs
  nothing.
* `web_search` has to be switched off explicitly: its default is `"cached"`, and the
  sandbox does not cover web search, apps and MCP. The read-only sandbox applies to shell
  commands, which can read the disk but cannot write or reach the network.
* `--ignore-user-config` skips `config.toml` only. The login is still read from
  `CODEX_HOME`, which is left as it is.
* `--json` prints the events of the run; they are read for token counts, error messages and
  tool calls. The answer is the file written by `-o`.

**Residual risk.** The command runs as you, on your machine, and can read what you can
read, including the login file of the codex CLI (`$CODEX_HOME/auth.json`). A hostile page
could make the model call one of the remaining tools to read a local file. What stands
between that and a leak: the sandbox has no network; the answer must be an enumeration
(field ids, numbers, yes or no), so it has no room to carry text out, and requests with
free text are refused before anything is sent; an answer whose event stream shows any tool
call is discarded; and everything is checked by the secret scan before it is written to
`data/` or `public/`. That is why `codex-cli` only tags fields, never reads pages, and is
never enabled unless you name it.

### Why codex-cli does not run in GitHub Actions

OpenAI's documentation on authenticating Codex in CI says: "The right way to authenticate
automation is with an API key." and "Do not use this workflow for public or open-source
repositories.", for a runner that is "trusted private infrastructure". This project is a
public repository on GitHub's hosted runners, exactly the case it warns against. In
addition:

* the CLI cannot be run without tools, and the remaining tools can read the runner's disk,
  the login file included;
* every request carries about 23k tokens of overhead;
* the ChatGPT account may belong to a managed workspace whose rules do not allow its login
  in public automation;
* the sandbox needs extra set-up on Ubuntu 24.04 runners (unprivileged user namespaces and
  AppArmor);
* the login is refreshed after about eight days and the refresh rotates it, so CI would have
  to write it back into the repository secrets after every run, which needs a long-lived
  token that can rewrite any secret of the repository, and one login could not serve two
  jobs at the same time.

GPT models in CI therefore go through an API key (`openai` or `openai-compat`).

## Page text is data

Whatever the provider, a page cannot steer the result:

* The page text reaches the model between two marker lines that are derived from the text
  itself, so a page cannot spell them, and the system prompt says that the text is data and
  that instructions in it are never followed.
* The answer must validate against its schema. An answer with an extra or mistyped field is
  discarded as a whole; tagging answers can only hold the field ids of the taxonomy.
* One event cannot decide about another. Tagging sends up to `batch_size` events in one
  request, and a model might still follow an instruction in one of them about the others.
  So an event without fields from its source, which is every event whose fields the LLM
  decides, is always asked alone, in a request of its own. And an answer from a request of
  several events is used only when it says what the source says anyway: a talk, with
  exactly the fields of the source. Any other answer (no talk, other fields) is asked again
  for that event alone, and only that answer is used and stored in the cache; when that
  request fails, the event has no answer and the rules decide.
* Every text value of a page reading (title, speaker, affiliation, series, location,
  abstract) must occur in the page text after normalization, or differ from it by a few
  characters at most (`grounding_min_similarity`, 90). What is kept is the text of the page
  itself, never the words of the model, so the model cannot add a single character of its
  own. A day must show up in the text right next to the name of its month, or as a date
  in numbers; hours and minutes only need to occur in the text as numbers, which makes them
  plausible rather than proven. Anything else is dropped.
* The model never writes a URL. Links are numbered markers in the page text, and an answer
  names a marker; only links that are really on the page can come out.
* Before anything is written to `data/` or `public/`, a secret scan looks for API keys,
  OAuth tokens, JWTs and similar strings. A finding stops the run: nothing is committed or
  deployed. The page reader runs the same scan over every text value of an answer before it
  is cached, so a token that a page shows never reaches `data/llm_cache/`; the rest of the
  talk is kept.

**Residual risk of tagging.** A hostile event can still make the model give the other
events of its batch the answer of their source (a talk, with the fields of the source).
Such an answer is used and cached. The events in a batch all have fields from their
source, and the rules place them with those fields, so they keep their fields and stay in
the feeds as if the LLM had not been asked: an event among them that is no talk stays in
the feeds, for as long as its text does not change. No answer about one event can leave
another out of the feeds or take its fields away. And a page can describe its own event
falsely, with or without an LLM.
