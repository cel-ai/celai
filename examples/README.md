# Cel.ai examples

A step-by-step guide to Cel.ai, from a terminal chatbot to multi-agent assistants on
WhatsApp. Each level builds on the previous one. Every example is a single,
self-contained script: its docstring says what it teaches, which environment
variables it needs, and how to run it.

## Setup

1. Install Cel.ai from the repository root:

   ```bash
   poetry install --with dev
   ```

   Or, in your own virtual environment: `pip install -e .`

2. Copy [`.env.example`](.env.example) to `.env` at the repository root, and fill in
   the variables of the examples you want to run. The examples load it with
   `python-dotenv`.

   ```bash
   cp examples/.env.example .env
   ```

   On Windows PowerShell: `Copy-Item examples/.env.example .env`

3. Run any example from the repository root:

   ```bash
   poetry run python examples/01_hello_world/01_cli_assistant.py
   ```

   Terminal (CLI) examples need only `OPENAI_API_KEY`. Stop them with Ctrl+C.

### Webhook connectors (Telegram, WhatsApp)

Telegram and WhatsApp deliver messages to a public HTTPS URL. The examples serve on
port 5004, and either:

- use `WEBHOOK_URL`, a public HTTPS URL that forwards to `http://127.0.0.1:5004`
  (your own tunnel or deployment), or
- open an ngrok tunnel when `WEBHOOK_URL` is empty. This needs `pip install ngrok` and
  `NGROK_AUTHTOKEN`.

## Levels

