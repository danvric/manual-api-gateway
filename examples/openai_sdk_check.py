#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用官方 openai SDK 验证网关（最典型、覆盖最广的一条链路）。

    pip install openai
    python examples/openai_sdk_check.py --base http://127.0.0.1:8000/v1

依次验证：models / 非流式对话 / 流式对话 / embeddings / tool_calls。
每次请求都会在网关终端等你输入；脚本在这里等响应。
"""

from __future__ import annotations

import argparse
import sys
import time

from openai import OpenAI


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="manual-gpt-4o")
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args()

    client = OpenAI(base_url=args.base, api_key="sk-manual", timeout=args.timeout)
    results = []

    # 1. /v1/models
    try:
        models = client.models.list()
        ids = [m.id for m in models.data]
        results.append(check("models.list", args.model in ids, f"ids={ids}"))
    except Exception as exc:
        results.append(check("models.list", False, repr(exc)))

    # 2. 非流式对话
    try:
        t0 = time.time()
        resp = client.chat.completions.create(
            model=args.model,
            messages=[
                {"role": "system", "content": "你是验证脚本，请简短回答。"},
                {"role": "user", "content": "用一句话说明你已经收到这条请求。"},
            ],
        )
        msg = resp.choices[0].message
        ok = bool(msg.content) and resp.object == "chat.completion"
        results.append(check("chat 非流式", ok,
                             f"{time.time()-t0:.1f}s, {len(msg.content or '')} chars, "
                             f"finish={resp.choices[0].finish_reason}"))
        print("      回复:", (msg.content or "")[:200].replace("\n", " ⏎ "))
    except Exception as exc:
        results.append(check("chat 非流式", False, repr(exc)))

    # 3. 流式对话
    try:
        t0 = time.time()
        pieces = []
        heartbeats = 0
        stream = client.chat.completions.create(
            model=args.model,
            messages=[{"role": "user", "content": "这是流式请求，请回一句话。"}],
            stream=True,
        )
        first_at = None
        for chunk in stream:
            if first_at is None:
                first_at = time.time() - t0
            for ch in chunk.choices:
                if ch.delta and ch.delta.content:
                    pieces.append(ch.delta.content)
        text = "".join(pieces)
        results.append(check("chat 流式 (SSE)", bool(text),
                             f"首块 {first_at:.2f}s, 共 {len(pieces)} 块, {len(text)} chars"))
        print("      回复:", text[:200].replace("\n", " ⏎ "))
    except Exception as exc:
        results.append(check("chat 流式 (SSE)", False, repr(exc)))

    # 4. embeddings（同一文本两次必须一致）
    try:
        e1 = client.embeddings.create(model="manual-embedding", input=["验证文本"])
        e2 = client.embeddings.create(model="manual-embedding", input=["验证文本", "另一段"])
        dim = len(e1.data[0].embedding)
        same = e1.data[0].embedding == e2.data[0].embedding
        norm = sum(x * x for x in e1.data[0].embedding) ** 0.5
        results.append(check("embeddings", dim > 0 and same,
                             f"dim={dim}, 同文本一致={same}, L2={norm:.4f}"))
    except Exception as exc:
        results.append(check("embeddings", False, repr(exc)))

    # 5. tool_calls：网关里人工写一行 TOOLCALL: {...} 才能返回工具调用
    try:
        resp = client.chat.completions.create(
            model=args.model,
            messages=[{"role": "user", "content": "请调用 read_file 读取 README.md"}],
            tools=[{
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "读取文件",
                    "parameters": {"type": "object",
                                   "properties": {"path": {"type": "string"}},
                                   "required": ["path"]},
                },
            }],
        )
        tc = resp.choices[0].message.tool_calls
        ok = bool(tc) and tc[0].function.name == "read_file"
        results.append(check("tool_calls", ok,
                             f"finish={resp.choices[0].finish_reason}, "
                             f"call={tc[0].function.name if tc else None}"))
        if tc:
            print("      参数:", tc[0].function.arguments)
    except Exception as exc:
        results.append(check("tool_calls", False, repr(exc)))

    passed = sum(1 for r in results if r)
    print(f"\n{passed}/{len(results)} 项通过")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
