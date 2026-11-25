// 用官方 openai Node SDK 验证网关（另一种语言的典型客户端）。
//
//   npm install openai
//   node examples/node_sdk_check.mjs
//
// 环境变量：OPENAI_BASE_URL（默认 http://127.0.0.1:8000/v1）

import OpenAI from "openai";

const baseURL = process.env.OPENAI_BASE_URL || "http://127.0.0.1:8000/v1";
const model = process.env.MAG_MODEL || "manual-gpt-4o";

const client = new OpenAI({
  baseURL,
  apiKey: "sk-manual",
  timeout: 3600 * 1000,
  maxRetries: 0,
});

const results = [];
const check = (name, ok, detail = "") => {
  console.log(`[${ok ? "PASS" : "FAIL"}] ${name}${detail ? `  — ${detail}` : ""}`);
  results.push(ok);
};

// 1. models
try {
  const list = await client.models.list();
  const ids = list.data.map((m) => m.id);
  check("models.list", ids.includes(model), ids.join(", "));
} catch (err) {
  check("models.list", false, String(err));
}

// 2. 非流式对话
try {
  const t0 = Date.now();
  const resp = await client.chat.completions.create({
    model,
    messages: [{ role: "user", content: "Node SDK 非流式请求，请回一句。" }],
  });
  const text = resp.choices[0].message.content || "";
  check("chat 非流式", !!text, `${((Date.now() - t0) / 1000).toFixed(1)}s, ${text.length} chars`);
  console.log("      回复:", text.replace(/\n/g, " ⏎ ").slice(0, 160));
} catch (err) {
  check("chat 非流式", false, String(err));
}

// 3. 流式对话
try {
  const t0 = Date.now();
  const stream = await client.chat.completions.create({
    model,
    stream: true,
    messages: [{ role: "user", content: "Node SDK 流式请求，请回一句。" }],
  });
  let text = "";
  let pieces = 0;
  for await (const chunk of stream) {
    const piece = chunk.choices?.[0]?.delta?.content;
    if (piece) {
      text += piece;
      pieces += 1;
    }
  }
  check("chat 流式 (SSE)", !!text, `${((Date.now() - t0) / 1000).toFixed(1)}s, ${pieces} 块`);
  console.log("      回复:", text.replace(/\n/g, " ⏎ ").slice(0, 160));
} catch (err) {
  check("chat 流式 (SSE)", false, String(err));
}

// 4. embeddings
try {
  const a = await client.embeddings.create({ model: "manual-embedding", input: ["节点验证"] });
  const b = await client.embeddings.create({ model: "manual-embedding", input: ["节点验证", "别的"] });
  const same = JSON.stringify(a.data[0].embedding) === JSON.stringify(b.data[0].embedding);
  check("embeddings", a.data[0].embedding.length > 0 && same, `dim=${a.data[0].embedding.length}`);
} catch (err) {
  check("embeddings", false, String(err));
}

// 5. tool_calls
try {
  const resp = await client.chat.completions.create({
    model,
    messages: [{ role: "user", content: "请调用 read_file 读取 README.md" }],
    tools: [{
      type: "function",
      function: {
        name: "read_file",
        description: "读取文件",
        parameters: {
          type: "object",
          properties: { path: { type: "string" } },
          required: ["path"],
        },
      },
    }],
  });
  const tc = resp.choices[0].message.tool_calls || [];
  check("tool_calls", tc.length > 0, `finish=${resp.choices[0].finish_reason}, call=${tc[0]?.function?.name}`);
} catch (err) {
  check("tool_calls", false, String(err));
}

const passed = results.filter(Boolean).length;
console.log(`\n${passed}/${results.length} 项通过`);
process.exit(passed === results.length ? 0 : 1);
