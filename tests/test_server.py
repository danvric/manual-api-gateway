"""server.py 的接口级测试。全部离线运行，不需要真实网络或人工输入。"""

import io
import json
from typing import Any, Dict, List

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


# ---------------------------------------------------------------------------
# 人工构造 tool_calls
# ---------------------------------------------------------------------------


def test_parse_human_reply_plain_text():
    content, calls = server.parse_human_reply("普通回复\n第二行")
    assert content == "普通回复\n第二行"
    assert calls == []


def test_parse_human_reply_with_toolcall():
    reply = '先看一下文件。\nTOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}'
    content, calls = server.parse_human_reply(reply)
    assert content == "先看一下文件。"
    assert len(calls) == 1
    call = calls[0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "read_file"
    assert json.loads(call["function"]["arguments"]) == {"path": "README.md"}
    assert call["id"].startswith("call_")


def test_parse_human_reply_two_calls_and_bad_json():
    reply = ('TOOLCALL: {"name":"a","arguments":{"x":1}}\n'
             'TOOLCALL: not-json\n'
             'toolcall: {"name":"b","arguments":"raw-string"}')
    content, calls = server.parse_human_reply(reply)
    assert [c["function"]["name"] for c in calls] == ["a", "b"]
    assert calls[1]["function"]["arguments"] == "raw-string"
    assert content == "TOOLCALL: not-json"


def test_chat_tool_calls_non_stream(client, monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY",
                        'TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}')
    resp = client.post(CHAT_ENDPOINT, json={
        "model": "m", "messages": [{"role": "user", "content": "读文件"}],
        "tools": [{"type": "function", "function": {"name": "read_file"}}],
    })
    body = resp.get_json()
    msg = body["choices"][0]["message"]
    assert msg["content"] is None
    assert msg["tool_calls"][0]["function"]["name"] == "read_file"
    assert body["choices"][0]["finish_reason"] == "tool_calls"


def test_chat_tool_calls_stream(client, monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY",
                        'TOOLCALL: {"name":"run_shell","arguments":{"cmd":"ls"}}')
    resp = client.post(CHAT_ENDPOINT, json={
        "stream": True, "messages": [{"role": "user", "content": "跑命令"}],
    })
    events, _ = parse_sse(resp.get_data(as_text=True))
    objs = [json.loads(e) for e in events[:-1]]
    tc = [o["choices"][0]["delta"]["tool_calls"] for o in objs
          if o["choices"] and o["choices"][0]["delta"].get("tool_calls")]
    assert tc and tc[0][0]["function"]["name"] == "run_shell"
    assert objs[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_log_records_tool_calls(client, log_file, monkeypatch):
    monkeypatch.setattr(server, "AUTO_REPLY", 'TOOLCALL: {"name":"f","arguments":{"a":1}}')
    client.post(CHAT_ENDPOINT, json={"messages": [{"role": "user", "content": "x"}]})
    lines = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()]
    assert lines[-1]["tool_calls"][0]["name"] == "f"


def test_unknown_route_is_404_json(client):
    """浏览器探 /favicon.ico 之类不应变成 500 或刷"未捕获异常"日志。"""
    resp = client.get("/favicon.ico")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["error"]["code"] == "http_error"
    assert "404" in body["error"]["message"]


def test_wrong_method_is_405(client):
    resp = client.get("/v1/chat/completions")
    assert resp.status_code == 405
    assert resp.get_json()["error"]["code"] == "http_error"



# ---------------------------------------------------------------------------
# 文件交换模式
# ---------------------------------------------------------------------------


@pytest.fixture()
def file_env(tmp_path, monkeypatch):
    exchange = tmp_path / "exchange"
    monkeypatch.setattr(server, "EXCHANGE_DIR", str(exchange))
    monkeypatch.setattr(server, "REQUEST_DIR", str(exchange / "requests"))
    monkeypatch.setattr(server, "REPLY_DIR", str(exchange / "replies"))
    monkeypatch.setattr(server, "PROCESSED_DIR", str(exchange / "processed"))
    monkeypatch.setattr(server, "REPLY_MODE", "file")
    monkeypatch.setattr(server, "AUTO_REPLY", None)
    return exchange


def _wait_for(cond, timeout=5.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_file_mode_returns_pasted_reply(file_env):
    import threading, time
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", server.wait_for_file_reply(1, False)), daemon=True)
    t.start()
    assert _wait_for(lambda: __import__("os").path.exists(server.reply_file_path(1)))
    reply_path = server.reply_file_path(1)
    with open(reply_path, "a", encoding="utf-8") as f:
        f.write("网页 AI 的回答\n第二行\n")
    t.join(5)
    assert box.get("r") == "网页 AI 的回答\n第二行"
    assert not __import__("os").path.exists(reply_path)          # 已移走
    assert (file_env / "processed" / "0001-reply.md").exists()    # 存档


def test_file_mode_dot_means_empty(file_env):
    import threading
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", server.wait_for_file_reply(2, False)), daemon=True)
    t.start()
    _wait_for(lambda: __import__("os").path.exists(server.reply_file_path(2)))
    with open(server.reply_file_path(2), "a", encoding="utf-8") as f:
        f.write(".\n")
    t.join(5)
    assert box.get("r") == ""


def test_file_mode_ignores_template_comment(file_env):
    assert server._strip_html_comments(server.REPLY_TEMPLATE).strip() == ""
    text = "<!-- 说明 -->\n真正的回复\n<!-- 尾注 -->"
    assert server._strip_html_comments(text).strip() == "真正的回复"


def test_request_markdown_contains_context_and_hint(file_env):
    body = {
        "model": "manual-gpt-4o",
        "messages": [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": [{"type": "text", "text": "看图"},
                                          {"type": "image_url", "image_url": {"url": "http://a/b.png"}}]},
        ],
        "tools": [{"type": "function", "function": {"name": "read_file", "description": "读文件"}}],
    }
    path = server.write_request_file(3, body, True)
    text = open(path, encoding="utf-8").read()
    assert "# 会话请求 #0003" in text
    assert "system" in text and "你是助手" in text
    assert "[image] http://a/b.png" in text
    assert "read_file" in text and "TOOLCALL" in text
    assert "assistant" in text


