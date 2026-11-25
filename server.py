#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Manual API Gateway — 本地 OpenAI 兼容代理服务器（人工回复版）。

把 OpenAI 兼容客户端（DeepTutor / dsh / 各类 Agent 框架）发往远端模型的请求
接住、打印到终端，由人阅读后手写回复，再按 OpenAI 标准格式回给客户端。

Endpoints:
    POST /v1/chat/completions   # 对话（支持 stream=true 的 SSE）
    POST /v1/embeddings         # 确定性伪向量（可选维度）
    GET  /v1/models             # 模型列表
    GET  /v1/models/<id>        # 单个模型信息
    GET  /health                # 健康检查

Design notes:
    * 服务端不设读超时：HTTP 协议本身没有强制读超时，只要不返回，连接就挂起。
      真正的超时在客户端，请把客户端超时调到 >= 3600s。
    * 流式请求在等待人工输入期间发送 SSE 注释心跳（": keepalive"），
      防止客户端或中间代理因长时间无数据而断开。
    * 所有请求串行化（单把锁），保证同一时刻只有一个人在终端上输入。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sys
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from dotenv import load_dotenv  # 可选依赖，缺失也能运行

    load_dotenv()
except Exception:  # pragma: no cover - dotenv 只是便利功能
    pass

from flask import Flask, Response, jsonify, request, stream_with_context
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

# ---------------------------------------------------------------------------
# 配置 / Configuration
# ---------------------------------------------------------------------------

HOST: str = os.getenv("MAG_HOST", "127.0.0.1")
PORT: int = int(os.getenv("MAG_PORT", "8000"))
MODEL_NAME: str = os.getenv("MAG_MODEL", "manual-gpt-4o")
EMBED_MODEL: str = os.getenv("MAG_EMBED_MODEL", "manual-embedding")
EMBED_DIM: int = int(os.getenv("MAG_EMBED_DIM", "1536"))
BASE_DIR: str = os.path.dirname(os.path.abspath(__file__))
LOG_DIR: str = os.getenv("MAG_LOG_DIR", os.path.join(BASE_DIR, "logs"))
# 回复方式：file = 写文件交换（推荐给"网页 AI"工作流）；terminal = 终端 input
REPLY_MODE: str = os.getenv("MAG_REPLY_MODE", "file").strip().lower()
EXCHANGE_DIR: str = os.getenv("MAG_EXCHANGE_DIR", os.path.join(BASE_DIR, "exchange"))
REQUEST_DIR: str = os.path.join(EXCHANGE_DIR, "requests")
REPLY_DIR: str = os.path.join(EXCHANGE_DIR, "replies")
PROCESSED_DIR: str = os.path.join(EXCHANGE_DIR, "processed")
REPLY_END_MARKER: str = os.getenv("MAG_REPLY_END", ".")
HEARTBEAT_SEC: float = float(os.getenv("MAG_HEARTBEAT", "15"))
STREAM_CHUNK_SIZE: int = int(os.getenv("MAG_STREAM_CHUNK", "24"))
# 测试 / CI 用：设置后不再读标准输入，直接返回这段文本
AUTO_REPLY: Optional[str] = os.getenv("MAG_AUTO_REPLY")
# 终端展示时单条 message 最多打印多少字符（0 表示不截断）
DISPLAY_LIMIT: int = int(os.getenv("MAG_DISPLAY_LIMIT", "0"))

SERVER_START = time.time()
REQ_SEQ = 0
SEQ_LOCK = threading.Lock()
INPUT_LOCK = threading.Lock()  # 人工输入串行化
WAITING = 0
WAITING_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}}, supports_credentials=False)


# ---------------------------------------------------------------------------
# 小工具 / Helpers
# ---------------------------------------------------------------------------


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def next_seq() -> int:
    global REQ_SEQ
    with SEQ_LOCK:
        REQ_SEQ += 1
        return REQ_SEQ


def eden(*args: Any) -> None:
    """安全打印 / print that never breaks the request."""
    try:
        print(*args, flush=True)
    except Exception:  # pragma: no cover
        pass


