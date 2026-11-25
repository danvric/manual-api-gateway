#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_client.py — 只用标准库的模拟客户端，用来给网关"喂请求"。

用法:
    python test_client.py                 # 一次非流式对话（默认）
    python test_client.py --stream        # 流式对话，打印 SSE 增量
    python test_client.py --embed         # 测 /v1/embeddings
    python test_client.py --models        # 测 /v1/models
    python test_client.py --all           # 依次跑 models / embed / chat / stream

也可以把它当作"Agent 模拟器"：--agent 会发送接近真实 Agent 框架的请求体
（system prompt + 多轮上下文 + tools），方便观察网关的终端打印效果。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:8000/v1"


def post(url: str, payload: dict, timeout: float) -> urllib.request.http.client.HTTPResponse:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer sk-manual"})
    return urllib.request.urlopen(req, timeout=timeout)


def get(url: str, timeout: float):
    return urllib.request.urlopen(url, timeout=timeout)


def chat_payload(model: str, message: str, stream: bool, agent: bool) -> dict:
    if not agent:
        return {
            "model": model,
            "messages": [{"role": "user", "content": message}],
            "stream": stream,
        }
    tools = [
        {"type": "function", "function": {
            "name": "read_file",
            "description": "读取工作区文件",
            "parameters": {"type": "object",
                           "properties": {"path": {"type": "string"}},
                           "required": ["path"]}}},
        {"type": "function", "function": {
            "name": "run_shell",
            "description": "执行 shell 命令",
            "parameters": {"type": "object",
                           "properties": {"cmd": {"type": "string"}},
                           "required": ["cmd"]}}},
    ]
    return {
        "model": model,
        "stream": stream,
        "temperature": 0.7,
        "max_tokens": 4096,
        "tools": tools,
        "messages": [
            {"role": "system", "content": (
                "You are a coding agent. You can inspect the workspace, run tests "
                "and edit files. Always explain your plan before acting.")},
            {"role": "user", "content": "帮我看一下这个仓库的结构，然后说明它做什么。"},
            {"role": "assistant", "content": "好的，我先列出目录。"},
            {"role": "user", "content": [
                {"type": "text", "text": "顺便看一下这张架构图。"},
                {"type": "image_url", "image_url": {"url": "https://example.com/arch.png"}},
            ]},
        ],
    }


def do_models(base: str, timeout: float) -> None:
    print("→ GET", base + "/models")
    with get(base + "/models", timeout) as resp:
        body = json.loads(resp.read())
    print("←", resp.status, "models:", [m["id"] for m in body.get("data", [])])


def do_embed(base: str, timeout: float, model: str) -> None:
    payload = {"model": model, "input": ["第一段文本", "第二段文本", "第一段文本"]}
    print("→ POST", base + "/embeddings")
    t0 = time.time()
    with post(base + "/embeddings", payload, timeout) as resp:
        body = json.loads(resp.read())
    vecs = [d["embedding"] for d in body.get("data", [])]
    print(f"← {resp.status} dim={len(vecs[0])} n={len(vecs)} 耗时={time.time()-t0:.2f}s")
    print("  相同文本向量一致:", vecs[0][:5] == vecs[2][:5], "（前 5 维）", vecs[0][:3])
    print("  L2 范数:", round(sum(v * v for v in vecs[0]) ** 0.5, 6))


def do_chat(base: str, timeout: float, model: str, message: str, agent: bool) -> None:
    payload = chat_payload(model, message, False, agent)
    print(f"→ POST {base}/chat/completions  (非流式，等你到终端输入回复…)")
    t0 = time.time()
    with post(base + "/chat/completions", payload, timeout) as resp:
        body = json.loads(resp.read())
    content = body["choices"][0]["message"]["content"]
    print(f"← {resp.status} 耗时={time.time()-t0:.1f}s id={body.get('id')}")
    print("--- 回复内容 ---")
    print(content)


def do_stream(base: str, timeout: float, model: str, message: str, agent: bool) -> None:
    payload = chat_payload(model, message, True, agent)
    print(f"→ POST {base}/chat/completions  (stream=true，等待回复期间会有 ': keepalive')")
    t0 = time.time()
    print("← 增量: ", end="", flush=True)
    with post(base + "/chat/completions", payload, timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith(":"):
                print("[heartbeat]", end=" ", flush=True)
                continue
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            for ch in obj.get("choices", []):
                piece = (ch.get("delta") or {}).get("content")
                if piece:
                    print(piece, end="", flush=True)
    print(f"\n← 流结束 耗时={time.time()-t0:.1f}s")


def main() -> int:
    ap = argparse.ArgumentParser(description="Manual API Gateway 模拟客户端")
    ap.add_argument("--base", default=DEFAULT_BASE, help="网关 base url")
    ap.add_argument("--model", default="manual-gpt-4o")
    ap.add_argument("--message", default="你好，请介绍一下你自己。")
    ap.add_argument("--timeout", type=float, default=3600, help="客户端超时（秒）")
    ap.add_argument("--stream", action="store_true", help="流式对话")
    ap.add_argument("--embed", action="store_true", help="测 embeddings")
    ap.add_argument("--models", action="store_true", help="测 models")
    ap.add_argument("--all", action="store_true", help="依次测全部")
    ap.add_argument("--agent", action="store_true", help="发送 Agent 风格的复杂请求体")
    args = ap.parse_args()

    try:
        if args.all:
            do_models(args.base, args.timeout)
            do_embed(args.base, args.timeout, args.model)
            do_chat(args.base, args.timeout, args.model, args.message, args.agent)
            do_stream(args.base, args.timeout, args.model, "再说一句流式的话。", args.agent)
        elif args.models:
            do_models(args.base, args.timeout)
        elif args.embed:
            do_embed(args.base, args.timeout, args.model)
        elif args.stream:
            do_stream(args.base, args.timeout, args.model, args.message, args.agent)
        else:
            do_chat(args.base, args.timeout, args.model, args.message, args.agent)
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"连接失败: {exc.reason}. 网关启动了吗？(python server.py)", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
