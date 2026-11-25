#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 langchain-openai 跑一轮真实的 Agent 工具循环（典型的框架接入形态）。

    pip install langchain-openai
    python examples/langchain_agent_check.py --base http://127.0.0.1:8000/v1

流程：
  1. ChatOpenAI.bind_tools([...]) 让模型有机会调用工具
  2. 第一次 invoke  —— 期望网关返回 tool_calls（你在终端写一行 TOOLCALL:）
  3. 本地执行工具，把 ToolMessage 塞回上下文
  4. 第二次 invoke  —— 期望返回最终自然语言答案
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@tool
def read_file(path: str) -> str:
    """读取仓库里的一个文本文件（相对路径）。"""
    full = os.path.join(ROOT, path)
    try:
        with open(full, encoding="utf-8") as f:
            return f.read()[:400]
    except Exception as exc:
        return f"读取失败: {exc}"


TOOLS = [read_file]
TOOL_MAP = {"read_file": read_file}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="manual-gpt-4o")
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args()

    llm = ChatOpenAI(
        model=args.model,
        base_url=args.base,
        api_key="sk-manual",
        timeout=args.timeout,
        max_retries=0,
    )
    llm_with_tools = llm.bind_tools(TOOLS)

    messages: List = [
        HumanMessage(content="请调用 read_file 读取 README.md 开头，然后告诉我这个项目是做什么的。")
    ]

    print("→ 第 1 轮：请网关返回一个 tool_call（在网关终端输入一行 TOOLCALL: ...）")
    ai: AIMessage = llm_with_tools.invoke(messages)
    messages.append(ai)
    print("  收到 content:", (ai.content or "")[:120] or "(空)")
    print("  收到 tool_calls:", [tc["name"] for tc in ai.tool_calls] or "无")

    if not ai.tool_calls:
        print("\n[FAIL] 网关没有返回 tool_calls —— 检查终端里是否写了 TOOLCALL 行")
        return 1

    for tc in ai.tool_calls:
        name = tc["name"]
        fn = TOOL_MAP.get(name)
        result = fn.invoke(tc["args"]) if fn else f"未知工具 {name}"
        print(f"  执行工具 {name}({tc['args']}) -> {str(result)[:80]}...")
        messages.append(ToolMessage(content=str(result), tool_call_id=tc["id"]))

    print("→ 第 2 轮：请网关给最终答案（在网关终端输入自然语言回复）")
    final: AIMessage = llm.invoke(messages)
    print("\n最终回复：")
    print(final.content)
    ok = bool(final.content)
    print("\n[PASS] Agent 工具循环跑通" if ok else "\n[FAIL] 最终回复为空")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
