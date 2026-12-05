# 08 — MCP issue tracker (standalone)

A small MCP server for a simple issue tracker, built with the official Python SDK. It exposes **tools**, **resources** and **prompts**. A stdio client discovers all of them and calls them end to end. There is no model and there are no API keys, so you can see the protocol on its own.

> Your agent's tools shouldn't be stuck inside one app. MCP (Model Context Protocol) moves them into a small server that any MCP-capable app can discover and call.

This is a fuller companion to [`04-mcp`](../04-mcp/), which introduces the protocol on the shared Northwind issue store (two tools, one resource, one prompt). Here the server has its own SQLite database and a complete issue-tracker surface: create, list and filter, get, update, comment, and close, plus resources and reusable prompts. It does not replace 04, and later modules (05–07) still use the 04 server.

## 1. What it is

MCP is an open protocol that standardizes how AI apps connect to outside tools and data. Think USB-C: build the connector once, and any compatible host can use it.

There are three roles:

| Role | What it is | Here |
| --- | --- | --- |
| **Host** | The AI app you work in (a chat app, an IDE, an agent) | None. Cursor or Claude Desktop can be the host (section 6); the demo client stands in otherwise |
| **Client** | Lives inside the host and talks to one server | `issue_tracker/client.py` (`ClientSession` + `stdio_client`) |
| **Server** | Wraps a real system and describes what it offers | `issue_tracker/server.py` (the SQLite issue store is `store.py`) |

The server offers three kinds of things:

| Kind | What it is | In this server |
| --- | --- | --- |
| **Tools** | Actions the model can call | `create_issue`, `list_issues`, `get_issue`, `update_issue`, `add_comment`, `close_issue` |
| **Resources** | Data the host can read | `issues://all`, `issues://{id}` (a template), `issues://stats` |
| **Prompts** | Reusable templates | `triage`, `weekly_summary`, `bug_report` |

MCP doesn't replace tool calling. It standardizes how tools are *found and called*. The server describes its own tools, so a host lists them instead of copying schemas and code.

Rule of thumb: one integration that many AI apps or IDEs should reuse? Build an MCP server. If only one app will ever use the tools, plain in-app tools are simpler.

## 2. Setup

Python 3.11+ (tested on 3.12 and 3.13). Official SDK: `mcp` (Python). Optional: Node.js for MCP Inspector.

All commands below are run **from the repository root**.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r 08-mcp-issue-tracker/requirements.txt
# or, for every module: make install
```

`mcp` is pinned to 2.3.0 via the repo's `constraints.txt`. In `mcp` 2.x, `FastMCP` was renamed to `MCPServer` (`from mcp.server.mcpserver import MCPServer`). It is the same decorator style: `@mcp.tool()`, `@mcp.resource(...)`, `@mcp.prompt()`.

## 3. Run it

You only need one terminal. The client starts the server itself as a child process:

```bash
make mcp-issue-tracker
# or:
PYTHONPATH=08-mcp-issue-tracker:. python -m issue_tracker.client
```

By default it uses a throwaway database. To keep the data, pass a file:

```bash
PYTHONPATH=08-mcp-issue-tracker:. python -m issue_tracker.client --db ./demo.db
```

The client walks through eight steps and prints each result: discover (tools, resources, resource templates, prompts), create, list and filter, get / update / comment, validation errors, read resources, get prompts, close. Excerpt:

```text
=== 1. Discover: what does this server offer? ===
Server: issue-tracker 0.1.0 (protocol 2025-11-25)
Tools (6):  actions a model can call
  - create_issue(title, description?, priority?, labels?, assignee?)
      Create a new issue. It starts with status "open".
  ...
Resource templates (1):  parameterised data
  - issues://{id}  [application/json]  One issue, with comments, as JSON. Example URI: issues://1
=== 3. Tools: list and filter ===
  call_tool list_issues(label='bug')
    -> 2 issue(s): #1 'Login page hangs after SSO redirect' [open/high], #3 'Password reset email is slow' [open/medium]
