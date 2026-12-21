# WhatsApp Connector

The `Whatsapp Connector` is a component of the Cel.ai framework that allows seamless integration with the WhatsApp Cloud API. This connector translates messages between WhatsApp and Cel.ai's agnostic message format, enabling the development of virtual assistants that can interact with users on WhatsApp.

## Initialization

To initialize the `Whatsapp Connector`, you need to provide the Meta Access Token, Phone Number ID, and a verification token. Optionally, you can also specify an endpoint prefix and stream mode.

### Parameters

- `token` (str): The Meta Access Token. This is required.
- `phone_number_id` (str): The Meta Phone Number ID. This is required.
- `verify_token` (str): The verification token used for webhook verification. This is required.
- `endpoint_prefix` (str, optional): The prefix for the webhook endpoint. Defaults to `"/whatsapp"`.
- `stream_mode` (StreamMode, optional): The mode for streaming messages. Defaults to `StreamMode.SENTENCE`. See [Stream Modes](./stream_mode.md) for more information.
- `app_secret` (str, optional): The Meta App Secret. When set, webhooks without a valid `X-Hub-Signature-256` header are rejected.
- `ssl` (bool, optional): Verify TLS certificates on Cloud API calls. Defaults to `False`.
- `ssl_context` (ssl.SSLContext, optional): SSL context for Cloud API calls. Takes precedence over `ssl`.
- `ca_bundle_path` (str, optional): CA bundle file used to verify Cloud API certificates, for networks with their own CA. Takes precedence over `ssl`. Cannot be combined with `ssl_context`.
- `base_url` (str, optional): Graph API base URL including the version. Defaults to `https://graph.facebook.com/v25.0`. Outbound sends, read receipts, media lookups and document uploads all use it, so pointing it at a local fake runs the connector fully offline (see [Offline testing](#offline-testing)).

## Security

Set `app_secret` so the connector checks the `X-Hub-Signature-256` header Meta sends with every webhook. A missing or malformed header gets a 401 and a signature that doesn't match gets a 403; neither request is processed. The `GET` verification handshake answers 403 when `hub.verify_token` doesn't match.

Turn on TLS verification with `ssl=True`, or with `ca_bundle_path` / `ssl_context` if your network uses its own certificates.

Without `app_secret`, or with TLS verification off, the connector still works but logs a warning on startup and the gateway's `/health/` response lists it under `warnings`. These settings will become required in a future version.

```python
wsp = WhatsappConnector(token=os.getenv("WHATSAPP_TOKEN"),
                    phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID"),
                    verify_token="123456",
                    app_secret=os.getenv("WHATSAPP_APP_SECRET"),
                    ca_bundle_path="/etc/ssl/certs/corp-ca.pem")
```


### Example

```python
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector

wsp = WhatsappConnector(token=os.getenv("WHATSAPP_TOKEN"), 
                    phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID"),
                    verify_token="123456",
                    endpoint_prefix="/whatsapp",
                    stream_mode=StreamMode.FULL)
```

## Attributes

- `token` (str): The Meta Access Token.
- `phone_number_id` (str): The Meta Phone Number ID.
- `base_url` (str): The base URL for the WhatsApp Cloud API.
- `url` (str): The full URL for sending messages.
- `verify_token` (str): The verification token. Setup this token in the WhatsApp Cloud API settings.
- `endpoint_prefix` (str): The prefix for the webhook endpoint.
- `stream_mode` (StreamMode): The mode for streaming messages.
- `verification_handler` (callable): The handler for verification requests.


## Whatsapp Assistant 


```py title='main.py'
# Import Cel.ai modules
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.message_enhancers.smart_message_enhancer_openai import SmartMessageEnhancerOpenAI
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.prompt.prompt_template import PromptTemplate
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector


# Setup prompt
prompt = """You are an AI assistant. Called Celia. You can help a user to buy Bitcoins."""
prompt_template = PromptTemplate(prompt)

# Create the assistant based on the Macaw Assistant 
ast = MacawAssistant(
    prompt=prompt_template
)

# Create the Message Gateway - This component is the core of the assistant
# It handles the communication between the assistant and the connectors
gateway = MessageGateway(
    webhook_url=os.environ.get("WEBHOOK_URL"),
    assistant=ast,
    host="127.0.0.1", port=5004,
    message_enhancer=SmartMessageEnhancerOpenAI(),
    delivery_rate_control=False
)

wsp = WhatsappConnector(token=os.getenv("WHATSAPP_TOKEN"), 
                    phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID"),
                    verify_token="123456",
                    stream_mode=StreamMode.FULL)

# Register the connector with the gateway
gateway.register_connector(wsp)

# Then start the gateway and begin processing messages
gateway.run()
```


## Formatting and long messages

LLMs answer in Markdown (`**bold**`, `# Title`, `[label](url)`), which WhatsApp shows literally. `WhatsAppMarkdownEnhancer` rewrites it into WhatsApp formatting (`*bold*`, `~strike~`, `- item`, `label (url)`) with deterministic rules, no LLM call. Code blocks, inline code, URLs and identifiers such as `snake_case` are left untouched. By default it only formats messages to WhatsApp leads, so it is safe in bots that also serve Telegram or other channels; pass `whatsapp_only=False` to format every channel.

```python
from cel.message_enhancers import WhatsAppMarkdownEnhancer

gateway = MessageGateway(assistant=ast, message_enhancer=WhatsAppMarkdownEnhancer())
```

The formatter and splitter are also available as functions: `format_whatsapp_markdown(text)` and `split_whatsapp_text(text, max_length=4096)`.

The Cloud API rejects text messages longer than 4096 characters. `send_text_message` splits longer texts on paragraph, line or word boundaries and sends the parts in order; only the first part quotes `reply_to`. If a part fails, the remaining parts are not sent.

## User identity (phone and BSUID)

WhatsApp Cloud API webhooks now include a business-scoped user ID (`user_id` / `from_user_id`) in addition to the phone number (`wa_id` / `from`). Users who adopt a username may omit the phone number.

`WhatsappLead` stores both when present:

- `lead.phone`: phone number (`wa_id` or `from`), if Meta included it
- `lead.user_id`: BSUID (`contacts[].user_id` or `messages[].from_user_id`)
- `get_session_id()`: uses the phone when available so existing sessions stay stable; falls back to `user_id`
- Outbound Cloud API: `to` when a phone is available, `recipient` when only a BSUID is available

```python
lead.destination_fields()
# {"to": "16315551181"}           # phone present
# {"recipient": "US.1349..."}     # BSUID only
```

Do not assume `contacts[].wa_id` is always present.

## Offline testing

`cel.testing` drives the real connector without Meta:

- `MetaEnvelopeBuilder` builds webhook payloads (text, button/list replies, image, audio/voice, document, location, contacts, reaction, and `sent`/`delivered`/`read`/`failed` statuses). Pass the same `wamid` twice to reproduce a Meta retry.
- `WebhookDriver` signs the raw body with `X-Hub-Signature-256` and POSTs it to an in-process app or to live replica URLs (round-robin or by name). It also sends unsigned, malformed or wrongly signed webhooks, the `GET` verification handshake, and duplicate deliveries (sequential or concurrent, on one replica or spread across several).
- `FakeGraphAPI` serves the Graph API on `127.0.0.1`: it records every outbound payload, serves media fixtures, accepts uploads, and can answer with injected 4xx/429/5xx errors or latency.

```python
from cel.testing import FakeGraphAPI, WebhookDriver

with FakeGraphAPI() as graph:
    wsp = WhatsappConnector(token="test-token", phone_number_id="100000000000002",
                            app_secret="test-secret", base_url=graph.base_url)
    gateway = MessageGateway(assistant=my_assistant)
    gateway.register_connector(wsp)

    async with WebhookDriver(gateway.app, app_secret="test-secret") as driver:
        await driver.send_text("hola")

    assert graph.read_receipts[0].payload["message_id"]
    assert graph.texts() == ["..."]
```

## Notes

- Ensure that the `WHATSAPP_TOKEN` Meta Access Token and `WHATSAPP_PHONE_NUMBER_ID` Phone Number ID are valid and have the necessary permissions to interact with the WhatsApp Cloud API.
- Get the `WHATSAPP_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID` from the WhatsApp Business API settings.
- The verification token is used to verify the webhook endpoint with WhatsApp. Make sure it matches the token you set in the WhatsApp Cloud API settings.

## See also

- [WhatsApp Cloud API capability assessment](../assessments/whatsapp-cloud-api-assessment.md) (Spanish): what the connector supports today compared with the Meta Cloud API, known gaps, and a prioritized roadmap.



This documentation provides an overview of the `WhatsappConnector` and how to initialize and use it within the Cel.ai framework. For more detailed information, refer to the Cel.ai official documentation.
