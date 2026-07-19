# data-cleaner-agent

data-cleaner-agent is a Model Context Protocol server that wraps a specialized AI agent. The agent does real work - it calls an OpenAI-compatible LLM (or runs deterministic logic) and returns structured results through typed MCP tools.

## Why this exists

Generic "AI agents" are often shells. This one ships with a working domain implementation: a real LLM client, domain-specific prompts, and structured output schemas - so an MCP client can delegate actual tasks, not placeholders.

## Install

```bash
npm install
```

## Configure

```env
OPENAI_API_KEY=sk-your-key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
PORT=8080
```

Without `OPENAI_API_KEY`, deterministic tools (data cleaning, fraud rules) still run; LLM-backed tools return a clear configuration error instead of failing silently.

## Run

```bash
npm run build
npm start
```

SSE endpoint: `http://localhost:8080/sse`.

## Tool

| Tool | Purpose |
|------|---------|
| `clean_data` | Clean a dataset: dedupe, normalize fields, drop invalid rows |

## Test

```bash
npm test
```
