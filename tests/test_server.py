"""server.py 的接口级测试。全部离线运行，不需要真实网络或人工输入。"""

import io
import json

import pytest

import server

CHAT_ENDPOINT = "/v1/chat/completions"


# ---------------------------------------------------------------------------
# /v1/models
# ---------------------------------------------------------------------------


def test_models_list(client):
    resp = client.get("/v1/models")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["object"] == "list"
    ids = [m["id"] for m in body["data"]]
    assert server.MODEL_NAME in ids
    for m in body["data"]:
        assert m["object"] == "model"
        assert isinstance(m["created"], int)


def test_model_retrieve_ok_and_404(client):
    ok = client.get(f"/v1/models/{server.MODEL_NAME}")
    assert ok.status_code == 200
    assert ok.get_json()["id"] == server.MODEL_NAME

    missing = client.get("/v1/models/not-a-model")
    assert missing.status_code == 404
    assert missing.get_json()["error"]["code"] == "model_not_found"


# ---------------------------------------------------------------------------
# /v1/embeddings
# ---------------------------------------------------------------------------


def test_embedding_shape_and_norm(client):
    resp = client.post("/v1/embeddings", json={"input": ["hello world"], "model": "emb"})
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    vec = data[0]["embedding"]
    assert len(vec) == server.EMBED_DIM
    assert all(isinstance(x, float) for x in vec)
    norm = sum(x * x for x in vec) ** 0.5
    assert abs(norm - 1.0) < 1e-4


def test_embedding_deterministic_and_batch(client):
    texts = ["甲", "乙", "甲"]
    resp = client.post("/v1/embeddings", json={"input": texts})
    data = resp.get_json()["data"]
    assert [d["index"] for d in data] == [0, 1, 2]
    assert data[0]["embedding"] == data[2]["embedding"]  # 同一文本 → 同一向量
    assert data[0]["embedding"] != data[1]["embedding"]


def test_embedding_accepts_token_ids_and_string(client):
    for payload in ({"input": [1, 2, 3]}, {"input": [101, 200]}):
        resp = client.post("/v1/embeddings", json=payload)
        assert resp.status_code == 200
        assert len(resp.get_json()["data"][0]["embedding"]) == server.EMBED_DIM


def test_embedding_empty_input_rejected(client):
    resp = client.post("/v1/embeddings", json={"input": []})
    assert resp.status_code == 400
    assert "error" in resp.get_json()


# ---------------------------------------------------------------------------
# /v1/chat/completions（非流式）
# ---------------------------------------------------------------------------


