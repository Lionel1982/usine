# Connect an application to the factory

This is the short guide promised by `spec-application-contract.md`, section 8. An application (a **project**) is
connected when it exposes an MCP server, the factory configuration says so, and `usine project check` passes.
The server belongs to the application: it lives in the application's repository (for example `mcp/server.py`),
not in the factory. `examples/regnes/` is only a reference implementation and a test fixture.

## 1. Minimum tools (the `common` family)

Every project whose contract sets a `kind` must offer the `common` family (`src/usine/contracts_data/common.toml`):

| Capability | What the tool does | Rules |
|---|---|---|
| `context.rules` | returns the readable rules / description of the application (text or markdown) | read-only |
| `project.info` | returns `{"server": str, "version": str, "root": str, "capabilities": [str]}` | read-only, cheap, **never writes**; default health check and root probe |

Families add to it: `software` adds `project.test` (run the automated tests, on a copy, optionally with overridden
files); `card-game` extends `software` with `game.cards` and `game.simulate`. A new kind of application is a new
`.toml` family file (built-in folder or `<home>/contracts/`), not new code.

Old names are still accepted for one release: `game.rules` satisfies `context.rules`, `game.test` satisfies `project.test`.

## 2. Output format

The MCP adapter (`src/usine/adapters/mcp.py`) turns each tool answer into:

```json
{"content": [...], "text": "<all text parts joined>", "data": <parsed JSON if the text is JSON>}
```

So a tool should answer with MCP `content` parts; when the answer is structured, put **one JSON document** in the text
part so that `data` is filled. `project.info` must be JSON (as text or structured content). Report a failure as an MCP
error (`isError`), with a message that names the cause; it is shown to the user as is.

## 3. Experiments always run on a copy

Tools that test, simulate or try modified files (`project.test`, `game.simulate`, ...) must:

- copy the application folder (or the files they need) to a temporary folder;
- apply the overridden files given as arguments to **that copy only**;
- run there, return the results, and delete the copy.

A tool never writes to the application folder. Changes to the application go through tickets and the normal
delivery path, never through an MCP call.

## 4. Declare it

**The component manifest** (`<home>/components/<name>.toml`) holds the command, the environment (the application
`ROOT`) and the capability -> tool map. Paths are configuration, never code:

```toml
id = "mcp.myapp"
name = "My app (MCP)"
kind = "mcp_server"
[[capabilities]]
name = "context.rules"
[[capabilities]]
name = "project.info"
[[capabilities]]
name = "project.test"
[execution]
adapter = "mcp"
[execution.config]
command = ["python", "C:/work/myapp/mcp/server.py"]
env = { MYAPP_ROOT = "C:/work/myapp" }
tools = { "context.rules" = "get_rules", "project.info" = "info", "project.test" = "run_tests" }
```

**The project block** (`<home>/usine.toml`):

```toml
[[projects]]
id = "myapp"
name = "My app"
root = "C:/work/myapp"
mcp_servers = ["mcp.myapp"]

[projects.contract]
kind = "software"            # common + software; leave required empty to use the family default
optional = []
health_check = "project.info"
root_probe = true            # project.info.root must equal root (set false for a third-party server)
```

Without `[projects.contract]` the project is **unmanaged**: accepted as before and not checked.

## 5. How `usine project check` reports problems

`usine project check [ID] [--json]` (and the project section of `usine doctor`) runs six checks in order; after a
failed required check, the later ones are shown as `skipped` (`--`):

| # | Check | Typical failure |
|---|---|---|
| 1 | `component.installed` | `component mcp.myapp not found in the registry` |
| 2 | `component.enabled` | `component mcp.myapp is disabled` |
| 3 | `server.start` | `cannot start MCP server python: ...` |
| 4 | `capability.<name>` | `capability project.test declared but tool 'run_tests' is not exposed by the server` |
| 5 | `health` | `project.info failed: ...` |
| 6 | `root.match` | `server reads <path> but project root is <path>` |

The project state is `connected` (all pass), `degraded` (only optional capabilities missing), `not_connected` (a
required check failed) or `unmanaged` (no contract). The command exits non-zero when a project is `not_connected`;
`--json` prints the same result as stable JSON. Planners do not give a not-connected project work that needs the
missing capabilities, and a state change is recorded as a `project.status` event.