def oai_error(message: str, status: int = 400, err_type: str = "invalid_request_error",
              code: Optional[str] = None) -> Tuple[Response, int]:
    payload = {
        "error": {
            "message": message,
            "type": err_type,
            "param": None,
            "code": code or err_type,
        }
    }
    return jsonify(payload), status


def new_completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex[:24]


def text_len(s: str) -> int:
    return len(s)


def estimate_prompt_tokens(messages: Any) -> int:
    """粗估 prompt tokens：1 token ≈ 4 字符，至少 1。"""
    if not isinstance(messages, list):
        return 1
    chars = 0
    for m in messages:
        if isinstance(m, dict):
            try:
                chars += len(str(m.get("content", "")))
            except Exception:
                pass
    return max(1, chars // 4)


def flatten_content(content: Any) -> Tuple[str, List[str]]:
    """把 OpenAI 的 content 转成可打印文本。

    返回 (可读文本, 非文本片段描述列表)。兼容 str / list[parts] / None。
    """
    notes: List[str] = []
    if content is None:
        return "", notes
    if isinstance(content, str):
        return content, notes
    if isinstance(content, (int, float)):
        return str(content), notes
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
                continue
            if not isinstance(part, dict):
                chunks.append(str(part))
                continue
            ptype = part.get("type", "unknown")
            if ptype in ("text", "input_text", "output_text"):
                chunks.append(str(part.get("text", "")))
            elif ptype in ("image_url", "input_image", "image"):
                url = part.get("image_url") or part.get("url") or ""
                if isinstance(url, dict):
                    url = url.get("url", "")
                notes.append(f"[image] {str(url)[:80]}")
            elif ptype == "input_audio":
                notes.append("[audio]")
            else:
                chunks.append(str(part.get("text", "")) or f"[{ptype}]")
        return "\n".join(chunks), notes
    return str(content), notes


def describe_role(role: str) -> str:
    return (role or "unknown")[:10].ljust(10)


def print_request(idx: int, path: str, body: Dict[str, Any], client_ip: str, queue_len: int) -> None:
    """把一次请求完整、清晰地打印到终端。"""
    model = body.get("model", "-")
    stream = bool(body.get("stream"))
    eden("")
    eden("=" * 78)
    head = f"[{now_str()}] #{idx} POST {path}  model={model}  stream={stream}  from={client_ip}"
    if queue_len > 0:
        head += f"  (排队 {queue_len})"
    eden(head)

    extra = {k: v for k, v in body.items() if k not in ("messages", "model", "stream", "input")}
    if extra:
        try:
            eden("params: " + json.dumps(extra, ensure_ascii=False)[:400])
        except Exception:
            pass

    messages = body.get("messages")
    if isinstance(messages, list):
        eden(f"messages: {len(messages)} 条")
        eden("-" * 78)
        total = 0
        for i, msg in enumerate(messages):
            if not isinstance(msg, dict):
                eden(f"  #{i} <非标准 message: {str(msg)[:100]}>")
                continue
            role = str(msg.get("role", "?"))
            text, notes = flatten_content(msg.get("content"))
            total += len(text)
            shown = text
            if DISPLAY_LIMIT > 0 and len(shown) > DISPLAY_LIMIT:
                shown = shown[:DISPLAY_LIMIT] + f" …(+{len(text) - DISPLAY_LIMIT} chars)"
            eden(f"  [{i}] {describe_role(role)} ({len(text)} chars)")
            for line in shown.splitlines() or [""]:
                eden("      | " + line)
            for note in notes:
                eden("      | " + note)
            if msg.get("tool_calls"):
                names = []
                for tc in msg.get("tool_calls") or []:
                    try:
                        names.append(tc["function"]["name"])
                    except Exception:
                        names.append(str(tc)[:40])
                eden(f"      (tool_calls: {', '.join(names)})")
            if msg.get("tool_call_id"):
                eden(f"      (tool_call_id: {msg.get('tool_call_id')})")
        eden("-" * 78)
        eden(f"messages 总文本长度: {total} chars")

    tools = body.get("tools")
    if tools:
        names = []
        for t in tools:
            try:
                names.append(t["function"]["name"])
            except Exception:
                names.append("?")
        eden(f"tools: {len(tools)} 个 -> {', '.join(names)[:300]}")


def read_stdin_reply(idx: int, stream: bool) -> str:
    """阻塞读取多行人工回复。单独一行 '.' 结束（可配置）。"""
    if AUTO_REPLY is not None:
        eden(f"[auto-reply] MAG_AUTO_REPLY 已设置，直接返回 {len(AUTO_REPLY)} chars")
        return AUTO_REPLY

    eden("-" * 78)
    eden(f"[#{idx}] 请输入回复（多行；单独一行 {REPLY_END_MARKER} 结束；空行直接 {REPLY_END_MARKER} 表示空回复）")
    eden('        需要工具调用时写一行：TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}')
    lines: List[str] = []
    while True:
        try:
            line = sys.stdin.readline()
        except (KeyboardInterrupt, EOFError):  # pragma: no cover
            eden("\n[!] 输入中断，返回空回复")
            break
        if line == "":  # EOF
            break
        s = line.rstrip("\n")
        if s == REPLY_END_MARKER:
            break
        lines.append(s)
    reply = "\n".join(lines).strip("\n")
    eden(f"[#{idx}] 回复长度 {len(reply)} chars")
    return reply


TOOLCALL_PREFIX = "toolcall:"


# ---------------------------------------------------------------------------
# 文件交换模式 / File exchange mode
# ---------------------------------------------------------------------------

REPLY_TEMPLATE = """<!--
把网页 AI 的回复粘贴到这一行下面，然后保存本文件，网关就会自动取走并回给客户端。
- 不要把这一整段注释删掉也没关系，网关会忽略 HTML 注释
- 只写一行 . 表示"空回复"
- 需要工具调用：单独写一行  TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
- 保存后本文件会被移动到 exchange/processed/ 存档
-->
"""


def ensure_exchange_layout() -> None:
    """建好 exchange/ 目录结构与说明文件（幂等）。"""
    try:
        os.makedirs(REQUEST_DIR, exist_ok=True)
        os.makedirs(REPLY_DIR, exist_ok=True)
        os.makedirs(PROCESSED_DIR, exist_ok=True)
        readme = os.path.join(EXCHANGE_DIR, "README.md")
        if not os.path.exists(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(
                    "# exchange/ 文件交换目录\n\n"
                    "网关把每个请求写成 `requests/NNNN-request.md`，你把这份文件丢给网页 AI。\n\n"
                    "在 `replies/NNNN-reply.md` 里粘贴 AI 的回答并保存，网关取走后会把它移到 `processed/`。\n\n"
                    "- 只看请求：`requests/`\n"
                    "- 写回复：`replies/`\n"
                    "- 已处理存档：`processed/`\n"
                )
    except Exception as exc:  # pragma: no cover
        eden(f"[!] 初始化 exchange/ 失败: {exc}")


def _seq_tag(idx: int) -> str:
    return f"{idx:04d}"


def request_file_path(idx: int) -> str:
    return os.path.join(REQUEST_DIR, f"{_seq_tag(idx)}-request.md")


def reply_file_path(idx: int) -> str:
    return os.path.join(REPLY_DIR, f"{_seq_tag(idx)}-reply.md")


def _strip_html_comments(text: str) -> str:
    import re
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def read_text_smart(path: str) -> str:
    """兼容 UTF-8(BOM) / GBK（Windows 记事本有时存成 ANSI）。"""
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def render_request_markdown(idx: int, body: Dict[str, Any], stream: bool) -> str:
    """把请求渲染成一份可以直接丢给网页 AI 的 Markdown。"""
    lines: List[str] = []
    lines.append(f"# 会话请求 #{_seq_tag(idx)}")
    lines.append("")
    lines.append(f"- 时间：{now_str()}")
    lines.append(f"- 模型：{body.get('model', MODEL_NAME)}")
    lines.append(f"- 流式：{stream}")
    params = {k: v for k, v in body.items() if k not in ("messages", "model", "stream", "tools")}
    if params:
        try:
            lines.append(f"- 参数：`{json.dumps(params, ensure_ascii=False)}`")
        except Exception:
            pass
    lines.append("")

    messages = body.get("messages") or []
    lines.append(f"## 上下文（{len(messages)} 条）")
    lines.append("")
    total_chars = 0
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            lines.append(f"### [{i}] 非标准消息")
            lines.append("```")
            lines.append(str(msg)[:500])
            lines.append("```")
            continue
        role = str(msg.get("role", "?"))
        text, notes = flatten_content(msg.get("content"))
        total_chars += len(text)
        lines.append(f"### [{i}] {role}（{len(text)} chars）")
        lines.append("")
        lines.append(text if text else "_（无文本内容）_")
        lines.append("")
        for note in notes:
            lines.append(f"> {note}")
        if msg.get("tool_calls"):
            names = []
            for tc in msg.get("tool_calls") or []:
                try:
                    names.append(tc["function"]["name"])
                except Exception:
                    names.append("?")
            lines.append(f"> 上一轮工具调用：{', '.join(names)}")
        if msg.get("tool_call_id"):
            lines.append(f"> tool_call_id: {msg.get('tool_call_id')}")
        lines.append("")

    tools = body.get("tools")
    if tools:
        lines.append("## 可用工具")
        lines.append("")
        for t in tools:
            try:
                fn = t["function"]
                lines.append(f"- `{fn.get('name')}`：{fn.get('description', '')}")
            except Exception:
                lines.append(f"- `{str(t)[:80]}`")
        lines.append("")
        lines.append('如果你判断需要调用工具，请在回复里单独写一行：`TOOLCALL: {"name":"工具名","arguments":{...}}`；可写多行。')
        lines.append("")

    lines.append("## 任务")
    lines.append("")
    lines.append("请以 **assistant** 的身份，针对最后一条 user 消息给出回复。直接输出回答正文即可。")
    lines.append("")
    return "\n".join(lines)


def write_request_file(idx: int, body: Dict[str, Any], stream: bool) -> str:
    ensure_exchange_layout()
    path = request_file_path(idx)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(render_request_markdown(idx, body, stream))
    except Exception as exc:  # pragma: no cover
        eden(f"[!] 写请求文件失败: {exc}")
    return path


def wait_for_file_reply(idx: int, stream: bool) -> str:
    """轮询 replies/NNNN-reply.md，文件一保存就把内容当作回复。"""
    ensure_exchange_layout()
    path = reply_file_path(idx)
    try:
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(REPLY_TEMPLATE)
    except Exception as exc:  # pragma: no cover
        eden(f"[!] 创建回复模板失败: {exc}")

    eden(f"[#{idx}] 回复文件：{path}")
    eden(f"[#{idx}] 把网页 AI 的回答粘进去并保存；只写一行 {REPLY_END_MARKER} 表示空回复")

    started = time.time()
    last_notice = started
    while True:
        try:
            if os.path.exists(path):
                body = _strip_html_comments(read_text_smart(path)).strip()
                if body:
                    if body == REPLY_END_MARKER:
                        body = ""
                    try:
                        os.makedirs(PROCESSED_DIR, exist_ok=True)
                        archive = os.path.join(PROCESSED_DIR, f"{_seq_tag(idx)}-reply.md")
                        os.replace(path, archive)
                    except Exception:  # pragma: no cover
                        pass
                    eden(f"[#{idx}] 收到文件回复（{len(body)} chars），已存档到 processed/")
                    return body
        except Exception as exc:  # pragma: no cover
            eden(f"[!] 读回复文件失败: {exc}")

        if time.time() - last_notice > 60:
            eden(f"[#{idx}] 仍在等待 {os.path.basename(path)} …")
            last_notice = time.time()
        time.sleep(0.4)


def read_human_reply(idx: int, stream: bool = False) -> str:
    """统一的取回复入口：自动回复 / 文件模式 / 终端模式。"""
    if AUTO_REPLY is not None:
        eden(f"[auto-reply] MAG_AUTO_REPLY 已设置，直接返回 {len(AUTO_REPLY)} chars")
        return AUTO_REPLY
    if REPLY_MODE == "file":
        return wait_for_file_reply(idx, stream)
    return read_stdin_reply(idx, stream)


def parse_human_reply(reply: str) -> Tuple[str, List[Dict[str, Any]]]:
    """把人工回复里的工具调用行解析出来。

    语法（每行一个，行内大小写不敏感）：
        TOOLCALL: {"name": "read_file", "arguments": {"path": "README.md"}}

    非 TOOLCALL 行原样拼成正文；解析失败的行也按正文处理，绝不报错。
    """
    content_lines: List[str] = []
    calls: List[Dict[str, Any]] = []
    for line in reply.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith(TOOLCALL_PREFIX):
            raw = stripped[len(TOOLCALL_PREFIX):].strip()
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                content_lines.append(line)
                continue
            if not isinstance(obj, dict) or not obj.get("name"):
                content_lines.append(line)
                continue
            args = obj.get("arguments", {})
            if not isinstance(args, str):
                args = json.dumps(args, ensure_ascii=False)
            calls.append({
                "id": "call_" + uuid.uuid4().hex[:20],
                "type": "function",
                "function": {"name": str(obj["name"]), "arguments": args},
            })
        else:
            content_lines.append(line)
    content = "\n".join(content_lines).strip("\n")
    return content, calls


def announce_tool_calls(idx: int, calls: List[Dict[str, Any]]) -> None:
    if not calls:
        return
    names = ", ".join(c["function"]["name"] for c in calls)
    eden(f"[#{idx}] 解析到 {len(calls)} 个 tool_call -> {names}")


def write_log(record: Dict[str, Any]) -> None:
    """追加一行 JSONL 审计日志，失败不影响请求。"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, "requests.jsonl")
        line = json.dumps(record, ensure_ascii=False)
        with LOG_LOCK:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as exc:  # pragma: no cover
        eden(f"[!] 写日志失败: {exc}")


def enter_input_section() -> int:
    """占住人工输入通道，返回当前排队人数。"""
    global WAITING
    with WAITING_LOCK:
        WAITING += 1
        queued = WAITING - 1
    return queued


def leave_input_section() -> None:
    global WAITING
    with WAITING_LOCK:
        WAITING = max(0, WAITING - 1)


# ---------------------------------------------------------------------------
# Embedding：基于 SHA-256 的确定性伪向量
# ---------------------------------------------------------------------------


def _hash_floats(seed: bytes, n: int) -> List[float]:
    floats: List[float] = []
    counter = 0
    while len(floats) < n:
        digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        for off in range(0, len(digest), 4):
            u = int.from_bytes(digest[off:off + 4], "big") / 2 ** 32
            floats.append(u * 2.0 - 1.0)
        counter += 1
    return floats[:n]


def pseudo_embedding(text: str, dim: int) -> List[float]:
    """同一文本永远得到同一向量；维度可配置；L2 归一化。"""
    vec = _hash_floats(hashlib.sha256(text.encode("utf-8")).digest(), dim)
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 8) for v in vec]


def normalize_embedding_input(raw: Any) -> List[str]:
    """input 可以是 str、str 列表、token id 列表。"""
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        out: List[str] = []
        for item in raw:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, list):  # token ids -> 用 repr 稳定化
                out.append("tokens:" + ",".join(str(x) for x in item))
            elif isinstance(item, (int, float)):
                out.append("token:" + str(item))
            else:
                out.append(json.dumps(item, ensure_ascii=False, sort_keys=True))
        return out
    return [str(raw)]


# ---------------------------------------------------------------------------
# 路由 / Routes
# ---------------------------------------------------------------------------


@app.get("/")
def index() -> Response:
    return jsonify({
        "service": "manual-api-gateway",
        "version": "1.0.0",
        "model": MODEL_NAME,
        "embedding_model": EMBED_MODEL,
        "embedding_dim": EMBED_DIM,
        "uptime_sec": round(time.time() - SERVER_START, 1),
        "endpoints": [
            "POST /v1/chat/completions",
            "POST /v1/embeddings",
            "GET /v1/models",
            "GET /v1/models/<id>",
            "GET /health",
        ],
    })


@app.get("/health")
def health() -> Response:
    with WAITING_LOCK:
        waiting = WAITING
    return jsonify({"status": "ok", "waiting_for_input": waiting,
                    "uptime_sec": round(time.time() - SERVER_START, 1)})


def model_ids() -> List[str]:
    raw = os.getenv("MAG_MODELS", "")
    if raw.strip():
        ids = [m.strip() for m in raw.split(",") if m.strip()]
    else:
        ids = [MODEL_NAME, "gpt-4o", "gpt-4o-mini", EMBED_MODEL]
    seen: List[str] = []
    for i in ids:
        if i not in seen:
            seen.append(i)
    return seen


@app.get("/v1/models")
def list_models() -> Response:
    created = int(SERVER_START)
    data = [{
        "id": mid,
        "object": "model",
        "created": created,
        "owned_by": "manual-gateway",
    } for mid in model_ids()]
    return jsonify({"object": "list", "data": data})


@app.get("/v1/models/<path:model_id>")
def retrieve_model(model_id: str) -> Response:
    if model_id not in model_ids():
        return oai_error(f"The model '{model_id}' does not exist", 404, "invalid_request_error", "model_not_found")
    return jsonify({"id": model_id, "object": "model", "created": int(SERVER_START),
                    "owned_by": "manual-gateway"})


@app.post("/v1/embeddings")
def embeddings() -> Response:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return oai_error("Request body must be a JSON object.")
    inputs = normalize_embedding_input(body.get("input", ""))
    if not inputs:
        return oai_error("'input' cannot be empty.")

    idx = next_seq()
    model = body.get("model", EMBED_MODEL)
    eden("")
    eden("=" * 78)
    eden(f"[{now_str()}] #{idx} POST /v1/embeddings  model={model}  inputs={len(inputs)}  dim={EMBED_DIM}")
    for i, text in enumerate(inputs[:5]):
        preview = text if len(text) <= 120 else text[:120] + "…"
        eden(f"  [{i}] {len(text)} chars | {preview}")
    if len(inputs) > 5:
        eden(f"  … 另有 {len(inputs) - 5} 条")

    vectors = [pseudo_embedding(t, EMBED_DIM) for t in inputs]
    prompt_tokens = sum(max(1, len(t) // 4) for t in inputs)
    payload = {
        "object": "list",
        "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
        "model": model,
        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
    }
    write_log({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "id": idx,
        "endpoint": "/v1/embeddings",
        "model": model,
        "inputs": len(inputs),
        "dim": EMBED_DIM,
        "texts": inputs,
        "client": request.remote_addr,
    })
    return jsonify(payload)


def build_messages_record(messages: Any) -> List[Dict[str, Any]]:
    """日志里保留原始结构，但把多模态 content 转成可读文本。"""
    out: List[Dict[str, Any]] = []
    if not isinstance(messages, list):
        return out
    for msg in messages:
        if not isinstance(msg, dict):
            out.append({"raw": str(msg)[:200]})
            continue
        text, notes = flatten_content(msg.get("content"))
        out.append({
            "role": msg.get("role"),
            "content": text,
            "non_text": notes,
            "tool_call_id": msg.get("tool_call_id"),
            "tool_calls": msg.get("tool_calls"),
        })
    return out


@app.post("/v1/chat/completions")
def chat_completions() -> Response:
    started = time.time()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return oai_error("Request body must be a JSON object.")
    if "messages" not in body or not isinstance(body.get("messages"), list):
        return oai_error("'messages' is required and must be an array.")

    idx = next_seq()
    queue_len = enter_input_section()
    model = body.get("model", MODEL_NAME)
    stream = bool(body.get("stream"))
    completion_id = new_completion_id()
    created = int(time.time())
    client_ip = request.remote_addr or "-"

    print_request(idx, "/v1/chat/completions", body, client_ip, queue_len)
    if REPLY_MODE == "file":
        req_path = write_request_file(idx, body, stream)
        eden(f"[#{idx}] 请求文件：{req_path}")
        eden(f"[#{idx}] 把上面这个 .md 文件整份丢给网页 AI，然后把它的回答粘进对应的回复文件")

    try:
        if stream:
            return stream_chat(idx, body, model, completion_id, created, started, client_ip)
        return blocking_chat(idx, body, model, completion_id, created, started, client_ip)
    except Exception as exc:  # NF5: 任何异常都不能让服务崩掉
        leave_input_section()
        eden(f"[!] #{idx} 处理异常: {exc!r}")
        return oai_error(f"Gateway internal error: {exc}", 500, "server_error", "internal_error")


def blocking_chat(idx: int, body: Dict[str, Any], model: str, completion_id: str,
                  created: int, started: float, client_ip: str) -> Response:
    reply = _locked_reply(idx, stream=False)
    content, calls = parse_human_reply(reply)
    announce_tool_calls(idx, calls)
    message: Dict[str, Any] = {"role": "assistant", "content": content}
    finish_reason = "stop"
    if calls:
        message = {"role": "assistant", "content": content or None, "tool_calls": calls}
        finish_reason = "tool_calls"
    prompt_tokens = estimate_prompt_tokens(body.get("messages"))
    completion_tokens = max(1, len(reply) // 4)
    payload = {
        "id": completion_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "logprobs": None,
            "finish_reason": finish_reason,
        }],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
    _finish_request(idx, body, model, completion_id, "/v1/chat/completions", reply,
                    started, client_ip, stream=False)
    return jsonify(payload)


def _locked_reply(idx: int, stream: bool) -> str:
    """文件模式各请求互不阻塞；终端模式才需要串行化输入。"""
    try:
        if REPLY_MODE == "file":
            return read_human_reply(idx, stream=stream)
        with INPUT_LOCK:
            return read_human_reply(idx, stream=stream)
    finally:
        leave_input_section()


def stream_chat(idx: int, body: Dict[str, Any], model: str, completion_id: str,
                created: int, started: float, client_ip: str) -> Response:
    """SSE 流式返回；等待人工输入时发心跳注释，避免客户端断开。"""
    holder: Dict[str, Any] = {"reply": None, "error": None, "logged": False}

    def finalize() -> None:
        """回复一到手就落日志：即使客户端中途断开，记录也能保留。"""
        if holder["logged"]:
            return
        holder["logged"] = True
        _finish_request(idx, body, model, completion_id, "/v1/chat/completions",
                        holder["reply"] or "", started, client_ip, stream=True)

    def worker() -> None:
        try:
            holder["reply"] = _locked_reply(idx, stream=True)
        except Exception as exc:  # pragma: no cover
            holder["error"] = exc
        finally:
            finalize()

    if AUTO_REPLY is not None:
        holder["reply"] = AUTO_REPLY
        leave_input_section()
        finalize()
    else:
        threading.Thread(target=worker, daemon=True).start()

    include_usage = False
    so = body.get("stream_options")
    if isinstance(so, dict):
        include_usage = bool(so.get("include_usage"))

    def gen() -> Iterable[str]:
        def chunk(delta: Dict[str, Any], finish: Optional[str] = None) -> str:
            obj = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish}],
            }
            return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"

        reply: str = ""
        try:
            yield chunk({"role": "assistant", "content": ""})

            # 等待人工输入期间发送心跳
            while holder["reply"] is None and holder["error"] is None:
                yield ": keepalive\n\n"
                time.sleep(HEARTBEAT_SEC)

            if holder["error"] is not None:
                err = {"error": {"message": f"Gateway error: {holder['error']}", "type": "server_error"}}
                yield "data: " + json.dumps(err, ensure_ascii=False) + "\n\n"
                yield "data: [DONE]\n\n"
                return

            reply = holder["reply"] or ""
            content, calls = parse_human_reply(reply)
            announce_tool_calls(idx, calls)
            # 按固定长度切片，模拟逐 token 输出
            step = max(1, STREAM_CHUNK_SIZE)
            for i in range(0, len(content), step):
                yield chunk({"content": content[i:i + step]})
                time.sleep(0.01)
            if calls:
                for i, call in enumerate(calls):
                    yield chunk({"tool_calls": [{
                        "index": i,
                        "id": call["id"],
                        "type": "function",
                        "function": call["function"],
                    }]})
                yield chunk({}, finish="tool_calls")
            else:
                yield chunk({}, finish="stop")
            if include_usage:
                usage_obj = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [],
                    "usage": {
                        "prompt_tokens": estimate_prompt_tokens(body.get("messages")),
                        "completion_tokens": max(1, len(reply) // 4),
                        "total_tokens": estimate_prompt_tokens(body.get("messages")) + max(1, len(reply) // 4),
                    },
                }
                yield "data: " + json.dumps(usage_obj, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            finalize()

    resp = Response(stream_with_context(gen()), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Connection"] = "keep-alive"
    return resp


def _finish_request(idx: int, body: Dict[str, Any], model: str, completion_id: str,
                    endpoint: str, reply: str, started: float, client_ip: str,
                    stream: bool, log_reply: bool = True) -> None:
    _content, tool_calls = parse_human_reply(reply)
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "id": idx,
        "completion_id": completion_id,
        "endpoint": endpoint,
        "model": model,
        "stream": stream,
        "client": client_ip,
        "messages": build_messages_record(body.get("messages")),
        "params": {k: v for k, v in body.items() if k not in ("messages", "model", "stream")},
        "duration_ms": int((time.time() - started) * 1000),
    }
    if tool_calls:
        record["tool_calls"] = [
            {"name": c["function"]["name"], "arguments": c["function"]["arguments"]}
            for c in tool_calls
        ]
    if log_reply:
        record["reply"] = reply
    write_log(record)
    eden(f"[#{idx}] 已返回 {'SSE' if stream else 'JSON'}，耗时 {record['duration_ms']} ms")
    eden("=" * 78)


@app.errorhandler(Exception)
def handle_any_error(exc: Exception) -> Tuple[Response, int]:
    """HTTP 异常（404/405 等）按原状态码返回，其余才记内部错误。"""
    if isinstance(exc, HTTPException):
        status = exc.code or 400
        return oai_error(f"{status} {exc.name}: {exc.description}", status,
                         "invalid_request_error", "http_error")
    eden(f"[!] 未捕获异常: {exc!r}")  # pragma: no cover
    return oai_error(f"Gateway internal error: {exc}", 500, "server_error", "internal_error")


def main() -> None:
    banner = f"""
╔════════════════════════════════════════════════════════════════════╗
║  Manual API Gateway  v1.0.0  ·  本地 OpenAI 兼容代理（人工回复）   ║
╚════════════════════════════════════════════════════════════════════╝
  服务地址 : http://{HOST}:{PORT}/v1
  模型名   : {MODEL_NAME}
  Embedding: {EMBED_MODEL}  (dim={EMBED_DIM})
  回复方式 : {REPLY_MODE}（file = exchange/ 文件交换，terminal = 终端输入）
  文件交换 : {REQUEST_DIR}
             {REPLY_DIR}
  日志     : {os.path.join(LOG_DIR, "requests.jsonl")}
  结束标记 : 单独一行 "{REPLY_END_MARKER}" 提交回复（EOF / Ctrl-D 也可以）
  提示     : 服务端不设超时；请把客户端 timeout 调到 >= 3600s
"""
    eden(banner)
    ensure_exchange_layout()
    # 默认关闭 Werkzeug 的访问日志，避免打断人工阅读请求内容；MAG_ACCESS_LOG=1 可打开
    if os.getenv("MAG_ACCESS_LOG", "0") != "1":
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host=HOST, port=PORT, threaded=True, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
