# Manual API Gateway

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/flask-3.x-000000)](https://flask.palletsprojects.com/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-29%20passed-brightgreen)](tests/)
[![Verified](https://img.shields.io/badge/verified-openai%20%7C%20langchain%20%7C%20node-success)](examples/)

**一个「人工充当大模型」的本地 OpenAI 兼容服务器。**
客户端以为自己在调远端 API，实际上请求被打印到你的终端，你读完手写回复，服务再按 OpenAI 标准格式还回去。

[English](README.en.md) · [故障排查](TROUBLESHOOTING.md) · [实测记录](#实测记录) · [架构说明](#它是怎么工作的)

---

## 这是什么

大量开源 AI 应用（DeepTutor、DeepSeek Harness、各类 Agent 框架 / 编程助手）强制要求填远端 API Key，且统一走 OpenAI 兼容的 HTTP/JSON 协议。没有预算买额度、也没硬件跑本地大模型时，它们就完全用不了。

本项目把这一层拦下来：

```
 DeepTutor / dsh / OpenAI SDK / LangChain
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
| **文件模式（默认）** | 请求写成 `exchange/requests/NNNN-request.md`，你把回答粘进 `replies/NNNN-reply.md` 保存，网关自动取走 |
| **tool_calls** | 人工写一行 `TOOLCALL: {...}` 即可返回工具调用，Agent 框架的工具循环能真正跑起来 |
| 多行人工回复 | 单独一行 `.` 提交，适合贴长篇 Markdown |
| 请求串行化 | 线程锁保证同一时刻只有一人在终端输入，排队数会打印出来 |
| JSONL 审计日志 | 请求、参数、多模态摘要、回复、工具调用、耗时全部落盘 |
| CORS | 浏览器端 Web UI 可直接调用 |
| 异常兜底 | 任何异常都返回 OpenAI 风格的 error JSON，服务不崩 |

明确不做：本地大模型推理、网页版逆向、Key 池/计费、生产级鉴权与高可用。这是一个**个人开发调试工具**。

## 快速开始

```bash
git clone <this-repo> manual-api-gateway
cd manual-api-gateway

python3 -m venv .venv && source .venv/bin/activate   # macOS / Linux
pip install -r requirements.txt

cp .env.example .env        # 可选，改端口/维度/日志目录
python server.py
```

**Windows（CMD）** —— Windows 没有 `source`，`python3` 也可能不存在，用下面的写法：

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

**Windows（PowerShell）**：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python server.py
```

若报"禁止运行脚本"，先执行 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`。
或者直接双击仓库里的 **`run.bat`**：它会自动建 venv、装依赖、起服务。

看到这个横幅就成功了：

```
╔════════════════════════════════════════════════════════════════════╗
║  Manual API Gateway  v1.0.0  ·  本地 OpenAI 兼容代理（人工回复）   ║
╚════════════════════════════════════════════════════════════════════╝
  服务地址 : http://127.0.0.1:8000/v1
  模型名   : manual-gpt-4o
  Embedding: manual-embedding  (dim=1536)
```

## 文件模式工作流（默认，推荐配合网页 AI）

`MAG_REPLY_MODE=file` 是默认值。运行时目录：

```
exchange/
├── requests/0007-request.md    ← 网关写，整份丢给网页 AI
├── replies/0007-reply.md       ← 你写，保存即提交
└── processed/0007-reply.md     ← 网关取走后存档
```

流程只有四步：

1. dsh 发请求 → 终端打印，同时生成 `exchange/requests/0007-request.md`。这份文件就是一份可直接投喂 AI 的对话记录，含 system prompt、多轮上下文、tools 清单和任务说明。
2. 把这个 `.md` 整份丢给网页 AI（上传文件，或全选复制粘贴都行）。
3. AI 回答后，复制答案，粘进 `exchange/replies/0007-reply.md`（模板已预建，里面的说明注释会被自动忽略），**保存文件**。
4. 网关 0.4 秒内发现文件有内容 → 取走 → 移入 `processed/` → 按 OpenAI 格式回给 dsh。

要点：

- **文件名必须配对**：`0007-request.md` ↔ `0007-reply.md`，号码终端和请求文件标题里都有。
- 只写一行 `.` = 空回复；留空不算提交，网关会继续等。
- **多个请求可以同时挂起**，谁先保存谁先返回（文件模式不再有终端锁，是真正并行）。
- 记事本 / VS Code / Typora 都行；UTF-8 或 GBK 都能识别（自动探测 BOM）。
- AI 的回复里带 `TOOLCALL: {"name":...}` 行，网关会解析成 `tool_calls` 返回给 Agent 框架。

想切回终端输入：`.env` 里设 `MAG_REPLY_MODE=terminal`。

## Web 面板（可选，替代找文件往返）

除了文件交换，网关还提供一个本地浏览器面板：启动后访问 `http://127.0.0.1:8000/manual`。

- 左侧是等待队列：编号、时间、消息数、工具数、最后一条 user 的预览；每 3 秒自动刷新。
- 点开一条：右侧显示完整请求 Markdown，可一键复制全文丢给网页 AI；回答粘进文本框点「提交回复」。
- **双通道并行**：面板提交和回复文件是两条独立通道，谁先到用谁；文件方案仍然保留，想用哪种用哪种。
- 面板只监听本机，无鉴权；不要把 `MAG_HOST` 暴露到公网同时开面板。

## 上下文瘦身（写给小网页 AI 的请求自动精简）

Agent 框架每轮会重发全量历史（system + 多轮对话 + 工具结果 + 工具定义），小网页 AI 容易装不下。网关在生成 `request.md` 时按**确定性规则**裁剪，不调用模型再加工，哪些留、哪些折叠完全透明：

- **system / developer 角色**：全文常驻保留。
- **最近 N 条历史**（`MAG_RECENT_TURNS`，默认 4）：保留原文。
- **更早的历史**：折叠成摘要区块，每条只留角色 + 首句；完整原文仍在 `logs/requests.jsonl`。
- **单条超长**：普通消息、tool 结果分别按长度截断，留头留尾并标注省略字符数。
- **工具定义**：只保留名字、一句话描述和参数名清单，完整 JSON Schema 折叠掉。
- **阈值保护**：整条请求没超过 `MAG_CONTEXT_MAX_CHARS` 时原样输出，不做任何裁剪。

> 裁剪只影响写给网页 AI 的 `request.md`；审计日志和终端打印始终保留原始全量请求。阈值全部可在 `.env` 调整（见配置表）。

## 端到端使用：五步

1. **起服务**（终端 A）：`python server.py`。终端 A 从此只看请求和敲回复，不用再干别的。
2. **配客户端**：把它的 base url 改成 `http://127.0.0.1:8000/v1`，API Key 随便填（`sk-manual`），模型填 `manual-gpt-4o`，**请求超时 ≥ 3600s**。
3. **客户端发消息**：终端 A 里会完整打印 system prompt、多轮上下文、tools、多模态片段；文件模式下同时生成 `exchange/requests/NNNN-request.md`。
4. **你写回复**：文件模式——把 AI 的回答粘进 `exchange/replies/NNNN-reply.md` 保存；终端模式——直接在终端写，最后一行 `.` 回车。
5. **客户端收到答案**。全过程同时写入 `logs/requests.jsonl`，随时可复盘。

先用模拟客户端自测一遍（终端 B）：

```bash
python test_client.py --agent      # 带 system + 多轮 + tools + 图片的复杂请求
python test_client.py --stream     # 流式
python test_client.py --all        # models + embeddings + chat + stream
```

## 回复怎么写

在「请输入回复」提示之后，终端 A 里可以写三种东西，全部用单独一行 `.` 结束：

**1. 普通文本 / Markdown**

```
这是人工回复的第一段。

- 支持贴代码块、表格、列表
- 想写多长写多长
.
```

**2. 空回复**（让客户端继续下一轮，或放弃当前请求）

```
.
```

**3. 工具调用**（Agent 框架必需）—— 每行一个，可写多行：

```
我先读一下 README，再回答。
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
.
```

于是客户端会收到 `finish_reason: "tool_calls"`、`content: null`，以及一个合法的
`tool_calls[0].function = {name, arguments}`；框架自己执行工具后会把结果再发回来，
你接着给最终答案即可。

> 没有 `TOOLCALL` 行就是普通文本回复，行为完全向后兼容。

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
     需要工具调用时写一行：TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
.
[#2] 回复长度 68 chars
[#2] 解析到 1 个 tool_call -> read_file
[#2] 已返回 JSON，耗时 1830 ms
==============================================================================
```

## 端点

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/v1/chat/completions` | 主接口，支持 `stream=true` 的 SSE 与 `tool_calls` |
| POST | `/v1/embeddings` | `input` 支持字符串 / 字符串数组 / token id 数组 |
| GET | `/v1/models` | 返回 `{object: "list", data: [...]}` |
| GET | `/v1/models/<id>` | 单个模型；不存在返回 404 + OpenAI error |
| GET | `/health` | 存活与排队数：`{status, waiting_for_input, uptime_sec}` |
| GET | `/manual` | 本地人工处理面板（浏览器打开，见下） |
| GET | `/api/manual/pending` | 面板队列 JSON（`?done=1` 含已回复） |
| GET | `/api/manual/request/<idx>` | 单条请求的完整 Markdown 预览 |
| POST | `/api/manual/reply` | 面板提交回复：`{idx, reply}` |

## 配置

全部走环境变量（`.env` 会被自动加载）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MAG_HOST` | `127.0.0.1` | 监听地址；要让局域网/容器访问填 `0.0.0.0` |
| `MAG_PORT` | `8000` | 端口 |
| `MAG_MODEL` | `manual-gpt-4o` | 默认模型名 |
| `MAG_MODELS` | 内置 4 个 | `/v1/models` 返回的清单，逗号分隔 |
| `MAG_EMBED_DIM` | `1536` | 向量维度，必须和客户端知识库一致 |
| `MAG_REPLY_MODE` | `file` | `file` 文件交换 / `terminal` 终端输入 |
| `MAG_EXCHANGE_DIR` | `./exchange` | 文件模式的收发目录 |
| `MAG_LOG_DIR` | `./logs` | JSONL 日志目录 |
| `MAG_REPLY_END` | `.` | 多行输入结束标记 |
| `MAG_HEARTBEAT` | `15` | SSE 心跳间隔（秒） |
| `MAG_STREAM_CHUNK` | `24` | SSE 每块字符数 |
| `MAG_DISPLAY_LIMIT` | `0` | 终端单条 message 截断长度，0 为不截断 |
| `MAG_CONTEXT_MAX_CHARS` | `8000` | 请求超该字符数才启用瘦身；0 禁用 |
| `MAG_RECENT_TURNS` | `4` | 最近 N 条非 system 历史保留原文 |
| `MAG_MSG_CHARS` | `1200` | 单条普通消息截断长度 |
| `MAG_TOOL_RESULT_CHARS` | `400` | tool 角色结果截断长度 |
| `MAG_TOOL_DESC_CHARS` | `120` | 工具描述截断长度 |
| `MAG_FOLD_PREVIEW_CHARS` | `80` | 折叠摘要每条首句长度 |
| `MAG_ACCESS_LOG` | `0` | 设为 `1` 打开 Werkzeug 访问日志 |
| `MAG_AUTO_REPLY` | 空 | 自动化/CI 用：设置后跳过人工输入 |

## 接入客户端

> 所有客户端的 **请求超时必须 ≥ 3600s**。你是人，打字要时间；默认 30s 超时必然失败。

**OpenAI SDK（Python）**

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="sk-manual", timeout=3600)
print(client.chat.completions.create(
    model="manual-gpt-4o",
    messages=[{"role": "user", "content": "你好"}],
).choices[0].message.content)
```

**OpenAI SDK（Node）**

```js
import OpenAI from "openai";
const client = new OpenAI({ baseURL: "http://127.0.0.1:8000/v1", apiKey: "sk-manual", timeout: 3600_000 });
const resp = await client.chat.completions.create({ model: "manual-gpt-4o", messages: [{ role: "user", content: "你好" }] });
```

**LangChain（Agent + 工具循环）**

```python
llm = ChatOpenAI(model="manual-gpt-4o", base_url="http://127.0.0.1:8000/v1",
                 api_key="sk-manual", timeout=3600)
llm.bind_tools([read_file]).invoke(messages)   # 网关回 tool_calls，框架执行工具后再回问
```

**DeepTutor / dsh 等**：在它们的设置里把 base url 指向 `http://127.0.0.1:8000/v1`，API Key 随便填（服务端不校验），模型填 `manual-gpt-4o`。具体键名以各项目官方文档为准（`LLM_API_BASE` / `LLM_HOST` / `EMBEDDING_API_BASE` 之类），`.env.example` 里给了方向性示例。

## 实测记录

2026-11-25，本机（Linux / Python 3.12 / Node 22）针对真实第三方 SDK 的验证，脚本都在 [`examples/`](examples/)：

| 客户端 | 版本 | 覆盖 | 结果 |
| --- | --- | --- | --- |
| `openai` Python SDK | 3.59.0 | models / 非流式 / 流式 SSE / embeddings / tool_calls | **5/5 PASS** |
| `langchain-openai` `ChatOpenAI` | 1.8.5 | 真实 Agent 两轮循环：bind_tools → 执行工具 → 最终答案 | **PASS** |
| `openai` Node SDK | 7.64.0 | 同 Python 的五项 | **5/5 PASS** |
| `curl` | — | CORS 预检（`OPTIONS`）+ 带 `Origin` 的实际 POST | **PASS** |
| 心跳保活 | — | 客户端 `timeout=20s`，服务端静默 **45s** 后才给回复 | **PASS**（未超时） |
| 并发排队 | — | 两个请求同时到达，第二个打印 `(排队 1)`，各自拿到对应回复 | **PASS** |

自己复跑：

```bash
python examples/openai_sdk_check.py --base http://127.0.0.1:8000/v1
python examples/langchain_agent_check.py --base http://127.0.0.1:8000/v1
# Node（需先 npm install openai）
OPENAI_BASE_URL=http://127.0.0.1:8000/v1 node examples/node_sdk_check.mjs
```

## 它是怎么工作的

四个关键设计决策：

1. **Embedding 用伪向量。** 零硬件前提下的唯一解：同一文本永远得到同一向量，知识库流程不会报错，但**语义检索能力退化为"完全相同文本匹配"**。需要真语义时，把 embeddings 单独转发到别的免费渠道，对话接口继续人工——两者解耦。
2. **服务端不设超时。** HTTP 本身没有强制读超时，服务端不返回，连接就挂起；断开一定来自客户端或中间代理。所以超时只能靠在客户端配置，以及流式请求的 SSE 心跳保活（实测 20s 超时的客户端能扛过 45s 静默）。
3. **请求串行化。** 人工回复本质单线程，用一把锁把"打印 + 等待输入"整体串起来，避免多请求同时抢终端。
4. **工具调用靠人工写 `TOOLCALL` 行。** 这是让 Agent 框架真正跑起来的最小代价方案：不改变 OpenAI 契约，只是把"模型决定调用工具"换成"人来决定"。

## 项目结构

```
manual-api-gateway/
├── server.py                      # 主服务（唯一核心资产）
├── test_client.py                 # 纯标准库模拟客户端
├── examples/
│   ├── openai_sdk_check.py        # 官方 Python SDK 五项验证
│   ├── langchain_agent_check.py   # LangChain Agent 工具循环验证
│   └── node_sdk_check.mjs         # 官方 Node SDK 五项验证
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── tests/
│   ├── conftest.py
│   └── test_server.py             # 29 个用例
├── README.md / README.en.md
├── TROUBLESHOOTING.md
├── run.bat                        # Windows 一键启动
├── exchange/                      # 文件模式收发目录（运行时生成，已 .gitignore）
└── logs/                          # 运行时生成，已 .gitignore
```

## 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

45 个用例完全离线：Flask test client + `MAG_AUTO_REPLY` 跳过人工输入；另有用例替换 `sys.stdin` 验证多行/结束标记解析，`TOOLCALL` 的解析与流式输出，上下文瘦身规则与面板双通道链路。

## Roadmap

- [x] 工具调用（`tool_calls`）的人工构造语法
- [x] 本地 Web 面板：浏览器看队列、复制请求、提交回复（与文件通道并行）
- [x] 上下文确定性瘦身：system 常驻 / 近期保留 / 早期折叠 / 超长截断 / 工具定义精简
- [ ] F8 预设回复模板：心跳探测、系统提示类重复请求自动应答
- [ ] F9 面板增强：历史归档回看、批量回复
- [ ] 可选转发：把 chat 内部实现换成免费额度聚合，接口契约不变

## 常见问题

超时、CORS、维度不匹配、stream 报 400、端口占用、Windows 终端乱码、Agent 一直要工具调用——见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。

## 免责声明

本项目用于本地开发调试与学习：观察 Agent 框架的真实提示词、工具调用和多轮上下文构建方式。它不代理、不抓取、不逆向任何第三方服务，也不存储任何真实 API Key。请遵守你所使用客户端与其背后服务的条款。
