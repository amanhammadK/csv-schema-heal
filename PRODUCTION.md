# data-cleaner-agent

AI agent for data deduplication, normalization, and validation

## Quick Start

```bash
npm install
cp .env.example .env
# Edit .env with your credentials
npm run dev
```


## Tools

- **clean_data** — Deduplicate and normalize a dataset
- **validate_records** — Validate records against a schema

## Docker

```bash
docker build -t data-cleaner-agent .
docker run -p 8080:8080 --env-file .env data-cleaner-agent
```

## Health Check

```bash
curl http://localhost:8080/health
```

## API

Connect via MCP protocol:
- **SSE endpoint:** `http://localhost:8080/sse`
- **Message endpoint:** `http://localhost:8080/message`

## License

MIT
