# Kowalski 2.5 — expose the configured Claude file tools

## The diagnosed mismatch

The user's new 2.4 diagnostic records `selected_tool_names=["Write"]` and
`advertised_tool_names=["Edit","Read"]`. The backend returned a completed tool
response; the gateway correctly rejected it, forwarded no call, and blocked
further inference until deliberate recovery. The matching 1,311 input-token
counts and 8,192-token context do not indicate a context or memory failure.
The later blocked 422 response is a consequence, not the original error.

The delivered Claude launcher used both `--bare` and
`--tools Read,Edit,Write,Glob`. Anthropic documents bare/simple mode as retaining
Bash, Read and Edit. `--tools` restricts the available set; it does not create
missing tool implementations. That explains why a file-tool-only bare launch
can advertise only Read and Edit, matching the supplied request. We should not
have instructed the model to call Write before checking the actual CLI inventory.

The current configuration on the user's disk has not been uploaded. The supplied
default includes all four file tools; the new diagnostic prints the actual
configured list as well as the installed CLI's advertisement. A deliberately
smaller configured list is never silently expanded.

## Correction, not a new model environment

The launcher now uses **`--safe-mode --restricted`** with the same explicit
`claude.tools` list from **`llmstack_config.json`**. Safe mode disables customizations
while retaining the ordinary built-in tool inventory. The wrapper removes any
inherited `CLAUDE_CODE_SIMPLE` variable so an old shell setting cannot re-enable
bare behavior. The compact system prompt, empty MCP configuration, local gateway,
model selection, tool validation, native server and context limits are unchanged.

Interactive permission mode remains `default`; headless evaluation retains its
explicitly acknowledged `acceptEdits` policy. Neither mode enables Bash, Web tools,
agents or MCP tools through the supplied tool list. `--restricted` retains the
working-directory boundary and disallows permission bypass. Managed organizational
policy can still apply. Safe mode is not an OS sandbox and is not identical to bare
mode's authentication/background behavior; credentials still use the explicit
local token, isolated Claude configuration and existing traffic controls. This
patch is not a complete telemetry audit.

The same launcher is used by interactive Claude and the coding evaluator. No
extra configuration file or hand-edited global Claude setting is introduced.

## 1. Stop and apply

Exit Claude, then stop Kowalski in Terminal A with Ctrl+C. Wait for shutdown.
Keep PLAN.md, any index.html and the current logs. Extract the update ZIP into
Downloads, producing `~/Downloads/Kowalski_Claude_Tools_Fix_2_5/`.

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Claude_Tools_Fix_2_5/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater requires the delivered 2.4 source files, validates hashes, backs up
replacements and refuses unrecognized local edits. Its lifecycle lock refuses an
update during a running session. It never modifies `llmstack_config.json`, model
weights, virtual environments, gateway keys, source workspaces or benchmark data.
It does not install Claude Code or update its version. Version 2.1.293 already
reported by the user meets the retained minimum of 2.1.248.

## 2. Capture the installed Claude CLI's real tool advertisement