| Level | Example | What you learn | Requires | Run (from the repository root) |
| --- | --- | --- | --- | --- |
| 1 · Hello world | [`01_hello_world/01_cli_assistant.py`](01_hello_world/01_cli_assistant.py) | The three building blocks: prompt, assistant, gateway with a connector | `OPENAI_API_KEY` | `poetry run python examples/01_hello_world/01_cli_assistant.py` |
| 1 · Hello world | [`01_hello_world/02_telegram_assistant.py`](01_hello_world/02_telegram_assistant.py) | Same assistant on Telegram: webhooks, public URL, `StreamMode.SENTENCE` | `OPENAI_API_KEY`, `TELEGRAM_TOKEN`, public URL | `poetry run python examples/01_hello_world/02_telegram_assistant.py` |
| 2 · Prompts, events, commands | [`02_prompts_events_commands/01_dynamic_prompt.py`](02_prompts_events_commands/01_dynamic_prompt.py) | Prompt placeholders filled from values and functions; `MacawSettings` | `OPENAI_API_KEY` | `poetry run python examples/02_prompts_events_commands/01_dynamic_prompt.py` |
| 2 · Prompts, events, commands | [`02_prompts_events_commands/02_message_events.py`](02_prompts_events_commands/02_message_events.py) | `message` event: direct replies, `blend_message`, `cancel_ai_response` | `OPENAI_API_KEY` | `poetry run python examples/02_prompts_events_commands/02_message_events.py` |
| 2 · Prompts, events, commands | [`02_prompts_events_commands/03_client_commands.py`](02_prompts_events_commands/03_client_commands.py) | Slash commands with `@client_command`, built-in `/reset`, `/state`, `/history` | `OPENAI_API_KEY` | `poetry run python examples/02_prompts_events_commands/03_client_commands.py` |
| 2 · Prompts, events, commands | [`02_prompts_events_commands/04_insights.py`](02_prompts_events_commands/04_insights.py) | Extract structured facts from the chat with insights | `OPENAI_API_KEY` | `poetry run python examples/02_prompts_events_commands/04_insights.py` |
| 3 · Tools and state | [`03_tools_and_state/01_function_calling.py`](03_tools_and_state/01_function_calling.py) | Async tools with `@assistant.function` and `Param` | `OPENAI_API_KEY`, internet | `poetry run python examples/03_tools_and_state/01_function_calling.py` |
| 3 · Tools and state | [`03_tools_and_state/02_conversation_state.py`](03_tools_and_state/02_conversation_state.py) | Read and write conversation state from events, tools and prompts | `OPENAI_API_KEY` | `poetry run python examples/03_tools_and_state/02_conversation_state.py` |
| 3 · Tools and state | [`03_tools_and_state/03_task_manager/`](03_tools_and_state/03_task_manager/assistant.py) | Several tools sharing state: a to-do list assistant | `OPENAI_API_KEY` | `poetry run python examples/03_tools_and_state/03_task_manager/assistant.py` |
| 4 · Connectors | [`04_connectors/01_telegram_rich_messages.py`](04_connectors/01_telegram_rich_messages.py) | Link buttons, option keyboards, `SmartMessageEnhancerOpenAI` | `OPENAI_API_KEY`, `TELEGRAM_TOKEN`, public URL | `poetry run python examples/04_connectors/01_telegram_rich_messages.py` |
| 4 · Connectors | [`04_connectors/02_whatsapp_assistant.py`](04_connectors/02_whatsapp_assistant.py) | WhatsApp with signature verification, TLS, deduplication, a refreshed typing indicator and `WhatsAppMarkdownEnhancer`; buttons and lists | `OPENAI_API_KEY`, `WHATSAPP_*`, public URL | `poetry run python examples/04_connectors/02_whatsapp_assistant.py` |
| 4 · Connectors | [`04_connectors/03_whatsapp_offline.py`](04_connectors/03_whatsapp_offline.py) | Test WhatsApp flows offline with `FakeGraphAPI` and `WebhookDriver` | Nothing (dev dependencies) | `poetry run python examples/04_connectors/03_whatsapp_offline.py` |
| 4 · Connectors | [`04_connectors/04_omnichannel.py`](04_connectors/04_omnichannel.py) | One assistant on Telegram and WhatsApp at once; WhatsApp-only Markdown formatting | `OPENAI_API_KEY`, `TELEGRAM_TOKEN`, `WHATSAPP_*`, public URL | `poetry run python examples/04_connectors/04_omnichannel.py` |
| 4 · Connectors | [`04_connectors/05_whatsapp_formatting_offline.py`](04_connectors/05_whatsapp_formatting_offline.py) | `format_whatsapp_markdown`, `split_whatsapp_text` for replies over 4096 characters, a custom `BaseMessageEnhancer` in a `MessageEnhancerPipeline`, typing indicator refresh | Nothing (dev dependencies) | `poetry run python examples/04_connectors/05_whatsapp_formatting_offline.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/01_session_middleware.py`](05_middlewares_and_stores/01_session_middleware.py) | Middlewares; sessions, lifecycle events, operator-only commands | `OPENAI_API_KEY`, `TELEGRAM_TOKEN`, public URL, Redis, `SESSION_MASTER_KEY` | `poetry run python examples/05_middlewares_and_stores/01_session_middleware.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/02_moderation_guardrails.py`](05_middlewares_and_stores/02_moderation_guardrails.py) | Moderation, a custom middleware, and a blocklist for repeat offenders | `OPENAI_API_KEY` | `poetry run python examples/05_middlewares_and_stores/02_moderation_guardrails.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/03_invitation_guard.py`](05_middlewares_and_stores/03_invitation_guard.py) | Invite-only access with codes, QR links and protected HTTP endpoints | `OPENAI_API_KEY`, `TELEGRAM_*`, public URL, Redis, `GUARD_*`, `GATEWAY_API_KEY` | `poetry run python examples/05_middlewares_and_stores/03_invitation_guard.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/04_voice_stt_tts.py`](05_middlewares_and_stores/04_voice_stt_tts.py) | Voice notes in (Deepgram) and out (ElevenLabs) | `OPENAI_API_KEY`, `DEEPGRAM_API_KEY`, `ELEVENLABS_API_KEY`, `TELEGRAM_TOKEN`, public URL | `poetry run python examples/05_middlewares_and_stores/04_voice_stt_tts.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/05_redis_stores.py`](05_middlewares_and_stores/05_redis_stores.py) | History, state and per-conversation locks in Redis | `OPENAI_API_KEY`, `TELEGRAM_TOKEN`, public URL, Redis | `poetry run python examples/05_middlewares_and_stores/05_redis_stores.py` |
| 5 · Middlewares and stores | [`05_middlewares_and_stores/06_http_callbacks.py`](05_middlewares_and_stores/06_http_callbacks.py) | Links that run your code and continue the chat when opened | `OPENAI_API_KEY` | `poetry run python examples/05_middlewares_and_stores/06_http_callbacks.py` |
| 6 · RAG and routing | [`06_rag_and_routing/01_markdown_rag/`](06_rag_and_routing/01_markdown_rag/assistant.py) | Answer from a Markdown knowledge base with `MarkdownRAG` | `OPENAI_API_KEY` | `poetry run python examples/06_rag_and_routing/01_markdown_rag/assistant.py` |
| 6 · RAG and routing | [`06_rag_and_routing/02_mongo_atlas_rag/`](06_rag_and_routing/02_mongo_atlas_rag/assistant.py) | Shared, persistent vectors with MongoDB Atlas Vector Search | `OPENAI_API_KEY`, `MONGO_URI` | `poetry run python examples/06_rag_and_routing/02_mongo_atlas_rag/assistant.py` |
| 6 · RAG and routing | [`06_rag_and_routing/03_logic_router/`](06_rag_and_routing/03_logic_router/assistant.py) | Split work between agents with `RouterAssistant` and a Python rule (`LogicRoutingStrategy`) | `OPENAI_API_KEY` | `poetry run python examples/06_rag_and_routing/03_logic_router/assistant.py` |
| 6 · RAG and routing | [`06_rag_and_routing/04_agentic_router.py`](06_rag_and_routing/04_agentic_router.py) | Let an LLM pick the agent with `LLMIntentRoutingStrategy` | `OPENAI_API_KEY` | `poetry run python examples/06_rag_and_routing/04_agentic_router.py` |
| 6 · RAG and routing | [`06_rag_and_routing/05_sticky_handoff.py`](06_rag_and_routing/05_sticky_handoff.py) | Keep the active agent with `StickyAgentStrategy`; agents transfer with `add_handoff_tool()`; observe the `route` event | `OPENAI_API_KEY` | `poetry run python examples/06_rag_and_routing/05_sticky_handoff.py` |
| 6 · RAG and routing | [`06_rag_and_routing/06_cascade_router.py`](06_rag_and_routing/06_cascade_router.py) | `CascadeRoutingStrategy`: hard rules, then a decision model (`SystemOneDecisionAdapter.typesafe()` / `.perplexity()`) or LLM intent, then `FallbackRoutingStrategy` | `OPENAI_API_KEY`; optional `TYPESAFE_API_KEY` or `PERPLEXITY_API_KEY` with `httpx` | `poetry run python examples/06_rag_and_routing/06_cascade_router.py` |
| 7 · LLM providers | [`07_llm_providers/01_openrouter.py`](07_llm_providers/01_openrouter.py) | Run on other models (Llama, Mistral, Claude...) through OpenRouter | `OPENROUTER_API_KEY` | `poetry run python examples/07_llm_providers/01_openrouter.py` |
| 7 · LLM providers | [`07_llm_providers/02_ollama/`](07_llm_providers/02_ollama/assistant.py) | Fully local chat and embeddings with Ollama | Ollama, `pip install langchain-ollama` | `poetry run python examples/07_llm_providers/02_ollama/assistant.py` |