```

To run just the server (it waits for a host on stdin/stdout, so you normally let a host start it):

```bash
PYTHONPATH=08-mcp-issue-tracker:. python -m issue_tracker.server
```

The database path comes from the `ISSUE_TRACKER_DB` environment variable and defaults to `./issues.db` in the current directory.

Docker, from the repo root:

```bash
docker compose -f 08-mcp-issue-tracker/docker-compose.yml up
```

## 4. Smoke test

From the repo root:

```bash
make test-mcp-issue-tracker
# or:
PYTHONPATH=08-mcp-issue-tracker:. pytest 08-mcp-issue-tracker/tests -q -rA
```

They need no network and never touch a real database (every test uses a temp SQLite file):

- `tests/test_store.py` — the SQLite layer (CRUD, filters, validation, stats, persistence, env var).
- `tests/test_server.py` — tools, resources and prompts called in-process through the server object.
- `tests/test_e2e_stdio.py` — spawns the real server over stdio and runs the real client against it, including the full demo walkthrough.

`make smoke` / `make test-all` includes this module.

## 5. How it works inside

Read these in order: `issue_tracker/store.py` (plain SQLite, no MCP), `issue_tracker/server.py`, `issue_tracker/client.py`.

```python
mcp = MCPServer(name="issue-tracker", instructions="A simple issue tracker. ...")

@mcp.tool()                                   # an action the model can call
def create_issue(title: str, priority: Priority = "medium", ...) -> dict: ...

@mcp.resource("issues://{id}")                # data the host can read; {id} makes it a template
def issue_resource(id: int) -> str: ...

@mcp.prompt()                                 # a reusable template
def triage(issue_id: int) -> str: ...
```

- The SDK builds each tool's JSON schema from the type hints (`Literal["low", ...]` becomes an enum) and the description from the docstring.
- **Validation errors:** the store raises `ValidationError` / `IssueNotFound`. `server.py` turns those into `ToolError`, so the client receives a normal result with `is_error=True` and a readable message that a model can use to fix its call. Unknown resources raise `ResourceNotFoundError`.
- **Never `print()` in the server.** Over stdio, stdout *is* the protocol channel. Log to stderr.
- The client discovers everything with `list_tools`, `list_resources`, `list_resource_templates` and `list_prompts`. Nothing about the server is hard-coded in it.
- MCP is the plug, not the data. `store.py` knows nothing about MCP and could sit behind a REST API just as well.

### Tool details

| Tool | Arguments | Notes |
| --- | --- | --- |
| `create_issue` | `title`, `description?`, `priority?` (low/medium/high/critical), `labels?`, `assignee?` | Starts as `open` |
| `list_issues` | `status?` (open/in_progress/closed), `label?`, `assignee?`, `priority?`, `limit?` | Filters combine with AND |
| `get_issue` | `issue_id` | Includes comments |
| `update_issue` | `issue_id` + any of `title`, `description`, `status`, `priority`, `assignee`, `labels` | Only passed fields change; `assignee=""` clears it |
| `add_comment` | `issue_id`, `body`, `author?` | Returns the updated issue |
| `close_issue` | `issue_id`, `comment?`, `author?` | Errors if already closed |

## 6. Use it from a real host (Cursor, Claude Desktop)

Any MCP host can launch the server with a config like this (also in `mcp.example.json`). Use absolute paths, and install the repo venv first (`make install`):

```json
{
  "mcpServers": {
    "issue-tracker": {
      "command": "/ABSOLUTE/PATH/TO/ai-agent-stack/.venv/bin/python",
      "args": ["-m", "issue_tracker.server"],
      "env": {
        "PYTHONPATH": "/ABSOLUTE/PATH/TO/ai-agent-stack/08-mcp-issue-tracker",
        "ISSUE_TRACKER_DB": "/ABSOLUTE/PATH/TO/issues.db"
      }
    }
  }
}
```

- **Cursor:** save as `.cursor/mcp.json` in a project (or `~/.cursor/mcp.json` for all projects), then enable the server under Settings, MCP.
- **Claude Desktop:** merge the `mcpServers` entry into `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`, Windows: `%APPDATA%\Claude\`), then restart the app.
- On Windows, use `.venv\\Scripts\\python.exe` as the command, and `;` in `PYTHONPATH` if you add more than one entry.

Ask the host things like "list my open bugs", "create a high priority issue for the login timeout", or pick the `triage` prompt for issue 1.

## 7. Test it with MCP Inspector

[MCP Inspector](https://github.com/modelcontextprotocol/inspector) is a visual tester for any server. It needs Node.js. From the repo root, after `make install`:

```bash
# Web UI: opens in your browser, lets you click through tools, resources and prompts
npx @modelcontextprotocol/inspector \
  -e PYTHONPATH="$(pwd)/08-mcp-issue-tracker" \
  -e ISSUE_TRACKER_DB=/tmp/inspector.db \
  .venv/bin/python -m issue_tracker.server