def test_chat_basic_schema(client):
    resp = client.post(CHAT_ENDPOINT, json={
        "model": "manual-gpt-4o",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["object"] == "chat.completion"
    assert body["id"].startswith("chatcmpl-")
    assert body["model"] == "manual-gpt-4o"
    choice = body["choices"][0]
    assert choice["index"] == 0
    assert choice["finish_reason"] == "stop"
    assert choice["message"]["role"] == "assistant"
    assert choice["message"]["content"] == server.AUTO_REPLY
    assert body["usage"]["total_tokens"] > 0


def test_chat_multimodal_and_tools_do_not_crash(client):
    resp = client.post(CHAT_ENDPOINT, json={
        "model": "m",
        "messages": [
            {"role": "system", "content": [{"type": "text", "text": "sys"}]},
            {"role": "user", "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "http://example.com/a.png"}},
            ]},
            {"role": "assistant", "content": None,
             "tool_calls": [{"id": "1", "type": "function",
                             "function": {"name": "f", "arguments": "{}"}}]},
            {"role": "tool", "content": "结果", "tool_call_id": "1"},
        ],
        "tools": [{"type": "function", "function": {"name": "f", "parameters": {}}}],
        "unknown_field": {"x": 1},
    })
    assert resp.status_code == 200
    assert resp.get_json()["choices"][0]["message"]["content"] == server.AUTO_REPLY


def test_chat_invalid_body(client):
    r1 = client.post(CHAT_ENDPOINT, data="not-json", content_type="application/json")
    assert r1.status_code == 400
    assert r1.get_json()["error"]["message"]

    r2 = client.post(CHAT_ENDPOINT, json={"model": "m"})
    assert r2.status_code == 400
    assert "messages" in r2.get_json()["error"]["message"]


def test_chat_empty_reply_is_legal(client, monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", "")
    resp = client.post(CHAT_ENDPOINT, json={"messages": [{"role": "user", "content": "x"}]})
    assert resp.status_code == 200
    assert resp.get_json()["choices"][0]["message"]["content"] == ""


# ---------------------------------------------------------------------------
# /v1/chat/completions（流式）
# ---------------------------------------------------------------------------


def parse_sse(text):
    events, heartbeats = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(":"):
            heartbeats += 1
            continue
        if line.startswith("data:"):
            events.append(line[5:].strip())
    return events, heartbeats


def test_chat_stream(client):
    resp = client.post(CHAT_ENDPOINT, json={
        "model": "manual-gpt-4o", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["Content-Type"]
    events, _ = parse_sse(resp.get_data(as_text=True))
    assert events[-1] == "[DONE]"
    chunks = [json.loads(e) for e in events[:-1]]
    assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert text == server.AUTO_REPLY
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_chat_stream_include_usage(client):
    resp = client.post(CHAT_ENDPOINT, json={
        "stream": True, "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "hi"}],
    })
    events, _ = parse_sse(resp.get_data(as_text=True))
    objs = [json.loads(e) for e in events[:-1]]
    usage_chunks = [o for o in objs if o.get("usage")]
    assert usage_chunks and usage_chunks[-1]["choices"] == []


def test_chat_stream_long_reply_chunking(client, monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", "长" * 40)
    resp = client.post(CHAT_ENDPOINT, json={
        "stream": True, "messages": [{"role": "user", "content": "hi"}],
    })
    events, _ = parse_sse(resp.get_data(as_text=True))
    objs = [json.loads(e) for e in events[:-1]]
    pieces = [o["choices"][0]["delta"]["content"] for o in objs
              if o["choices"] and o["choices"][0]["delta"].get("content")]
    assert len(pieces) > 1
    assert sum(len(p) for p in pieces) == 40


# ---------------------------------------------------------------------------
# 日志、CORS、输入解析
# ---------------------------------------------------------------------------


def test_log_written(client, log_file):
    client.post("/v1/chat/completions", json={
        "model": "m", "messages": [{"role": "user", "content": "hi"}],
    })
    assert log_file.exists()
    lines = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()]
    last = lines[-1]
    assert last["endpoint"] == "/v1/chat/completions"
    assert last["messages"][0]["role"] == "user"
    assert last["reply"] == server.AUTO_REPLY


def test_log_for_stream_contains_reply(client, log_file):
    client.post("/v1/chat/completions", json={
        "stream": True, "messages": [{"role": "user", "content": "hi"}],
    })
    lines = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()]
    assert lines[-1]["stream"] is True
    assert lines[-1]["reply"] == server.AUTO_REPLY


def test_cors_headers(client):
    pre = client.options(CHAT_ENDPOINT, headers={
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
    })
    assert pre.status_code in (200, 204)
    assert pre.headers.get("Access-Control-Allow-Origin") in ("*", "http://localhost:3000")


def test_health(client):
    body = client.get("/health").get_json()
    assert body["status"] == "ok"
    assert body["waiting_for_input"] == 0


# ---------------------------------------------------------------------------
# 终端输入解析（多行 + 结束标记）
# ---------------------------------------------------------------------------


def test_read_human_reply_multiline(monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", None)
    monkeypatch.setattr(server.sys, "stdin", io.StringIO("第一行\n第二行\n.\n第三行\n"))
    assert server.read_human_reply(1, stream=False) == "第一行\n第二行"


def test_read_human_reply_eof(monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", None)
    monkeypatch.setattr(server.sys, "stdin", io.StringIO("只有一行且没有结束标记"))
    assert server.read_human_reply(2, stream=False) == "只有一行且没有结束标记"


def test_read_human_reply_without_marker_keeps_all(monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", None)
    monkeypatch.setattr(server, "REPLY_END_MARKER", "END")
    monkeypatch.setattr(server.sys, "stdin", io.StringIO("a\nb\nEND\nc\n"))
    assert server.read_human_reply(3, stream=False) == "a\nb"


@pytest.mark.parametrize("content,expect_notes", [
    ("纯字符串", 0),
    ([{"type": "text", "text": "hi"}], 0),
    ([{"type": "image_url", "image_url": {"url": "http://a/b.png"}}], 1),
])
def test_flatten_content(content, expect_notes):
    text, notes = server.flatten_content(content)
    assert len(notes) == expect_notes
