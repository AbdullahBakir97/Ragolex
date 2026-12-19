# Configuration

Settings are read from `.env` in the repository root (copy it from `.env.example`) or from environment variables.

| Variable | Example | Description |
|---|---|---|
| `APP_NAME` | `"Ragolex"` | Name returned by the welcome endpoint |
| `APP_VERSION` | `"0.1"` | Version returned by the welcome endpoint |
| `OPENAI_API_KEY` | `""` | API key for OpenAI, used for embeddings and answers. Leave empty when both use local servers set in `EMBEDDING_BASE_URL` and `LLM_BASE_URL` |
| `DATABASE_URL` | `"postgresql+asyncpg://ragolex:ragolex@localhost:5432/ragolex"` | PostgreSQL connection (must use the `postgresql+asyncpg://` driver); the default matches `compose.yaml` |
| `EMBEDDING_BASE_URL` | `""` | OpenAI-compatible server for embeddings, e.g. `"http://localhost:11434/v1"` for Ollama; empty means OpenAI |
| `EMBEDDING_MODEL` | `"text-embedding-3-small"` | Embedding model name |
| `EMBEDDING_DIMENSIONS` | `1536` | Length of each vector, up to 2000; must match the embedding model. See [Changing the embedding model](#changing-the-embedding-model) |
| `EMBEDDING_BATCH_SIZE` | `64` | Chunks sent per embedding request while indexing |
| `EMBEDDING_QUERY_PREFIX` | `""` | Put before every search query and question when it is embedded, for models trained with task prefixes: `"search_query: "` for `nomic-embed-text`. See [Task prefixes](#task-prefixes) |
| `EMBEDDING_DOCUMENT_PREFIX` | `""` | Put before every chunk's text when it is embedded: `"search_document: "` for `nomic-embed-text`. Run `ragolex reembed` after changing it |
| `LLM_BASE_URL` | `""` | OpenAI-compatible server for answers, e.g. `"http://localhost:11434/v1"` for Ollama; empty means OpenAI. Independent of `EMBEDDING_BASE_URL` |
| `LLM_MODEL` | `"gpt-4.1-mini"` | Chat model that writes answers |
| `LLM_MAX_TOKENS` | `1024` | Most tokens the model may write per answer |
| `LLM_ASK_MODEL` | `""` | The model that answers questions (asking, conversations, chat widgets and bots, the MCP `ask` tool), when it should differ from `LLM_MODEL`, which still writes study material. Empty: `LLM_MODEL`. See [A model for answers](#a-model-for-answers) |
| `LLM_ASK_BASE_URL` | `""` | The answer model's OpenAI-compatible server; empty: `LLM_BASE_URL` |
| `LLM_ASK_MAX_TOKENS` | `""` | Most tokens the answer model may write per answer; empty: `LLM_MAX_TOKENS` |
| `LLM_ASK_CONTEXT_TOKENS` | `0` | Most tokens of sources the answer model is given per answer, counted as 4 characters a token: the best sources first, at least one. `0` gives every source found |
| `LLM_TEMPERATURE` | `""` | Sampling temperature from 0 to 2; empty uses the model's default (reasoning models accept no other) |
| `LLM_STREAM_USAGE` | `true` | Ask for token usage at the end of streamed answers (`stream_options`); set to `false` if your server rejects that option |
| `LLM_INPUT_PRICE_PER_MILLION` | `""` | US dollars per million prompt tokens, e.g. `0.4`; `0` for a free tier. Empty: costs are unknown (`null`) |
| `LLM_OUTPUT_PRICE_PER_MILLION` | `""` | US dollars per million tokens the model writes, e.g. `1.6`. Both prices are needed for a cost |
| `RERANK_BASE_URL` | `""` | A server with the `POST /rerank` API of Cohere, Jina, vLLM, Infinity or LiteLLM, e.g. `"http://localhost:8080/v1"`; empty turns reranking off |
| `RERANK_MODEL` | `""` | The reranking model, e.g. `"BAAI/bge-reranker-v2-m3"` |
| `RERANK_API_KEY` | `""` | Sent as a bearer token when set |
| `RERANK_API` | `"common"` | `common`: the `POST /rerank` API of Cohere, Jina, vLLM, Infinity and LiteLLM. `tei`: Hugging Face's text-embeddings-inference, as in the compose `rerank` profile ([Reranking on the CPU](#reranking-on-the-cpu)) |
| `RERANK_CANDIDATES` | `20` | Results reranked per search (1–100); the best `top_k` of them are kept. If the reranker fails, the search order stays and a warning is logged |
| `AUTH_ENABLED` | `false` | Require an API key or a signed-in user on every request but the welcome and health endpoints; off, every request acts for the tenant `default` with every scope. Turn it on for any server others can reach (see [Authentication](api.md#authentication-and-tenants)) |
| `SIGNUP_ENABLED` | `true` | With `AUTH_ENABLED`, let anyone sign up with an email and password and get a workspace of their own. Turn it off for a private server; then `ragolex users add` adds accounts (see [User accounts](api.md#user-accounts)) |
| `SESSION_DAYS` | `30` | How long a sign-in lasts (1 to 365 days) |
| `SESSION_COOKIE_SECURE` | `true` | Send the session cookie over HTTPS only. Browsers treat `localhost` as secure, so it works in development; turn it off only to sign in over plain HTTP on another host |
| `APP_URL` | `"http://localhost:3000"` | Where people open the web app, e.g. `"https://rag.example.com"`: invitation and password reset links start with it |
| `SMTP_HOST` | `""` | Mail server for invitations and password reset links, e.g. `"smtp.example.com"`. Empty sends no email: invitation links are shown to copy, and `ragolex users reset-password` makes reset links |
| `SMTP_PORT` | `587` | The mail server's port: usually 587 with `starttls`, 465 with `tls` |
| `SMTP_SECURITY` | `"starttls"` | `starttls` upgrades the connection, `tls` is encrypted from the start, `none` is plain (only for a relay on the same host or network). Certificates are checked |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | `""` | Sign-in for the mail server; leave empty for one without |
| `SMTP_FROM` | `""` | The sender, e.g. `"Ragolex <ragolex@example.com>"`; needed with `SMTP_HOST` |
| `SMTP_TIMEOUT_SECONDS` | `10` | How long to wait for the mail server |
| `RATE_LIMIT_PER_MINUTE` | `0` | Requests per minute per tenant (`429` beyond it); `0` is unlimited. `ragolex tenants limits` sets a tenant's own |
| `ANSWERS_PER_MONTH` | `0` | Answers per calendar month (UTC) per tenant; `0` is unlimited |
| `STORAGE_MB_PER_TENANT` | `0` | Megabytes of uploaded files per tenant; `0` is unlimited |
| `BUDGET_USD_PER_MONTH` | `0` | US dollars that each tenant's answers may cost per calendar month (UTC); `0` is unlimited. Alerts at 80% and 100%, then refuses answers; needs the model's prices. `ragolex tenants limits <tenant> --budget-usd` overrides it per tenant. See [API › Budgets](api.md#budgets-and-their-alerts) |
| `JOB_WORKERS` | `1` | Background jobs the API runs at once (0–32); above 0, the API also sends webhook deliveries. `0` leaves both to `ragolex worker` processes, for an API that only queues them |
| `JOB_MAX_ATTEMPTS` | `3` | Tries per job (1–10) when the embedding provider fails, before the job fails |
| `WEBHOOK_ALLOW_PRIVATE_URLS` | `false` | Let webhooks reach `localhost` and private networks, e.g. n8n next to the API. Off, they reach only public addresses |
| `CLAMAV_URL` | unset | ClamAV's daemon, as `tcp://host:port` (e.g. `tcp://clamav:3310` with `docker compose --profile scan`): every new upload is scanned for malware before it is kept, and refused when it cannot be scanned. Unset, uploads are not scanned. clamd refuses files over its `StreamMaxLength` (25 MB by default), so keep `FILE_MAX_SIZE` below it |
| `CLAMAV_TIMEOUT_SECONDS` | `60` | How long one scan may take (up to 600) |
| `OCR_ENGINE` | unset | Reads PDF pages that are pictures of text (scans): `tesseract` runs the Tesseract program, `vision` asks a vision model through `LLM_BASE_URL` (or OpenAI with `OPENAI_API_KEY`). Unset, scanned pages have no text. See [Reading scanned PDFs](#reading-scanned-pdfs) |
| `OCR_LANGUAGES` | `eng` | Tesseract's languages, joined by `+`, such as `eng+deu`; each needs its model installed |
| `OCR_MODEL` | `LLM_MODEL` | The vision model for `OCR_ENGINE=vision`, such as `gpt-4.1-mini`, or a local one in Ollama |
| `OCR_TIMEOUT_SECONDS` | `120` | How long reading one page may take (up to 600) |
| `CRAWLER_ALLOW_PRIVATE_URLS` | `false` | Let website sources reach `localhost` and private networks, e.g. an intranet wiki. Off, only public addresses are crawled |
| `CRAWLER_DELAY_SECONDS` | `0.5` | Pause between a crawl's requests (0–10); a site's robots.txt `Crawl-delay` can make it longer |
| `CRAWLER_TIMEOUT_SECONDS` | `15` | How long one page may take to arrive (up to 120) |
| `GITHUB_TOKEN` | unset | A GitHub token for [GitHub sources](api.md#feeds-and-github-repositories): reads private repositories (fine-grained, with *Contents: read*) and raises the rate limit from 60 requests an hour to 5000 |
| `SSO_ALLOW_PRIVATE_URLS` | `false` | Let a workspace's [single sign-on](api.md#single-sign-on) provider be on this server's network (a Keycloak on the intranet). Off, it must be a public address; it also lets a SAML provider's sign-in URL be http on `localhost` |
| `NOTION_CLIENT_ID`, `NOTION_CLIENT_SECRET` | unset | This server's Notion public integration, so workspaces can connect Notion for [Notion sources](api.md#notion-and-google-drive); see [below](#notion-and-google-drive) |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | unset | This server's Google OAuth client, so workspaces can connect Google Drive for [Drive sources](api.md#notion-and-google-drive); see [below](#notion-and-google-drive) |
| `WEB_CONCURRENCY` | `1` | API processes uvicorn starts; raise it towards the number of CPU cores (see [Operations › Capacity](operations.md#capacity-and-load-testing)) |
| `BOT_CHAT_MESSAGES_PER_MINUTE` | `10` | The most messages one chat may send a [bot](api.md#chat-bots-telegram-slack-and-whatsapp) in a minute; past it, the bot asks once to slow down and ignores the rest of the minute. `0`: no limit |
| `WEBHOOK_TIMEOUT_SECONDS` | `10` | How long a webhook's receiver has to answer (up to 60) |
| `BOT_TIMEOUT_SECONDS` | `15` | How long Telegram, Slack and WhatsApp have to answer a [bot](api.md#chat-bots-telegram-slack-and-whatsapp)'s call (up to 60) |
| `SEARCH_MODE` | `"hybrid"` | `hybrid` ranks chunks by meaning and by the words they share with the question, merged by reciprocal rank fusion; `vector` by meaning only. Scores are the cosine similarity either way |
| `FTS_CONFIG` | `"english"` | PostgreSQL's text search configuration for the words half of hybrid search: `english` stems English words (`deploys` finds `deploy`); `simple` keeps every word as written, for other or mixed languages; `german`, `french`... for one other language. Changing it rebuilds the search column when the app next starts (nothing is lost); an unknown name stops the start. See [Exact ids in search](api.md#exact-ids-in-search) |
| `SEARCH_VECTOR_WEIGHT` | `1.0` | Weight (0–10) of the closest-in-meaning list in hybrid search's rank fusion |
| `SEARCH_TEXT_WEIGHT` | `1.0` | Weight (0–10) of the shared-words list |
| `SEARCH_EXCLUDE_STATUSES` | `""` | Comma-separated statuses, e.g. `superseded`: chunks whose metadata `status` is one of them are never found, unless a request says otherwise ([Recency and supersession](api.md#recency-and-supersession)) |
| `SEARCH_DEMOTE_STATUSES` | `""` | Comma-separated statuses, e.g. `superseded,done`: such chunks rank lower, unless a request says otherwise |
| `SEARCH_DEMOTE_FACTOR` | `0.5` | Over 0 and at most 1: a demoted chunk's rank score is multiplied by it; lower ranks it lower |
| `SEARCH_EXACT_WEIGHT` | `0.0` | Weight (0–10) of the exact-terms list: chunks holding the question's ids (letters with digits, such as `U544`, `O-128`, `L-10`) as whole phrases. `0` leaves it out; `1.0` to `2.0` suits projects whose questions name ids |
| `ANSWER_MIN_SCORE` | `0.3` | Chunks scoring below this cosine similarity are not used for answers; with none left the answer is `no_answer`. The default suits `text-embedding-3-small`; other models may need another value |
| `RESEARCH_MAX_STEPS` | `3` | Most planning and review steps of [research mode](api.md#research-mode) (1–5), whatever a request asks for. Each step is one model call, and its searches are embedding calls |
| `STUDY_MAX_CHARACTERS` | `32000` | Characters of a document given to the model at once for [study material](api.md#study) (1,000–1,000,000); a longer document is given in chunks spread evenly over it. Raise it for models with a large context |
| `LOG_LEVEL` | `"INFO"` | Level for the app's own logs: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (libraries log warnings and above) |
| `METRICS_TOKEN` | unset | When set, `GET /metrics` requires `Authorization: Bearer <token>`; set it whenever the API's port is reachable from outside. See [Operations](operations.md#metrics) |
| `LOG_FORMAT` | `"text"` | `text`: readable lines. `json`: one JSON object per line (`time`, `level`, `logger`, `message`, `request_id`, `tenant`, `trace_id` when tracing, and fields such as `method`, `path`, `status` and `duration_ms` on access lines), uvicorn's own lines included, for log collectors |
| `TRACING_ENABLED` | `false` | Send OpenTelemetry traces of requests, database queries and the answer pipeline over OTLP/HTTP, to the collector the standard `OTEL_EXPORTER_OTLP_ENDPOINT` names; needs the `tracing` extra, which the Docker image has. See [Operations](operations.md#tracing) |
| `FILES_DIR` | `"assets/files"` | Folder where uploaded files are stored, one subfolder per project |
| `FILE_ALLOWED_TYPES` | Text, Markdown, HTML, PDF, Word (`.docx`), [source code](api.md#source-code), data (JSON, CSV, YAML, TOML) and scripts (PowerShell, shell) | MIME types accepted for upload. An upload with no type, or `application/octet-stream`, gets the type of its extension |
| `FILE_MAX_SIZE` | `10` | Maximum upload size in MB |
| `FILE_DEFAULT_CHUNK_SIZE` | `512000` | Bytes read per chunk while saving an upload |
| `ENCRYPTION_KEYS` | `""` | Comma-separated keys from `ragolex encryption new-key`. Set, uploaded files, webhook secrets and bots' credentials are encrypted at rest (AES-256-GCM) with the first key, and any of the keys decrypts. Empty, they are stored as they are. Losing a key loses what it encrypted. See [Operations › Encryption at rest](operations.md#encryption-at-rest) |

## Model providers

Embeddings and answers each talk to an OpenAI-compatible API, so the same settings work with several providers.

**OpenAI** (the default): set `OPENAI_API_KEY` and leave both base URLs empty. For answer costs, copy the model's prices from OpenAI's pricing page into `LLM_INPUT_PRICE_PER_MILLION` and `LLM_OUTPUT_PRICE_PER_MILLION`; prices change, so they are not built in.

**Ollama** (local, free, no key): install [Ollama](https://ollama.com), pull an embedding model and a chat model, and point both base URLs at it:

```bash
ollama pull nomic-embed-text      # embeddings: 768 numbers per vector
ollama pull llama3.1              # answers
```

```env
OPENAI_API_KEY=""
EMBEDDING_BASE_URL="http://host.docker.internal:11434/v1"
EMBEDDING_MODEL="nomic-embed-text"
EMBEDDING_DIMENSIONS=768
LLM_BASE_URL="http://host.docker.internal:11434/v1"
LLM_MODEL="llama3.1"
LLM_INPUT_PRICE_PER_MILLION=0
LLM_OUTPUT_PRICE_PER_MILLION=0
```

`host.docker.internal` is your computer as seen from the Docker stack. When the API runs outside Docker (with `uvicorn`), use `http://localhost:11434/v1` instead.

`EMBEDDING_DIMENSIONS` must match the model's vectors (768 for `nomic-embed-text`, 1024 for `mxbai-embed-large`, at most 2000). See [Changing the embedding model](#changing-the-embedding-model).

GitHub Models, which earlier versions of this guide described, was retired by GitHub on July 30, 2026; `models.github.ai` no longer serves models.

## A model for answers

Answers can come from another model than the rest: a larger one that writes better answers, or a smaller and faster one when answers must come quickly on a CPU. `LLM_ASK_MODEL`, `LLM_ASK_BASE_URL` and `LLM_ASK_MAX_TOKENS` set it; whatever they leave empty comes from the `LLM_*` settings. With none of them set, answers use `LLM_MODEL` as before.

A local model reads only as much as its context size: with Ollama, 2,048 to 8,192 tokens unless the model or the server says more (`num_ctx` in a Modelfile, or `OLLAMA_CONTEXT_LENGTH` for the server). A prompt longer than that is cut, from its start, and the answer suffers. `LLM_ASK_CONTEXT_TOKENS` keeps the sources within a budget, so the instructions, the sources, the question and the answer fit:

```env
LLM_BASE_URL="http://host.docker.internal:11434/v1"
LLM_MODEL="llama3.1"                 # study material and the rest
LLM_ASK_MODEL="qwen2.5:7b-instruct"  # answers
LLM_ASK_MAX_TOKENS=600
LLM_ASK_CONTEXT_TOKENS=3000          # with an 8,192-token context: room for the rest
```

**Answers only.** `LLM_ASK_BASE_URL` and `LLM_ASK_MODEL` are enough on their own: with no `OPENAI_API_KEY` and no `LLM_BASE_URL`, asking, conversations, widgets, bots and the MCP `ask` tool answer with that model, and only what needs the `LLM_*` model (study material) answers `503` `llm_not_configured`:

```env
LLM_ASK_BASE_URL="http://host.docker.internal:11434/v1"
LLM_ASK_MODEL="qwen2.5:7b-instruct"
```

When the `LLM_ASK_*` settings do not make a model of their own (only `LLM_ASK_MODEL`, say, with neither `LLM_ASK_BASE_URL` nor a key), answers fall back to the `LLM_*` model as before.

The token prices (`LLM_INPUT_PRICE_PER_MILLION`, `LLM_OUTPUT_PRICE_PER_MILLION`) are used for answers too.

## Task prefixes

Some embedding models are trained to embed a question and a passage differently, and expect a word in front of the text that says which it is. Without it they still work, but find less. Set both prefixes for such a model:

| Model | `EMBEDDING_QUERY_PREFIX` | `EMBEDDING_DOCUMENT_PREFIX` |
|---|---|---|
| `nomic-embed-text` | `"search_query: "` | `"search_document: "` |
| e5 models (`multilingual-e5-*`, `e5-*-v2`) | `"query: "` | `"passage: "` |
| bge v1.5 models (English) | `"Represent this sentence for searching relevant passages: "` | `""` |
| OpenAI, `mxbai-embed-large` and most others | `""` | `""` |

The query prefix is used for searches, questions and the evaluation's questions; the document prefix for every chunk that is indexed. Full-text search and the reranker see the text without them. Mind the space at the end of each prefix, and the quotes that keep it in `.env`.

Each stored vector remembers the model, vector length and document prefix it was made with. After changing the document prefix (or the model), embed the stale vectors again:

```bash
ragolex reembed                                   # every project of every tenant
ragolex reembed --tenant acme --project handbook  # one project
docker compose run --rm app ragolex reembed       # with Docker
```

It prints its progress per project, saves each batch, and continues where it stopped when run again. Search keeps working meanwhile, with the old vectors of the chunks not done yet; when it reports `up to date` for every project, all vectors match the settings.

## Reranking on the CPU

A reranker reads the question and each of the best `RERANK_CANDIDATES` results together, and puts them in a better order; it often lifts the right passage into the top few that a search or an answer uses. It needs no GPU: the compose `rerank` profile runs Hugging Face's [text-embeddings-inference](https://github.com/huggingface/text-embeddings-inference) on the CPU, with a small cross-encoder. It is off unless started, and its port is published on this computer only (`127.0.0.1`).

```bash
docker compose --profile rerank up --build -d
```

```env
RERANK_BASE_URL="http://reranker"         # inside the stack; "http://localhost:8081" for an API run with uvicorn
RERANK_API="tei"
RERANK_MODEL="BAAI/bge-reranker-base"    # a label in logs and eval reports; the server decides the model
RERANK_CANDIDATES=20
# The model the reranker service serves (downloaded on its first start), and its port on this computer:
RERANK_MODEL_ID="BAAI/bge-reranker-base"
RERANK_PORT=8081
```

What it costs on a CPU, measured with the image the profile runs (`text-embeddings-inference:cpu-1.9.3`, which serves these models with ONNX Runtime) on 4 virtual CPUs: memory is the container's largest resident size (`VmHWM`, reached while it warms up at start), and time the median of 20 `/rerank` calls of 20 passages of about 1,000 characters each, as one search sends:

| `RERANK_MODEL_ID` | Languages | Memory | Time per search | Notes |
|---|---|---|---|---|
| `cross-encoder/ms-marco-MiniLM-L-6-v2` | English | about 0.3 GB | about 0.25 s | The fastest; good for English documents |
| `BAAI/bge-reranker-base` (default) | English, Chinese | about 2.6 GB | about 1.7 s | Better ordering; the profile's default |

For documents in several languages, `BAAI/bge-reranker-v2-m3` is multilingual, but about twice the size of `bge-reranker-base`: expect about twice its memory and time (not measured here). Times grow with the number of candidates and their length, and shrink with more cores; set `RERANK_CANDIDATES` lower (10) to halve them. Passages longer than the model reads (512 tokens) are cut, not refused. Each search waits for the reranker, so on a slow machine prefer the small model; if the reranker fails or is down, searches keep their own order and a warning is logged. Measure the gain on your documents with `ragolex eval` with and without it (see [Evaluation](evaluation.md)).

## Changing the embedding model

Vectors from different models cannot be compared, so after changing `EMBEDDING_MODEL` every project has to be indexed again; its chunks stay. When the new model's vectors have another length, the database's vector column changes too:

- **No vectors stored yet:** the app changes the column to `EMBEDDING_DIMENSIONS` when it starts. Nothing is lost.
- **Vectors stored:** the app refuses to start and names the command that switches. It clears the stored vectors:

  ```bash
  ragolex resize-embeddings                              # API outside Docker
  docker compose run --rm app ragolex resize-embeddings  # with Docker
  ```

Then start the app and index each project again; the web app offers this with **Index now**, and `ragolex reembed` does it for every project at once. When the new model has vectors of the same length, nothing is cleared: run `ragolex reembed` and search keeps working while it replaces the old vectors.

## Docker ports

`docker compose` publishes the stack on these ports of your computer. When one is already in use (`port is already allocated`), set another in `.env`:

| Variable | Default | Service |
|---|---|---|
| `WEB_PORT` | `3000` | The web app |
| `API_PORT` | `8000` | The API and its docs |
| `DB_PORT` | `5432` | PostgreSQL |
| `RERANK_PORT` | `8081` | The reranker, with `--profile rerank` |

For example `WEB_PORT=3001` serves the web app on http://localhost:3001. Inside the stack the services still reach each other on their usual ports. If you change `DB_PORT` and run the API outside Docker, change the port in `DATABASE_URL` too.

**The ports are published on this computer only** (`127.0.0.1`), so nothing else on the network can reach the API, the web app or the database, whatever the firewall says. That suits one computer, and a server whose reverse proxy runs on the same host. To publish them for other hosts, opt in:

| Variable | Default | Publishes |
|---|---|---|
| `PUBLISH_ADDRESS` | `127.0.0.1` | The web app and the API; `0.0.0.0` for every network interface, or one interface's address |
| `DB_PUBLISH_ADDRESS` | `127.0.0.1` | The database, separately: it is rarely meant for other hosts, and never with the default password |

Before publishing the API to other hosts, turn on `AUTH_ENABLED`, so that every request needs a key or a signed-in user. The optional services (Jaeger, the reranker) are always published on `127.0.0.1` only.

## Validation

Every setting has a default, so `.env` only needs what you change, typically the model settings above. Settings are validated when the app starts: an invalid value stops it with a message naming the setting. Values are never printed in these messages, so secrets such as `OPENAI_API_KEY` or the database password cannot end up in logs.

`.env` holds secrets and is git-ignored; never commit it. The values in `.env.example` are for local development only.

## Notion and Google Drive

Workspaces connect Notion and Google Drive by signing in to them, through an OAuth app that this server's operator registers once with each service. Its redirect URI is `APP_URL` followed by `/api/v1/connections/callback`, e.g. `https://ragolex.example.com/api/v1/connections/callback`; `GET /api/v1/connections` shows it too. A service without its two settings is not offered.

**Notion.** At [notion.so/my-integrations](https://www.notion.so/my-integrations), create an integration of type *Public*, with the *Read content* capability only, and add the redirect URI. Its OAuth client ID and secret are `NOTION_CLIENT_ID` and `NOTION_CLIENT_SECRET`. Whoever connects picks the pages the integration may read; they can share more pages with it later in Notion, under a page's *Connections*.

**Google Drive.** In the [Google Cloud console](https://console.cloud.google.com/), in a project with the *Google Drive API* enabled:

1. Set up the OAuth consent screen, with the scope `https://www.googleapis.com/auth/drive.readonly`. For a Google Workspace organisation, make it *Internal*. An *External* app with this scope shows an "unverified app" warning, and is limited to 100 users, until Google verifies it.
2. Create an OAuth client ID of type *Web application* with the redirect URI.
3. Set its client ID and secret as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.

Connections only read, and their tokens are stored encrypted when `ENCRYPTION_KEYS` is set ([Operations › Encryption at rest](operations.md#encryption-at-rest)).

## Reading scanned PDFs

A scanned PDF is pictures of pages, with no text to extract. With `OCR_ENGINE` set, a PDF page with almost no text of its own (under 20 characters) has its images read instead, skipping small ones such as logos; its chunks' metadata then has `"ocr": true`. Pages with text are read as before, so turning OCR on costs nothing for other files.

| | `tesseract` | `vision` |
|---|---|---|
| Runs | Locally, on the API's and the workers' machines | Wherever the model is: OpenAI, or a local server such as Ollama |
| Needs | The `tesseract` program and a model per language: build the image with `--build-arg TESSERACT_LANGUAGES="eng deu"` (or set `TESSERACT_LANGUAGES` for `docker compose build`) | A model that reads images, such as `gpt-4.1-mini`, or `llama3.2-vision` in Ollama |
| Good at | Clean scans of printed text, offline and free | Poor scans, handwriting, tables and mixed languages; each page costs a model call |

When a page cannot be read (the program is missing, the model fails), processing fails with `502` `{"signal": "ocr_failed"}`; a background job tries again later, as for other passing failures.

