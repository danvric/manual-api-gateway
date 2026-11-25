# Manual API Gateway

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/flask-3.x-000000)](https://flask.palletsprojects.com/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-23%20passed-brightgreen)](tests/)

**一个「人工充当大模型」的本地 OpenAI 兼容服务器。**
客户端以为自己在调远端 API，实际上请求被打印到你的终端，你读完手写回复，服务再按 OpenAI 标准格式还回去。

[English](README.en.md) · [故障排查](TROUBLESHOOTING.md) · [架构说明](#它是怎么工作的)

---

## 这是什么

大量开源 AI 应用（DeepTutor、DeepSeek Harness、各类 Agent 框架 / 编程助手）强制要求填远端 API Key，且统一走 OpenAI 兼容的 HTTP/JSON 协议。没有预算买额度、也没硬件跑本地大模型时，它们就完全用不了。

本项目把这一层拦下来：

```
 DeepTutor / dsh / OpenAI SDK
          │  POST http://127.0.0.1:8000/v1/chat/completions
          ▼
 ┌───────────────────────────────┐
 │  Manual API Gateway (Flask)   │
 │  1. 解析并打印请求            │
 │  2. 等你在终端输入回复        │
 │  3. 构造合法 OpenAI JSON 返回 │
 └───────────────────────────────┘
          │
          ▼
   logs/requests.jsonl（完整审计日志）
```

**零成本、零封号风险、完全可控。** 不碰任何网页版逆向、Cookie 复用或第三方封装，所以也不违反任何平台条款。

## 特性

| 已实现 | 说明 |
| --- | --- |
| `POST /v1/chat/completions` | 非流式对话；打印 system/user/assistant 全部内容、tools、多模态片段 |
| `POST /v1/chat/completions` (stream) | SSE 流式返回，等待输入期间发 `: keepalive` 心跳防断连 |
| `POST /v1/embeddings` | 基于 SHA-256 的确定性伪向量，维度可配（默认 1536），L2 归一化 |
| `GET /v1/models` | 模型列表，避免客户端启动时因拉不到模型而报错 |
| 多行人工回复 | 单独一行 `.` 提交，适合贴长篇 Markdown |
| 请求串行化 | 线程锁保证同一时刻只有一人在终端输入，排队数会打印出来 |
| JSONL 审计日志 | 请求、参数、多模态摘要、回复、耗时全部落盘 |
| CORS | 浏览器端 Web UI 可直接调用 |
| 异常兜底 | 任何异常都返回 OpenAI 风格的 error JSON，服务不崩 |

明确不做：本地大模型推理、网页版逆向、Key 池/计费、生产级鉴权与高可用。这是一个**个人开发调试工具**。

## 快速开始

```bash
git clone <this-repo> manual-api-gateway
cd manual-api-gateway

python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env        # 可选，改端口/维度/日志目录
python server.py
```

看到这个横幅就成功了：

```
╔════════════════════════════════════════════════════════════════════╗
║  Manual API Gateway  v1.0.0  ·  本地 OpenAI 兼容代理（人工回复）   ║
╚════════════════════════════════════════════════════════════════════╝
  服务地址 : http://127.0.0.1:8000/v1
  模型名   : manual-gpt-4o
  Embedding: manual-embedding  (dim=1536)
```

另开一个终端，给自己发一条请求：

```bash
python test_client.py --agent      # 模拟 Agent 框架发一条带 system+工具+图片的请求
```

终端会打印完整请求，然后提示你输入回复；输入完敲单独一行 `.` 回车。客户端那边就收到了"模型"的答复。

## 一次请求长什么样

```
==============================================================================
[2026-11-25 11:11:32] #2 POST /v1/chat/completions  model=manual-gpt-4o  stream=False
params: {"temperature": 0.7, "max_tokens": 4096}
messages: 4 条
------------------------------------------------------------------------------
  [0] system     (88 chars)
      | You are a coding agent. You can inspect the workspace, run tests ...
  [1] user       (18 chars)
      | 帮我看一下这个仓库的结构，然后说明它做什么。
  [2] assistant  (8 chars)
      | 好的，我先列出目录。
  [3] user       (18 chars)
      | 顺便看一下这张架构图。
      | [image] https://example.com/arch.png
------------------------------------------------------------------------------
messages 总文本长度: 132 chars
tools: 2 个 -> read_file, run_shell
------------------------------------------------------------------------------
[#2] 请输入回复（多行；单独一行 . 结束；空行直接 . 表示空回复）
你好，我是人工回复。
.
[#2] 回复长度 9 chars
[#2] 已返回 JSON，耗时 1830 ms
==============================================================================
```

## 端点

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/v1/chat/completions` | 主接口，支持 `stream=true` 的 SSE |
| POST | `/v1/embeddings` | `input` 支持字符串 / 字符串数组 / token id 数组 |
| GET | `/v1/models` | 返回 `{object: "list", data: [...]}` |
| GET | `/v1/models/<id>` | 单个模型；不存在返回 404 + OpenAI error |
| GET | `/health` | 存活与排队数：`{status, waiting_for_input, uptime_sec}` |

## 配置

全部走环境变量（`.env` 会被自动加载）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MAG_HOST` | `127.0.0.1` | 监听地址；要让局域网/容器访问填 `0.0.0.0` |
| `MAG_PORT` | `8000` | 端口 |
| `MAG_MODEL` | `manual-gpt-4o` | 默认模型名 |
| `MAG_MODELS` | 内置 4 个 | `/v1/models` 返回的清单，逗号分隔 |
| `MAG_EMBED_DIM` | `1536` | 向量维度，必须和客户端知识库一致 |
| `MAG_LOG_DIR` | `./logs` | JSONL 日志目录 |
| `MAG_REPLY_END` | `.` | 多行输入结束标记 |
| `MAG_HEARTBEAT` | `15` | SSE 心跳间隔（秒） |
| `MAG_STREAM_CHUNK` | `24` | SSE 每块字符数 |
| `MAG_DISPLAY_LIMIT` | `0` | 终端单条 message 截断长度，0 为不截断 |
| `MAG_ACCESS_LOG` | `0` | 设为 `1` 打开 Werkzeug 访问日志 |
| `MAG_AUTO_REPLY` | 空 | 自动化/CI 用：设置后跳过人工输入 |

## 接入客户端

> 所有客户端的 **请求超时必须 ≥ 3600s**。你是人，打字要时间；默认 30s 超时必然失败。

**OpenAI SDK**

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="sk-manual", timeout=3600)
print(client.chat.completions.create(
    model="manual-gpt-4o",
    messages=[{"role": "user", "content": "你好"}],
).choices[0].message.content)
```

**DeepTutor / dsh 等**：在它们的设置里把 base url 指向 `http://127.0.0.1:8000/v1`，API Key 随便填（服务端不校验），模型填 `manual-gpt-4o`。具体键名以各项目官方文档为准（`LLM_API_BASE` / `LLM_HOST` / `EMBEDDING_API_BASE` 之类），`.env.example` 里给了方向性示例。

## 它是怎么工作的

三个关键设计决策：

1. **Embedding 用伪向量。** 零硬件前提下的唯一解：同一文本永远得到同一向量，知识库流程不会报错，但**语义检索能力退化为"完全相同文本匹配"**。需要真语义时，把 embeddings 单独转发到别的免费渠道，对话接口继续人工——两者解耦。
2. **服务端不设超时。** HTTP 本身没有强制读超时，服务端不返回，连接就挂起；断开一定来自客户端或中间代理。所以超时只能靠在客户端配置，以及流式请求的 SSE 心跳保活。
3. **请求串行化。** 人工回复本质单线程，用一把锁把"打印 + 等待输入"整体串起来，避免多请求同时抢终端。

## 项目结构

```
manual-api-gateway/
├── server.py               # 主服务（唯一核心资产）
├── test_client.py          # 纯标准库模拟客户端
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── tests/
│   ├── conftest.py
│   └── test_server.py      # 23 个用例：端点 / SSE / 日志 / 输入解析
├── README.md / README.en.md
├── TROUBLESHOOTING.md
└── logs/                   # 运行时生成，已 .gitignore
```

## 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

测试完全离线：用 Flask test client + `MAG_AUTO_REPLY` 跳过人工输入，另有用例直接替换 `sys.stdin` 验证多行/结束标记解析。

## Roadmap

- [ ] F8 预设回复模板：心跳探测、系统提示类重复请求自动应答
- [ ] F9 Web 管理界面：浏览器里看历史请求、批量回复
- [ ] 工具调用（`tool_calls`）的人工构造语法
- [ ] 可选转发：把 chat 内部实现换成免费额度聚合，接口契约不变

## 常见问题

超时、CORS、维度不匹配、stream 报 400、端口占用、Windows 终端乱码——见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。

## 免责声明

本项目用于本地开发调试与学习：观察 Agent 框架的真实提示词、工具调用和多轮上下文构建方式。它不代理、不抓取、不逆向任何第三方服务，也不存储任何真实 API Key。请遵守你所使用客户端与其背后服务的条款。
