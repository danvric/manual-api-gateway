# Troubleshooting

| Symptom | Likely cause | Section |
|---|---|---|
| Client reports `APITimeoutError` or `Read timed out` after 30–60 seconds | Client timeout is too short for a human reply | [1. Timeouts](#1-timeouts) |
| Browser reports `blocked by CORS policy` | A reverse proxy removed CORS headers | [2. CORS](#2-cors) |
| Embedding dimension mismatch or empty retrieval results | `MAG_EMBED_DIM` differs from the client's configured dimension | [3. Embeddings](#3-embedding-dimensions) |
| `stream=true` returns 400 or the client cannot parse the response | SSE format or client compatibility issue | [4. Streaming](#4-streaming) |
| `Address already in use` | Port 8000 is occupied | [5. Port conflicts](#5-port-conflicts) |
| Chinese text appears as boxes or mojibake | Terminal encoding | [6. Windows and terminal encoding](#6-windows-and-terminal-encoding) |
| Windows says `source` is not recognised | A Linux activation command was used | [7. Windows commands](#7-windows-command-syntax) |
| `ModuleNotFoundError: flask` at startup | Dependencies were not installed in the active environment | [8. Dependencies](#8-dependencies) |
| `logs/requests.jsonl` cannot be found | The log path is relative to the process working directory | [9. Logs](#9-logs) |
| Saving `replies/*.md` does not release the client | Request/reply filenames do not match, or the reply has no body | [12. File mode](#12-file-mode) |
| Agent responds in text but never calls tools | The reply contains no `TOOLCALL:` line | [13. Tool calls](#13-tool-calls-and-agent-loops) |
| Multiple requests interleave in the terminal | The server was started with multiple processes or workers | [10. Concurrency](#10-concurrency-and-queueing) |

---

## 1. Timeouts

**Symptom:** The client disconnects after 30 seconds with `Request timed out` or `APITimeoutError`, even though you are still typing the first line.

**Why it happens:** HTTP does not impose a mandatory server-side read timeout. As long as `server.py` does not return, the connection remains open. Disconnects therefore originate from the client or an intermediate proxy/load balancer. Configure the timeout on the **client side**.

**Recommended order:**

1. Set the client timeout to at least `3600` seconds. Common locations:
   - OpenAI SDK: `OpenAI(..., timeout=3600)` or `httpx.Timeout(3600)`
   - LangChain: `ChatOpenAI(..., request_timeout=3600)`
   - Other clients: `REQUEST_TIMEOUT`, `LLM_TIMEOUT`, `HTTP_TIMEOUT`, or a `timeout=` argument in source code.
2. If no timeout setting is available, use streaming (`stream: true`). The gateway sends a `: keepalive` comment every 15 seconds; most clients treat incoming stream data as activity.
3. If Nginx or Cloudflare is in the path, configure Nginx with `proxy_read_timeout 3600s;` and `proxy_buffering off;`. Cloudflare's free plan has a 100-second hard limit; streaming heartbeats are the available workaround.
4. Verify that the server itself is still waiting:

   ```bash
   python test_client.py --timeout 3600
   # Wait three minutes before entering a reply in the server terminal.
   ```

## 2. CORS

**Symptom:** The browser reports that a request from `http://localhost:3000` to `http://127.0.0.1:8000/v1/...` was blocked by CORS policy.

The gateway already enables CORS for all routes through `flask-cors`. Check the following:

1. Confirm that the server was restarted after code changes.
2. Check whether an intermediate proxy removes the `Access-Control-Allow-Origin` response header.
3. Test the preflight request:

   ```bash
   curl -i -X OPTIONS http://127.0.0.1:8000/v1/chat/completions \
     -H "Origin: http://localhost:3000" \
     -H "Access-Control-Request-Method: POST"
   # Expect: Access-Control-Allow-Origin: *
   ```

4. A wildcard origin cannot be used with browser `credentials: "include"`. This project sets `supports_credentials=False`; use a same-origin reverse proxy or remove credentials.

## 3. Embedding dimensions

**Symptom:** A vector database reports `shape mismatch`, such as `dimension 1536 vs 1024`, or retrieval always returns no results.

1. Check the dimension expected by the client and set `MAG_EMBED_DIM` to the same value:

   ```bash
   curl -s http://127.0.0.1:8000/v1/embeddings \
     -H 'Content-Type: application/json' \
     -d '{"input":"probe"}' | python3 -c "import sys,json;print(len(json.load(sys.stdin)['data'][0]['embedding']))"
   ```

2. Common dimensions include `1536`, `3072`, `1024`, `768`, and `4096`, depending on the embedding model.
3. Empty or poorly ordered semantic retrieval is expected: these are **pseudo-vectors**, not semantic embeddings. The implementation guarantees only that identical text produces identical vectors. To test the retrieval pipeline, query with a string that exactly matches text in the database.
4. If the dimension changes, rebuild the client's existing vector index; old vectors will have the wrong shape.

## 4. Streaming

- **400 response:** The request may not have entered the SSE branch. The body must contain the boolean `"stream": true`, not the string `"true"`.
- **Connection opens but no answer appears:** The gateway is waiting for your manual reply. A streaming request sends an initial `delta.role=assistant` chunk, then heartbeat comments at the configured `MAG_HEARTBEAT` interval. The response body is sent only after you finish the reply with a line containing `.`.
- **The client displays `: keepalive` as answer text:** A non-standard parser may not ignore lines beginning with `:`. Increase `MAG_HEARTBEAT` (for example, to `600`) or use a standards-compliant SDK.
- **Need usage data:** Send `"stream_options": {"include_usage": true}`. The final frame contains `usage` with an empty `choices` array, following the OpenAI streaming convention.

Test with curl:

```bash
curl -N http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"manual-gpt-4o","stream":true,"messages":[{"role":"user","content":"hi"}]}'
```

## 5. Port conflicts

Find and stop the process using port 8000, or configure another port.

```bash
# Linux / macOS
lsof -i :8000        # or: ss -lntp | grep 8000
kill <pid>

# Windows
netstat -ano | findstr :8000
taskkill /PID <pid> /F
```

To use another port, set `MAG_PORT=8001` in `.env` and update the client's base URL.

## 6. Windows and terminal encoding

- For garbled Chinese text in PowerShell or CMD, run `chcp 65001` or use Windows Terminal.
- Python output encoding can be configured with `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8`.
- Pasting long multi-line text with Ctrl+V in CMD may paste only the first line. Windows Terminal is recommended.
- Do **not** run the server with `pythonw.exe`: it has no stdin, so manual input will immediately reach EOF.

## 7. Windows command syntax

Windows CMD and PowerShell do not provide the Linux `source` command, and `python3` may not be installed. Use:

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

For PowerShell, activate with `.\.venv\Scripts\Activate.ps1`.

- If PowerShell blocks script execution, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
- Alternatively, double-click `run.bat` in the repository root.
- The environment can run without activation if Flask is installed globally, but a virtual environment is recommended to avoid version conflicts.

## 8. Dependencies

```bash
python -c "import sys; print(sys.executable)"   # Confirm the active interpreter
pip install -r requirements.txt
python -c "import flask, flask_cors; print('ok')"
```

If `python-dotenv` is missing, the server can still start, but `.env` will not be loaded automatically. Flask and Flask-CORS are hard dependencies.

## 9. Logs

- The default log path is `logs/requests.jsonl`. `MAG_LOG_DIR` is resolved relative to the process working directory. Use an absolute path with systemd or supervisor.
- The file contains one JSON object per line. Example:

  ```bash
  tail -n 20 logs/requests.jsonl | jq -r '[.id, .endpoint, .model, (.reply|length)] | @tsv'
  ```

- Streaming requests are logged when the manual reply completes, even if the client disconnects in the meantime.
- Logs may contain sensitive prompts and code. They are excluded by `.gitignore`; **do not commit them**.

## 10. Concurrency and queueing

- Manual replies are serialised with a thread lock; the terminal prints `(queued N)`.
- Do **not** run multiple workers, such as `gunicorn -w 4`, multi-process uWSGI, or a multi-process Flask mode. Each process has its own terminal and lock and may compete for stdin.
- The supported deployment is the single-process, multi-threaded mode started with `python server.py`.
- Later requests wait while an earlier request is waiting for input. This is intentional. To release the queue, submit an empty reply by entering `.` for the first request.

## 11. Client startup checks

Some clients call `/v1/models` during startup; others also call endpoints such as `/v1/completions` or `/v1/models/<id>`.

- `/v1/models` and `/v1/models/<id>` are implemented.
- If the log shows an unsupported path—for example, `/v1/completions` returning 404—record the path and open an issue. This is a compatibility gap worth tracking.
- If a client validates API-key format, enter a string such as `sk-manual-xxxx`; the gateway does not validate the key.
- Browsers, curl, or health checks may request `/favicon.ico` or `/robots.txt`. The gateway returns a 404 JSON response without logging an error; this is normal.

## 12. File mode (`exchange/`) does not work

### Reply file is saved but the client does not continue

- Filenames must match exactly: `0001-request.md` pairs with `0001-reply.md`.
- The reply must contain actual body text; template comments alone do not count. A single line containing `.` submits an empty reply.
- Save the file explicitly. Cloud-sync folders may introduce delays; a local disk is recommended.
- Ensure the extension is `.md`, not `.md.txt`. Windows Notepad may hide file extensions by default.

### Chinese text is garbled

The gateway attempts decoding in this order: `utf-8-sig`, `utf-8`, then `gbk`. UTF-8 is recommended when writing reply files.

### The reply file disappears

Files picked up by the gateway are moved to `exchange/processed/` for traceability. While a request is waiting, the matching template should be present in `replies/`; if it is missing, check the request number.

### Multiple pending requests

File mode has no terminal input lock. Multiple requests may wait at the same time, each with its own pair of files. The first saved reply is returned first.

Switch back to terminal input by setting `MAG_REPLY_MODE=terminal` in `.env`.

## 12b. Web panel (`/manual`)

- If `http://127.0.0.1:8000/manual` shows no queue, confirm that the server is running and the port matches `MAG_PORT`. If `/health` responds, the server is reachable.
- The queue refreshes every three seconds; allow a moment for a new request to appear.
- The panel and reply-file workflow are independent channels. Whichever reply arrives first is used; a request submitted through the panel is immediately marked as replied.
- A 409 response means the request was already answered through the other channel. This is expected protection against duplicate replies.
- **Security:** the panel has no authentication and is intended for local use only. Do not expose `MAG_HOST=0.0.0.0` to the public internet.

## 12c. Context trimming

If the generated `request.md` is still too long for a small web AI, lower:

- `MAG_CONTEXT_MAX_CHARS` to trigger trimming earlier;
- `MAG_RECENT_TURNS` to retain fewer original messages;
- `MAG_MSG_CHARS` and `MAG_TOOL_RESULT_CHARS` to shorten individual messages and tool results.

If important early context is missing, increase `MAG_RECENT_TURNS` or `MAG_CONTEXT_MAX_CHARS`. Set `MAG_CONTEXT_MAX_CHARS=0` to disable trimming.

Trimming affects only the `request.md` sent to the web AI. The audit log retains the full original request by design.

## 13. Tool calls and agent loops

### The agent only writes text and never uses tools

A manual reply must contain a line beginning with `TOOLCALL:` to return a tool call:

```
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
```

The gateway then returns `finish_reason: "tool_calls"`, `content: null`, and `tool_calls[0]`.

### A TOOLCALL line is returned as plain text

Common causes:

1. The JSON in `arguments` is invalid. Invalid syntax is treated as ordinary text rather than causing a server error.
2. The `name` field is missing.
3. The prefix is misspelled.

Use the exact `TOOLCALL:` prefix (case-insensitive), followed by a valid JSON object. The parser can be tested with:

```bash
python -c "import server; print(server.parse_human_reply('TOOLCALL: {...}'))"
```

### The framework reports a missing `tool_call_id`

When continuing a multi-turn tool interaction, pass the framework-provided `tool_call_id` back unchanged. The gateway creates a new `call_xxx` value for each tool call but does not validate the historical sequence; follow the framework's normal flow.

### Multiple parallel tool calls

Write multiple `TOOLCALL:` lines, one per tool. The gateway returns multiple `tool_calls` with increasing indexes. Some frameworks require the model to return several calls in one response; this gateway supports that pattern.

### Tool calls are missing in streaming mode

The gateway sends `delta.tool_calls` as complete objects rather than building their arguments character by character. The OpenAI and LangChain SDKs can parse this. Custom parsers should follow the OpenAI rules for merging `index` and `id` fields.

## 14. Still not working?

Collect evidence in this order before opening an issue:

1. Full server terminal output, including the traceback. For example: `python server.py 2>&1 | tee /tmp/mag.log`.
2. The raw request and response headers from `curl -v`.
3. The corresponding line from `logs/requests.jsonl` (redact sensitive material).
4. Client version, Python version, and operating system.