def test_file_mode_end_to_end_http(file_env):
    """完整 HTTP 链路：请求文件生成 → 写回复文件 → 客户端拿到内容。"""
    import threading, os, time
    resp_box = {}
    server.app.config.update(TESTING=True)

    def call():
        with server.app.test_client() as c:
            resp_box["r"] = c.post(CHAT_ENDPOINT, json={
                "model": "m", "messages": [{"role": "user", "content": "文件模式测试"}],
            })

    t = threading.Thread(target=call, daemon=True)
    t.start()
    assert _wait_for(lambda: os.path.isdir(server.REQUEST_DIR)
                     and any(n.endswith("-request.md") for n in os.listdir(server.REQUEST_DIR)))
    req_name = sorted(n for n in os.listdir(server.REQUEST_DIR) if n.endswith("-request.md"))[-1]
    idx = int(req_name.split("-")[0])
    req_path = os.path.join(server.REQUEST_DIR, req_name)
    assert _wait_for(lambda: os.path.exists(server.reply_file_path(idx)))
    assert "文件模式测试" in open(req_path, encoding="utf-8").read()
    with open(server.reply_file_path(idx), "a", encoding="utf-8") as f:
        f.write("来自文件的回复")
    t.join(10)
    assert t.is_alive() is False
    assert resp_box["r"].get_json()["choices"][0]["message"]["content"] == "来自文件的回复"


# ---------------------------------------------------------------------------
# 上下文瘦身（确定性规则）
# ---------------------------------------------------------------------------


@pytest.fixture()
def clean_pending():
    server.PENDING.clear()
    yield
    server.PENDING.clear()


def _hist_messages(n: int) -> List[Dict[str, Any]]:
    msgs: List[Dict[str, Any]] = [{"role": "system", "content": "系统设定：你是助手。"}]
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        msgs.append({"role": role, "content": f"第 {i} 轮内容，" + "x" * 40})
    return msgs


def test_compress_keeps_system_and_recent_folds_early(monkeypatch, clean_pending):
    monkeypatch.setattr(server, "CONTEXT_MAX_CHARS", 200)
    monkeypatch.setattr(server, "RECENT_TURNS", 2)
    res = server.compress_messages(_hist_messages(6))
    assert res["compressed"] is True
    kept_idx = [e["index"] for e in res["kept"]]
    assert 0 in kept_idx                      # system 常驻
    assert 6 in kept_idx and 5 in kept_idx    # 最近两条保留
    folded_idx = [f["index"] for f in res["folded"]]
    assert 1 in folded_idx and 2 in folded_idx
    assert res["folded"][0]["preview"]


