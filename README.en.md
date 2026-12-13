# Manual API Gateway

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/flask-3.x-000000)](https://flask.palletsprojects.com/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-29%20passed-brightgreen)](tests/)
[![Verified](https://img.shields.io/badge/verified-openai%20%7C%20langchain%20%7C%20node-success)](examples/)

**A local OpenAI-compatible server where *you* are the model.**
Your client thinks it is calling a remote LLM API. In reality the request is printed
to your terminal, you type the answer, and the gateway returns it in the exact
OpenAI response format the client expects.

[中文](README.zh-CN.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Verification](#verification) · [How it works](#how-it-works)

---

## Why

A lot of open-source AI tooling (DeepTutor, DeepSeek Harness, coding agents, agent
frameworks) hard-requires a remote API key and speaks one dialect: OpenAI-compatible
HTTP/JSON (`/v1/chat/completions`, `/v1/embeddings`, `/v1/models`). With no budget for
tokens and no GPU for a local model, these tools are simply unusable.

This project intercepts that layer:

```
 DeepTutor / dsh / OpenAI SDK / LangChain
          │  POST http://127.0.0.1:8000/v1/chat/completions
          ▼
 ┌───────────────────────────────┐
 │  Manual API Gateway (Flask)   │
 │  1. parse & pretty-print      │
 │  2. wait for you to type      │
 │  3. return valid OpenAI JSON  │
 └───────────────────────────────┘
          ▼
   logs/requests.jsonl  (full audit trail)
```

Zero cost, zero ban risk, fully observable — no web-UI reverse engineering, no cookie
reuse, no third-party wrapper, so no terms-of-service to break.

## Features

| Endpoint / feature | Notes |
| --- | --- |
| `POST /v1/chat/completions` | prints every message (system/user/assistant), `tools`, multimodal parts |
| `POST ...` with `stream: true` | SSE chunks with `: keepalive` comments while you type |
| `POST /v1/embeddings` | deterministic SHA-256 pseudo-vectors, configurable dim (default 1536), L2-normalized |
| `GET /v1/models` | model list so clients do not fail at startup |
| **tool_calls** | type one `TOOLCALL: {...}` line and the gateway returns a real tool call — agent loops actually work |
| Multi-line reply | submit with a single `.` line — paste long Markdown freely |
| Serialized requests | one thread-lock around prompt+input; queue length is printed |
| JSONL audit log | request, params, multimodal summary, reply, tool calls, duration |
| CORS | usable from browser-based UIs |
| Error safety | every exception returns OpenAI-style error JSON, the server never dies |

Out of scope: local model inference, web-UI scrapers, key pools / billing, production
auth and HA. This is a personal dev/debug tool.

## Quick start

```bash
git clone <this-repo> manual-api-gateway
cd manual-api-gateway
python3 -m venv .venv && source .venv/bin/activate   # macOS / Linux
pip install -r requirements.txt
cp .env.example .env      # optional
python server.py
```

**Windows** (no `source`, and `python3` may not exist — use `python`):

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

PowerShell: `.venv\Scripts\Activate.ps1` (add
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` if scripts are blocked).
Or just double-click **`run.bat`**, which creates the venv, installs deps and starts the server.

Then, in another terminal:

```bash
python test_client.py --agent    # fake an agent request with system prompt + tools + image
```

## File-exchange workflow (default, best with a web AI)

The gateway defaults to `MAG_REPLY_MODE=file`:

```
exchange/
├── requests/0007-request.md    ← written by the gateway, drop it into your web AI
├── replies/0007-reply.md       ← you paste the answer here and save
└── processed/0007-reply.md     ← archived after pickup
```

1. A request arrives → printed in the terminal **and** written to
   `exchange/requests/0007-request.md` (a ready-to-feed conversation transcript with
   system prompt, history, tools and the task line).
2. Hand that `.md` to a web AI (upload the file or paste its content).
3. Paste the AI's answer into `exchange/replies/0007-reply.md` (a template is
   pre-created; HTML comments are ignored) and **save**.
4. Within ~0.4 s the gateway picks it up, moves it to `processed/`, and answers the client.

Notes: file names must pair (`0007-request.md` ↔ `0007-reply.md`); a lone `.` means an
empty reply; multiple requests can wait in parallel and the first saved wins; UTF-8 and
GBK are both detected; `TOOLCALL:` lines become real `tool_calls`.

Switch back to terminal input with `MAG_REPLY_MODE=terminal`.

## Web panel (optional, replaces the folder round-trip)

A local browser panel is served at `http://127.0.0.1:8000/manual`:

- Left: waiting queue (id, time, message/tool counts, last user preview), auto-refreshed every 3 s.
- Open an item to see the full request Markdown with a copy button; paste the web AI's answer
  into the box and hit submit.
- **Two parallel channels**: panel submit and reply-file polling race; whichever arrives first wins.
  The file workflow still works unchanged.
- The panel is localhost-only with no auth; do not expose `MAG_HOST` to the public network.

## Context trimming (shrink requests for small web AIs)

Agent frameworks resend the full history every turn; small web AIs may not fit it. The gateway
shrinks `request.md` with **deterministic rules** — no model re-summarization, so what is kept or
folded is fully transparent:

- **system / developer** messages: kept in full.
- **Last N history messages** (`MAG_RECENT_TURNS`, default 4): kept verbatim.
- **Older history**: folded into a summary block (role + first sentence); the original stays in
  `logs/requests.jsonl`.
- **Oversized messages**: plain messages and tool results are truncated head-and-tail with an
  omitted-character note.
- **Tool definitions**: only name, one-line description and argument names; the full JSON Schema
  is collapsed.
- **Threshold guard**: if the request stays under `MAG_CONTEXT_MAX_CHARS`, it is emitted verbatim.

Trimming affects only the `request.md` for the web AI; audit logs and terminal output keep the raw
full request. All thresholds are tunable in `.env`.

## End-to-end: five steps

1. **Run the server** (terminal A). It is now only for reading requests and typing replies.
2. **Point the client** at `http://127.0.0.1:8000/v1`, any API key (`sk-manual`), model
   `manual-gpt-4o`, **timeout ≥ 3600 s**.
3. **Send a message** — the full system prompt, history, tools and multimodal parts appear
   in terminal A.
4. **Type your reply** in terminal A, finish with a lone `.`.
5. **The client gets the answer**, and everything lands in `logs/requests.jsonl`.

## How to write a reply

**Plain text / Markdown**

```
This is a manual answer. Paste as much Markdown as you like.
.
```

**Empty reply** (skip this turn / let the client continue)

```
.
```

**Tool call** (required for agent loops) — one per line, multiple allowed:

```
Let me read the README first.
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
.
```

The client then receives `finish_reason: "tool_calls"`, `content: null`, and a valid
`tool_calls[0].function = {name, arguments}`. No `TOOLCALL` line means an ordinary text
reply — fully backward compatible.

## A request, in the terminal

```
==============================================================================
[2026-11-25 11:11:32] #2 POST /v1/chat/completions  model=manual-gpt-4o  stream=False
messages: 4 条
------------------------------------------------------------------------------
  [0] system     (88 chars)
      | You are a coding agent. You can inspect the workspace ...
  [1] user       (18 chars)
      | 帮我看一下这个仓库的结构，然后说明它做什么。
  [2] assistant  (8 chars)
      | 好的，我先列出目录。
  [3] user       (18 chars)
      | 顺便看一下这张架构图。
      | [image] https://example.com/arch.png
------------------------------------------------------------------------------
tools: 2 个 -> read_file, run_shell
------------------------------------------------------------------------------
[#2] 请输入回复（多行；单独一行 . 结束）
     需要工具调用时写一行：TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
.
```

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| POST | `/v1/chat/completions` | main endpoint, SSE when `stream: true`, `tool_calls` supported |
| POST | `/v1/embeddings` | `input`: string / array of strings / array of token ids |
| GET | `/v1/models` | `{object: "list", data: [...]}` |
| GET | `/v1/models/<id>` | single model, 404 + OpenAI error otherwise |
| GET | `/health` | `{status, waiting_for_input, uptime_sec}` |
| GET | `/manual` | local manual-handling panel |
| GET | `/api/manual/pending` | panel queue JSON (`?done=1` includes replied) |
| GET | `/api/manual/request/<idx>` | full Markdown preview of one request |
| POST | `/api/manual/reply` | submit a reply: `{idx, reply}` |

## Configuration

| Env var | Default | Meaning |
| --- | --- | --- |
| `MAG_HOST` | `127.0.0.1` | bind address (`0.0.0.0` for LAN/containers) |
| `MAG_PORT` | `8000` | port |
| `MAG_MODEL` | `manual-gpt-4o` | default model id |
| `MAG_MODELS` | built-in 4 | comma-separated ids returned by `/v1/models` |
| `MAG_EMBED_DIM` | `1536` | embedding dimension — must match your client |
| `MAG_REPLY_MODE` | `file` | `file` exchange / `terminal` stdin |
| `MAG_EXCHANGE_DIR` | `./exchange` | file-mode inbox/outbox |
| `MAG_LOG_DIR` | `./logs` | JSONL log directory |
| `MAG_REPLY_END` | `.` | end-of-reply marker |
| `MAG_HEARTBEAT` | `15` | SSE keepalive interval (seconds) |
| `MAG_STREAM_CHUNK` | `24` | characters per SSE data chunk |
| `MAG_DISPLAY_LIMIT` | `0` | truncate printed messages (0 = off) |
| `MAG_CONTEXT_MAX_CHARS` | `8000` | trim kicks in above this size; 0 = off |
| `MAG_RECENT_TURNS` | `4` | last N non-system messages kept verbatim |
| `MAG_MSG_CHARS` | `1200` | plain message truncation length |
| `MAG_TOOL_RESULT_CHARS` | `400` | tool-result truncation length |
| `MAG_TOOL_DESC_CHARS` | `120` | tool description truncation length |
| `MAG_FOLD_PREVIEW_CHARS` | `80` | first-sentence length in folded summaries |
| `MAG_ACCESS_LOG` | `0` | set `1` to enable Werkzeug access logs |
| `MAG_AUTO_REPLY` | unset | skip human input (CI / automated tests) |

## Connecting a client

> Set the client **request timeout to ≥ 3600 s**. You are a human; the default 30 s will fail.

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="sk-manual", timeout=3600)
print(client.chat.completions.create(
    model="manual-gpt-4o",
    messages=[{"role": "user", "content": "hello"}],
).choices[0].message.content)
```

```js
import OpenAI from "openai";
const client = new OpenAI({ baseURL: "http://127.0.0.1:8000/v1", apiKey: "sk-manual", timeout: 3600_000 });
```

For DeepTutor / dsh and friends, point their base URL at `http://127.0.0.1:8000/v1`,
use any API key (nothing is validated), model `manual-gpt-4o`. Exact key names differ —
follow each project's docs; `.env.example` lists likely candidates.

## Verification

Real third-party SDKs, verified on 2026-11-25 (Linux, Python 3.12, Node 22). Scripts live in [`examples/`](examples/):

| Client | Version | Coverage | Result |
| --- | --- | --- | --- |
| `openai` Python SDK | 3.59.0 | models / chat / SSE stream / embeddings / tool_calls | **5/5 PASS** |
| `langchain-openai` `ChatOpenAI` | 1.8.5 | real agent loop: bind_tools → run tool → final answer | **PASS** |
| `openai` Node SDK | 7.64.0 | same five checks | **5/5 PASS** |
| `curl` | — | CORS preflight + POST with `Origin` | **PASS** |
| Heartbeat | — | client `timeout=20s`, server silent for **45s** | **PASS** |
| Queueing | — | two concurrent requests, second prints `(排队 1)`, each gets its own reply | **PASS** |

Re-run them yourself:

```bash
python examples/openai_sdk_check.py --base http://127.0.0.1:8000/v1
python examples/langchain_agent_check.py --base http://127.0.0.1:8000/v1
OPENAI_BASE_URL=http://127.0.0.1:8000/v1 node examples/node_sdk_check.mjs  # npm install openai
```

## How it works

1. **Embeddings are pseudo-random but deterministic.** Same text → same vector, so
   knowledge-base flows never crash; semantic search degrades to exact-text matching.
2. **No server-side timeout.** HTTP has no mandatory read timeout: if the server does
   not answer, the connection hangs. Real timeouts come from clients or proxies, so
   configure them there; SSE heartbeats keep streaming connections alive.
3. **Requests are serialized.** Human replies are inherently single-threaded.
4. **Tool calls are typed by a human** via `TOOLCALL:` lines — the smallest change that
   makes real agent frameworks work without altering the OpenAI contract.

## Project layout

```
manual-api-gateway/
├── server.py                      # the whole gateway
├── test_client.py                 # stdlib-only fake client
├── examples/                      # openai / langchain / node verifiers
├── requirements.txt / requirements-dev.txt
├── .env.example
├── tests/                         # 45 offline pytest cases
├── README.md / README.en.md
├── TROUBLESHOOTING.md
└── logs/                          # created at runtime, gitignored
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

## Roadmap

- [x] Human-authored `tool_calls`
- [x] Local web panel: queue, copy request, submit reply (parallel to file channel)
- [x] Deterministic context trimming: system kept / recent kept / early folded / truncation / tool collapse
- [ ] Preset replies for heartbeats and repeated system prompts
- [ ] Panel enhancements: archived history review, batch replies
- [ ] Optional upstream forwarding (swap chat internals, keep the contract)

## Troubleshooting

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## License

MIT — see [LICENSE](LICENSE).

## Disclaimer

For local development and learning: watching what agent frameworks really send — system
prompts, tool calls, multi-turn context. It proxies nothing, scrapes nothing, and stores
no real API key. Respect the terms of the clients and services you use.
