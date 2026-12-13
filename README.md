# Manual API Gateway

A local, human-in-the-loop OpenAI-compatible API server. Requests from SDKs and agent frameworks are displayed for a person to inspect and answer; the gateway then returns the response using the OpenAI-compatible format.

## What it provides

- `/v1/chat/completions`, including streaming responses and manually-authored tool calls.
- `/v1/embeddings` using deterministic pseudo-vectors (not semantic embeddings).
- File-based request/reply exchange and an optional local browser panel.
- JSONL audit logs and deterministic context trimming for long requests.
- Examples and tests for Python, Node.js, and agent-framework integrations.

This is a personal development and debugging tool—not a model runtime, semantic search engine, production API service, or production-grade authenticated gateway. Do not expose the unauthenticated manual panel to a public network.

## Documentation

- [Full English guide](README.en.md) — installation, configuration, endpoints, examples, verification notes, and roadmap.
- [Troubleshooting](TROUBLESHOOTING.md)
- [Chinese guide](README.zh-CN.md)

## Quick start

```bash
git clone https://github.com/danvric/manual-api-gateway.git
cd manual-api-gateway
python -m venv .venv
# Activate the environment, then:
pip install -r requirements.txt
python server.py
```

The local API base URL is normally `http://127.0.0.1:8000/v1`. Configure client request timeouts generously: a human must read and write each response.
