# 故障排查 / Troubleshooting

| 症状 | 最可能原因 | 跳转 |
| --- | --- | --- |
| 客户端 30s / 60s 后报 `APITimeoutError`、`Read timed out` | 客户端超时太短，人还没打完字 | [1. 超时](#1-超时最核心的问题) |
| 浏览器里调用报 `blocked by CORS policy` | 反向代理吞掉了 CORS 头 | [2. CORS](#2-cors) |
| DeepTutor 启动报 embedding 维度不匹配 / 检索无结果 | `MAG_EMBED_DIM` 和客户端配置不一致 | [3. Embedding](#3-embedding-维度) |
| `stream=true` 返回 400 或客户端解析失败 | SSE 格式 / 客户端自身兼容性 | [4. 流式](#4-stream-流式) |
| `OSError: [Errno 98] Address already in use` | 8000 端口被占 | [5. 端口](#5-端口占用) |
| 终端里中文变成方块或乱码 | 终端编码 | [6. 编码](#6-windows--终端编码) |
| Windows 报 `'source' 不是内部或外部命令` | 用了 Linux 的激活写法 | [7. Windows 命令](#7-windows-上的命令写法) |
| 启动就报 `ModuleNotFoundError: flask` | 没在虚拟环境里装依赖 | [8. 依赖](#8-依赖) |
| `logs/requests.jsonl` 找不到 | 日志目录是相对路径，取决于启动目录 | [9. 日志](#9-日志) |
| 保存了 `replies/*.md` 但客户端没反应 | 文件名号码不配对 / 只有注释没正文 / 扩展名不是 .md | [12. 文件模式](#12-文件模式exchange不生效) |
| Agent 只说话不调用工具 / `tool_calls` 为空 | 回复里没写 `TOOLCALL:` 行 | [13. 工具调用](#13-工具调用--agent-循环) |
| 多请求同时到达，终端提示交错 | 用了多进程/多 worker 部署 | [10. 并发](#10-并发与排队) |

---

## 1. 超时（最核心的问题）

**现象**：客户端等 30 秒就断，报 `Request timed out` / `APITimeoutError`，可你还在打第一行字。

**原理**：HTTP 协议本身没有强制的服务端读超时。只要 `server.py` 不返回，连接就是挂起的。所有"断开"都来自客户端或中间的代理/负载均衡，所以**超时只能配在客户端**。

**处理顺序**：

1. 把客户端的 timeout 调到 `>= 3600`。常见位置：
   - OpenAI SDK：`OpenAI(..., timeout=3600)` 或 `httpx.Timeout(3600)`
   - LangChain：`ChatOpenAI(..., request_timeout=3600)`
   - 各项目：设置里的 `REQUEST_TIMEOUT` / `LLM_TIMEOUT` / `HTTP_TIMEOUT`，或源码里的 `timeout=` 参数
2. 找不到可配项时，用**流式**（`stream: true`）——网关每 15 秒发一个 `: keepalive` 注释，多数客户端只要"有数据流入"就不会判超时。
3. 如果中间隔了 Nginx/Cloudflare：Nginx `proxy_read_timeout 3600s; proxy_buffering off;`；Cloudflare 免费版有 100 秒硬限制，只能靠流式心跳。
4. 自测确认服务端真的没超时：

   ```bash
   python test_client.py --timeout 3600
   # 然后在服务端终端故意等 3 分钟再输入，客户端应该还在等
   ```

## 2. CORS

**现象**：`Access to fetch at 'http://127.0.0.1:8000/v1/...' from origin 'http://localhost:3000' has been blocked by CORS policy`。

网关已经对所有路由开放了 CORS（`flask-cors`），所以：

1. 先确认服务真的重启过（改了代码没重启是最常见原因）。
2. 检查有没有中间层在转发时**丢掉**了 `Access-Control-Allow-Origin` 头。
3. 预检请求的快速验证：

   ```bash
   curl -i -X OPTIONS http://127.0.0.1:8000/v1/chat/completions \
     -H "Origin: http://localhost:3000" \
     -H "Access-Control-Request-Method: POST"
   # 应看到 Access-Control-Allow-Origin: *
   ```
4. 前端用 `credentials: "include"` 时，`*` 源不被允许；本项目已设置 `supports_credentials=False`，请改用相对路径反代或去掉 credentials。

## 3. Embedding 维度

**现象**：知识库写入/检索报 `shape mismatch`、`dimension 1536 vs 1024`，或检索永远返回空。

**处理**：

1. 查客户端期望的维度，再对齐 `MAG_EMBED_DIM`：

   ```bash
   curl -s http://127.0.0.1:8000/v1/embeddings \
     -H 'Content-Type: application/json' \
     -d '{"input":"probe"}' | python3 -c "import sys,json;print(len(json.load(sys.stdin)['data'][0]['embedding']))"
   ```

2. 常见值：`1536`（OpenAI text-embedding-3-small / ada-002）、`3072`（text-embedding-3-large）、`1024`（bge-m3 / Qwen 系）、`768`（bge-base）、`4096`（部分本地模型）。
3. **检索结果为空或乱序是预期行为**：伪向量只保证"完全相同文本 → 完全相同向量"，语义相似度不存在。做检索流程验证时，请用**与库中完全一致的原句**查询。
4. 一旦改维度，客户端已有的向量库必须**重建索引**，否则旧向量维度对不上。

## 4. `stream` 流式

**现象 A：客户端直接报 400** —— 说明请求没进 SSE 分支。检查请求体：必须是 `{"stream": true}` 布尔值，不是字符串 `"true"`。
**现象 B：能连上但收不到内容** —— 你还没在终端输入回复。流式请求会先收到一个 `delta.role=assistant` 的块，然后进入心跳阶段（每 `MAG_HEARTBEAT` 秒一个 `: keepalive`）。打完回复并输入 `.` 后才会出正文。
**现象 C：客户端把 `: keepalive` 当正文** —— 极少见；实现不良的解析器可能不跳过以 `:` 开头的行。可把 `MAG_HEARTBEAT` 调大（如 `600`），或换用标准 SDK。
**现象 D：需要 usage** —— 传 `"stream_options": {"include_usage": true}`，最后一帧会带 `usage`（空 `choices`），符合 OpenAI 规范。

自测：

```bash
curl -N http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"manual-gpt-4o","stream":true,"messages":[{"role":"user","content":"hi"}]}'
```

## 5. 端口占用

```bash
# Linux / macOS
lsof -i :8000        # 或 ss -lntp | grep 8000
kill <pid>
# Windows
netstat -ano | findstr :8000
taskkill /PID <pid> /F
```

或直接换端口：`.env` 里 `MAG_PORT=8001`，客户端 base url 同步修改。

## 6. Windows / 终端编码

- PowerShell / CMD 中文乱码：`chcp 65001`，或改用 Windows Terminal。
- Python 输出编码：可设 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。
- 在 CMD 里粘贴大段多行文本时，`Ctrl+V` 可能只贴入首行；建议用 Windows Terminal 或 `winpty`。
- **不要**用 `pythonw.exe` 运行，它没有 stdin，人工输入会立刻 EOF。

## 7. Windows 上的命令写法

```
'source' 不是内部或外部命令，也不是可运行的程序
```

Windows 的 CMD / PowerShell **没有 `source` 命令**，也没有 `python3`，正确顺序：

```bat
python -m venv .venv          :: 或 py -3 -m venv .venv
.venv\Scripts\activate        :: PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python server.py
```

- PowerShell 提示 "禁止运行脚本" → `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`
- 嫌麻烦就直接双击仓库根目录的 `run.bat`
- 虚拟环境没激活也能跑（前提是全局已装 flask），但建议激活，避免版本冲突

## 8. 依赖

```bash
python -c "import sys; print(sys.executable)"   # 确认用的是装了 flask 的解释器
pip install -r requirements.txt
python -c "import flask, flask_cors; print('ok')"
```

`python-dotenv` 缺失只会导致 `.env` 不自动加载，服务仍可启动；其余两个是硬依赖。

## 9. 日志

- 默认写 `logs/requests.jsonl`，`MAG_LOG_DIR` 是**相对启动目录**解析的。用 systemd/supervisor 启动时请写绝对路径。
- 每行一个 JSON；可以用 jq 复盘：

  ```bash
  tail -n 20 logs/requests.jsonl | jq -r '[.id, .endpoint, .model, (.reply|length)] | @tsv'
  ```

- 流式请求的日志在**人工回复完成时**写入（即使客户端中途断开也会留档）。
- 日志可能包含敏感内容（你的系统提示词、代码片段），已在 `.gitignore` 中排除，**不要提交**。

## 10. 并发与排队

- 人工输入只能串行，网关用一把线程锁排队，终端会打印 `(排队 N)`。
- **不要**用多 worker 部署（`gunicorn -w 4`、`uwsgi --processes`、`flask run` 的多进程模式）：每个进程有自己的终端和锁，会互相抢 stdin。本项目只支持 `python server.py` 的单进程多线程模式。
- 如果一个请求卡在"等待输入"，后面的请求会一直等着——这是设计行为。想取消，直接在第一个请求里输入 `.` 提交一个空回复即可（客户端会收到空 content，通常能继续下一轮）。

## 11. 客户端启动校验失败

有些客户端启动时会调 `/v1/models`，有些还会调 `/v1/completions`、`/v1/models/<id>`：

- `/v1/models`、`/v1/models/<id>` 已实现。
- 如果日志里出现未实现的路径（如 `/v1/completions` 返回 404），把路径记下来提 issue——这是本项目最容易被忽略的兼容缺口。
- 客户端如果校验 API Key 格式，填一个形如 `sk-manual-xxxx` 的字符串即可；网关不校验。
- 浏览器、curl 或系统探活会顺手请求 `/favicon.ico`、`/robots.txt`，网关返回 404 JSON（不写日志、不报错），这是正常的。

## 12. 文件模式（exchange/）不生效

**现象 A：请求文件生成了，但回复文件保存后没反应。**

- 文件名必须严格配对：`0001-request.md` → `0001-reply.md`，改错数字就永远对不上。
- 内容要真的**有正文**：只有模板注释等于没写。只写一行 `.` 表示空回复。
- 必须"保存"，不是切到别的标签就算；OneDrive/坚果云同步目录下偶有延迟，建议把项目放在本地盘。
- 编辑器如果"另存为"成了 `.md.txt`，网关看不见——Windows 记事本默认会隐藏扩展名，务必确认扩展名是 `.md`。

**现象 B：中文变乱码。**

- 网关按 `utf-8-sig → utf-8 → gbk` 依次尝试解码，记事本 GBK 也能读；
- 写文件用 UTF-8 最稳。

**现象 C：回复没送出去，文件也不见了。**

- 被取走的文件在 `exchange/processed/`，是用来追溯的，不是丢失；
- 如果网关正在等待，`replies/` 里应有对应模板文件；没有就说明请求号不匹配。

**现象 D：多个请求怎么回？**

文件模式没有终端锁，多个请求可以同时挂起，各自回各自的文件；谁先保存谁先返回，后保存的后返回。

**想改回终端输入**：`.env` 里 `MAG_REPLY_MODE=terminal`。

## 12b. Web 面板（/manual）

**现象 A：浏览器打开 `http://127.0.0.1:8000/manual` 看不到队列。**

- 确认服务已启动、端口和 `MAG_PORT` 一致；`/health` 能通就说明服务在。
- 队列每 3 秒自动刷新；刚发的请求稍等片刻。
- 面板提交和回复文件是双通道，谁先到用谁；面板提交后该条立即标记「已回复」。

**现象 B：面板提交返回 409。**

- 这条请求已经回复过（文件通道先到了），重复提交被拒绝；这是正常保护。

**安全提醒**：面板无鉴权，仅适合本机使用；不要把 `MAG_HOST=0.0.0.0` 暴露到公网。

## 12c. 上下文瘦身（request.md 太长 / 被折叠）

**现象 A：小网页 AI 还是装不下，请求里历史很多。**

- 调低 `MAG_CONTEXT_MAX_CHARS`（更早触发裁剪）、`MAG_RECENT_TURNS`（少留原文轮数）、
  `MAG_MSG_CHARS` / `MAG_TOOL_RESULT_CHARS`（单条截更短）。
- 折叠只是摘要，完整原文在 `logs/requests.jsonl`，需要追溯时去日志里看。

**现象 B：请求被裁得太狠，关键早期信息丢了。**

- 调大 `MAG_RECENT_TURNS` 多留原文；或调大 `MAG_CONTEXT_MAX_CHARS`，低于阈值时原样输出；
  设 `MAG_CONTEXT_MAX_CHARS=0` 可完全关闭瘦身。

**现象 C：日志里的历史怎么没被裁？**

- 裁剪只写给网页 AI 的 `request.md`；审计日志始终保留原始全量请求，这是刻意设计。

## 13. 工具调用 / Agent 循环

**现象 A：Agent 一直"只说话不干活"，日志里 `tool_calls` 永远是空。**
原因：你在终端只写了普通文本。要触发工具调用，必须在回复里写一行：

```
TOOLCALL: {"name":"read_file","arguments":{"path":"README.md"}}
```

网关会返回 `finish_reason: "tool_calls"`、`content: null` 和 `tool_calls[0]`。

**现象 B：`TOOLCALL` 行被当成正文发出去了。**
三种原因：① `arguments` 里的 JSON 不合法（会原样当文本，绝不 500）；② 缺 `name` 字段；
③ 前缀拼错。正确形式是 `TOOLCALL:`（大小写不敏感），后接一个合法 JSON 对象。
可以先用 `python -c "import server; print(server.parse_human_reply('TOOLCALL: {...}'))"` 验证解析结果。

**现象 C：框架报 `tool_call_id not found` / 工具结果对不上。**
多轮里要把框架回传的 `tool_call_id` 原样带上；本网关每次调用都会生成新的 `call_xxx`，
但它不校验历史，所以你只要按框架的正常流程走就行。

**现象 D：想要并行多个工具。**
在回复里写多行 `TOOLCALL:`，每行一个；网关会返回多个 `tool_calls`（index 递增）。
注意部分框架的并行工具调用需要模型同时给出多个 call，这一点已支持。

**现象 E：流式下工具调用收不到。**
本网关在 SSE 里以整包形式发送 `delta.tool_calls`（不是逐字符拼参数），
`openai` / LangChain / LangChain.js 都能正确解析；自研解析器请按 OpenAI 规范处理
`index` 与 `id` 合并逻辑。

## 14. 还是不行

按这个顺序抓证据，再提 issue：

1. 服务端终端完整输出（含异常栈）——用 `python server.py 2>&1 | tee /tmp/mag.log`。
2. `curl -v` 的原始请求与响应头。
3. `logs/requests.jsonl` 里对应那一行（注意脱敏）。
4. 客户端版本、Python 版本、操作系统。