"Public URL" means `WEBHOOK_URL`, or `NGROK_AUTHTOKEN` plus `pip install ngrok`. See
[Webhook connectors](#webhook-connectors-telegram-whatsapp).

## Conventions

The examples follow the same rules, so you can copy one as the start of your project:

- Cel.ai classes are imported from its public packages. Core classes come from `cel`,
  e.g. `from cel import MacawAssistant, MessageGateway, PromptTemplate, StreamMode`,
  including `RouterAssistant` and its routing strategies.
  The rest come from `cel.connectors`, `cel.stores`, `cel.middlewares`, `cel.rag`,
  `cel.voice` and `cel.message_enhancers`. WhatsApp helpers such as
  `InMemoryDeduplicator` come from `cel.connectors.whatsapp`, session locks from
  `cel.gateway`, routing extras such as `SystemOneDecisionAdapter` from
  `cel.assistants.router`, and the offline test doubles from `cel.testing`. A deep
  module path is used only for `ChatOpenAIOpenRouter`, which no public package exports.
- Secrets come only from environment variables. Required ones use `os.environ[...]`,
  so a missing variable fails at startup with its name.
- Handlers are `async`, and receive their arguments by name (`ctx`, `lead`,
  `message`, `params`, `data`...).
- Files next to an example are found relative to the script, so examples run from any
  working directory.
- Terminal examples keep only errors in the logs, so the chat stays readable. Remove
  the `log.remove()` / `log.add(...)` lines to see Cel.ai's debug logs.

## Good to know

- Terminal examples run on the CLI connector. Its conversation id changes every time
  you start the script, so history and state start empty on each run. For anything
  that keeps async connections across messages (Redis middlewares, for example) use a
  webhook connector, as the Level 5 examples do.
- In-memory history and state are lost on restart. Use the Redis stores
  (`05_redis_stores.py`) in production.