def test_compress_below_threshold_passthrough(monkeypatch, clean_pending):
    monkeypatch.setattr(server, "CONTEXT_MAX_CHARS", 100000)
    msgs = _hist_messages(4)
    res = server.compress_messages(msgs)
    assert res["compressed"] is False
    assert len(res["kept"]) == len(msgs)
    assert res["folded"] == []


def test_compress_truncates_long_tool_result(monkeypatch, clean_pending):
    monkeypatch.setattr(server, "CONTEXT_MAX_CHARS", 10)
    monkeypatch.setattr(server, "TOOL_RESULT_CHARS", 60)
    msgs = [{"role": "tool", "content": "y" * 200, "tool_call_id": "t1"}]
    res = server.compress_messages(msgs)
    assert res["compressed"] is True
    assert "省略" in res["kept"][0]["text"]
    assert len(res["kept"][0]["text"]) < 200


def test_compact_tools_collapse_schema(monkeypatch):
    monkeypatch.setattr(server, "TOOL_DESC_CHARS", 20)
    tools = [{"type": "function", "function": {
        "name": "run_cmd", "description": "执行命令行工具，" + "d" * 50,
        "parameters": {"type": "object",
                        "properties": {"cmd": {"type": "string"}, "cwd": {"type": "string"}},
                        "required": ["cmd"]}}}]
    out = server.compact_tools(tools)
    assert out[0]["name"] == "run_cmd"
    assert out[0]["args"] == ["cmd", "cwd"]
    assert "省略" in out[0]["description"]


def test_render_markdown_two_sections(monkeypatch, clean_pending):
    monkeypatch.setattr(server, "CONTEXT_MAX_CHARS", 100)
    body = {"model": "m", "messages": _hist_messages(6)}
    md = server.render_request_markdown(1, body, False)
    assert "最近对话" in md
    assert "早期历史（已折叠" in md


# ---------------------------------------------------------------------------
# 本地人工处理面板
# ---------------------------------------------------------------------------


def test_panel_page_and_empty_pending(client, clean_pending):
    r = client.get("/manual")
    assert r.status_code == 200
    assert "人工处理面板" in r.get_data(as_text=True)
    assert client.get("/api/manual/pending").get_json() == []


def test_panel_reply_channel_end_to_end(file_env, clean_pending):
    """面板提交作为第二条回复通道，worker 线程拿到面板回复并返回客户端。"""
    import threading
    resp_box: Dict[str, Any] = {}

    def call():
        with server.app.test_client() as c:
            resp_box["r"] = c.post(CHAT_ENDPOINT, json={
                "model": "m", "messages": [{"role": "user", "content": "面板通道测试"}],
            })

    t = threading.Thread(target=call, daemon=True)
    t.start()
    assert _wait_for(lambda: server.list_pending(True)
                     and server.list_pending(True)[0]["status"] == "waiting")
    entry = server.list_pending(True)[0]
    idx = entry["idx"]

    with server.app.test_client() as c:
        rd = c.get(f"/api/manual/request/{idx}")
        assert rd.status_code == 200
        assert "面板通道测试" in rd.get_json()["markdown"]
        pr = c.post("/api/manual/reply", json={"idx": idx, "reply": "来自面板的回复"})
    assert pr.status_code == 200
    t.join(10)
    assert t.is_alive() is False
    assert resp_box["r"].get_json()["choices"][0]["message"]["content"] == "来自面板的回复"
    assert server.list_pending(True)[0]["status"] == "replied"


def test_panel_reply_conflict_when_already_replied(client, clean_pending):
    server.register_pending(99, {"messages": []}, "m", False, "-")
    first = client.post("/api/manual/reply", json={"idx": 99, "reply": "第一次"})
    assert first.status_code == 200
    second = client.post("/api/manual/reply", json={"idx": 99, "reply": "第二次"})
    assert second.status_code == 409


def test_panel_reply_missing_idx(client, clean_pending):
    r = client.post("/api/manual/reply", json={"reply": "x"})
    assert r.status_code == 400