Before starting the model, from the repository:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.check_claude_tools --compare-bare
```

This runs the **installed Claude executable**, first with the original bare mode,
then the corrected safe mode. Both retain `--restricted` and the configured tools.
It uses an empty temporary workspace, a separate temporary Claude state directory
and an authenticated, temporary loopback responder. The responder returns one fixed
text answer, never a `tool_use` block, and never forwards to a model server.
No prompt asks Claude to inspect or modify a file. The temporary workspace is
checked for changes. Claude is still third-party executable code and managed policy
can apply; this is not an audit of all network activity by the CLI.

The saved report contains only tool names and input-schema hashes, executable
version, process outcome and diagnostic metadata—not tool arguments or source files.
Synthetic token counters in the fixed response are not saved as performance results.
The real controller's session, gateway key and readiness are untouched.

The **corrected** `after_safe.passed` must be true. For the supplied four-tool
configuration, its `advertised_tools` must contain Read, Edit, Write and Glob.
An additional EndConversation control tool is allowed in this *availability check*
because Claude documents it as a built-in conversation-ending control. No gateway
validation exception is added by this diagnostic.

The old `before_bare` case is expected to show the smaller set; its failure to
include Write is the before-change reproduction, not a new failure of the patch.
The overall result depends on the corrected case only. This comparison checks
headless tool advertisement with the installed CLI, not tool execution or a live
interactive conversation. The actual session's request remains authoritative.

**Stop if `after_safe.passed` is false.** Do not inject a Write schema in the gateway,
rename a Write call to Edit, remove `--restricted`, use `--tools default`, or grant
permission bypass. Inspect `configured_tools`, `missing_tools`, `unexpected_tools`
and `capture_errors`. If the common configuration intentionally contains only
Read/Edit, that limited policy remains intact; a Write workflow requires an
explicitly reviewed change to `claude.tools` in the same common file, while stopped.

Reports are saved under the configured log directory with new timestamped names.
No previous report is overwritten. `--out` selects another new report filename.
`--timeout` bounds each CLI invocation (default 60 seconds). A timeout is a failed
check, not a reason to start a second inference service.

## 3. Start the same configured model normally

In Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_kowalski.bash
```

Wait for READY and the real startup tool-round-trip gate. The controller record
identifies `2.5-toolset`. Then, in Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_claude.bash
```

The launcher prints `Claude launcher 2.5-toolset` and the requested file tools.
Start a fresh conversation, not the previously blocked request. Read PLAN.md,
then ask only for the first milestone. For example:

```text
Read PLAN.md. Implement only its first Static Grid milestone in index.html,
with inline HTML, CSS and JavaScript and no external assets or libraries.
Use the actual file tools advertised in this session. If index.html already
exists, inspect it before changing it. Leave PLAN.md unchanged.
Keep this milestone small and stop after saving it. State that browser
behavior has not been tested by you.
```

Approve only the file changes you intend. Open the result in your browser; no
successful game implementation or browser test is asserted by this patch.

If a future call is rejected, use the existing `show_tool_failure` diagnostic.
The distinction now matters: **Write absent from the advertisement** is a client
capability/configuration problem; **Write present but malformed/wrong arguments**
is a different model/protocol issue. Both remain subject to the gateway's checks.

## Verification performed for this delivery

**332 model-free controller tests passed:** 233 core/token/tool/CLI tests, 73
backend-audit tests and 26 unified lifecycle tests, in disjoint completed runs.
The total includes 33 new toolset/capture tests. They use explicit synthetic CLI
executables and actual local HTTP subprocesses; they are not a real Claude run.
They check safe-mode selection for both backends, preserved restricted scope and
permissions, configured subsets, removal of inherited bare mode, malformed/missing
schemas, extra shell tools, denied local HTTP access, no tool-use responses, and
capture before/after with a synthetic executable.

Eight updater tests verify preservation, idempotence, locks, symlink/traversal
refusal, corrupt payload refusal and rollback. A separate installation check
applies the package to a reconstructed 2.4 tree with custom 8K/2K settings, saved
loader approval and an existing PLAN.md; those artifacts remain unchanged.

**No real Claude CLI, model inference, Metal execution or browser test was run in
this container.** A real CLI was not installed here, and network access to its
package registry was unavailable. The supplied capability capture is the local
verification on the user's installed Claude 2.1.293; no pre-filled Mac result is
included. The old model-only readiness probe never verified Claude's actual Write
availability, which is why this client-side gap survived the earlier tests.

## Primary references checked on 7 October 2026

- [Claude Code headless/bare mode](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode): the limited bare tool inventory.
- [CLI reference](https://code.claude.com/docs/en/cli-reference): safe mode, restricted mode, explicit tools and permission modes.
- [Environment variables](https://code.claude.com/docs/en/env-vars): CLAUDE_CODE_SIMPLE is equivalent to bare mode.
- [Tools reference](https://code.claude.com/docs/en/tools-reference): Write behavior and EndConversation's availability rules.

The concrete failure facts are from the user's posted 2.4 session diagnostic.
No tool name was reconstructed from the older native progress log.