# CLI mode: scriptable, no browser
INSPECT="npx @modelcontextprotocol/inspector --cli \
  -e PYTHONPATH=$(pwd)/08-mcp-issue-tracker \
  -e ISSUE_TRACKER_DB=/tmp/inspector.db \
  .venv/bin/python -m issue_tracker.server"
$INSPECT --method tools/list
$INSPECT --method resources/list
$INSPECT --method resources/templates/list
$INSPECT --method prompts/list
$INSPECT --method tools/call --tool-name create_issue --tool-arg title="From Inspector" --tool-arg priority=high
$INSPECT --method resources/read --uri issues://1
```

Inspector only passes a few safe environment variables to the server it launches, so give `PYTHONPATH` and `ISSUE_TRACKER_DB` with `-e` (as above). A plain `export` would be ignored.

(Verified with `@modelcontextprotocol/inspector@2.17.0` on Node 24.)

## 8. REST vs MCP

Both let a program do things with the issue tracker. They solve different problems.

| | REST API | MCP server |
| --- | --- | --- |
| **Built for** | Developers writing code against a known API | AI apps that discover and use capabilities at run time |
| **Discovery** | You read the docs (or an OpenAPI file) and hard-code calls | The client asks the server: `list_tools`, `list_resources`, `list_prompts` |
| **Contract** | Endpoints and verbs (`POST /issues`, `GET /issues/1`) | Tools (actions), resources (data), prompts (templates), each self-describing |
| **Who decides what to call** | Your code | The model, reading the tool descriptions and schemas |
| **Transport** | HTTP | stdio for local servers, HTTP for remote ones, same messages either way |
| **Reuse across AI apps** | Every app writes its own glue and schemas | Write the server once, every MCP host can use it |

They work together: this server wraps a store the same way it could wrap a REST API (that's what [`01-apis`](../01-apis/) and [`04-mcp`](../04-mcp/) show on the shared Northwind store). MCP is the plug, REST (or SQLite, as here) is what it plugs into.

## 9. Where MCP sits next to plugins and skills

- **Tools (in-app):** one app owns the schemas. See [`02-tools`](../02-tools/).
- **MCP server (this module, and 04):** one integration that many AI apps can reuse. It gives a model *capabilities* (tools, data, prompts).
- **Skill:** instructions that tell a model *how* to do a kind of task well, such as when to triage and what a good bug report contains. A skill can say "use the issue-tracker MCP server", and it needs no code. See [`06-skills`](../06-skills/).
- **Plugin:** the install unit. One manifest bundles an MCP server with skills and commands, so one install step wires it all up. See [`05-plugins`](../05-plugins/).

## Layout

```text
08-mcp-issue-tracker/
├── README.md
├── requirements.txt          # mcp, pytest; pins come from ../constraints.txt
├── mcp.example.json          # config snippet for Cursor / Claude Desktop
├── docker-compose.yml
├── issue_tracker/
│   ├── store.py              # SQLite store, no MCP in it
│   ├── server.py             # MCP server: tools, resources, prompts
│   └── client.py             # stdio client: discover and call everything
└── tests/
    ├── test_store.py
    ├── test_server.py
    └── test_e2e_stdio.py
```

## Troubleshooting

- `ModuleNotFoundError: issue_tracker`: set `PYTHONPATH=08-mcp-issue-tracker:.` or use the `make` targets, which already do that.
- Host shows the server as failed: run `PYTHONPATH=08-mcp-issue-tracker:. python -m issue_tracker.server` by hand. It should sit silently waiting for input. Any traceback is the problem.
- `No module named 'mcp.server.fastmcp'`: you have `mcp` 2.x. Use `MCPServer` (see the SDK note in Setup).
- "database is locked": two processes are using the same file very heavily. Point each at its own `ISSUE_TRACKER_DB`.
