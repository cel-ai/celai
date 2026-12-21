# Assessment técnico: conector WhatsApp de Cel.ai vs. Meta WhatsApp Cloud API

| Campo | Valor |
| --- | --- |
| Alcance | `cel/connectors/whatsapp/` y su interacción con `cel/gateway/`, `cel/message_enhancers/`, `cel/assistants/`, `cel/middlewares/` y `cel/testing/` |
| Commit auditado | `93033a4` (`main`) |
| Versión de celai | `0.9.1` (`pyproject.toml`) |
| Graph API fijada en celai | `v25.0` (`cel/connectors/whatsapp/constants.py:2`) |
| Documentación de Meta consultada | 2026-12-21 (ver [Notas de verificación](#7-notas-de-verificación)) |
| Tipo de cambio | Solo documentación. No modifica código ni tests. |

Las referencias de código usan la forma `ruta:línea` o `ruta:inicio-fin` y apuntan al commit auditado. Los nombres de símbolos, campos de la API y la terminología de Meta se dejan en inglés.

---

## Índice

1. [Resumen ejecutivo](#1-resumen-ejecutivo)
2. [Cómo funciona hoy el conector](#2-cómo-funciona-hoy-el-conector)
3. [Matriz de soporte](#3-matriz-de-soporte)
4. [Bugs y riesgos concretos encontrados](#4-bugs-y-riesgos-concretos-encontrados)
5. [Recomendaciones de arquitectura y diseño de API](#5-recomendaciones-de-arquitectura-y-diseño-de-api)
6. [Roadmap priorizado](#6-roadmap-priorizado)
7. [Notas de verificación](#7-notas-de-verificación)

---

## 1. Resumen ejecutivo

El conector cubre bien el "camino feliz" de un bot conversacional de texto: verificación HMAC de webhooks, deduplicación por `wamid`, dispatcher durable sobre Redis Streams, session locks, typing indicator con auto-refresh, conversión de Markdown a formato WhatsApp con partición a 4096 caracteres, BSUID (`recipient`), respuestas contextuales (`context.message_id`), botones, listas y CTA URL, y dobles de test offline (`MetaEnvelopeBuilder`, `WebhookDriver`, `FakeGraphAPI`).

Las brechas importantes están en todo lo que no es "texto entra, texto sale":

- **El conector descarta en silencio** los webhooks de `statuses`, los errores asíncronos, las reacciones y la mayoría de los tipos inbound (audio, video, documento, sticker, `nfm_reply` de Flows, quick replies de templates, `order`, `system`, `unsupported`, `referral`).
- **No hay taxonomía de errores, ni retries, ni `wamid` de retorno.** Un envío fallido solo se loguea; el asistente nunca se entera, y no hay forma de correlacionar un `failed` posterior con el mensaje que lo originó.
- **No hay templates ni seguimiento de la ventana de 24 h.** Fuera de la ventana, Meta rechaza el envío (131047) y celai no tiene hook de fallback.
- **El costo cambió.** Desde el 1 de octubre de 2026 Meta cobra cada *service message* entregado (con un free tier de 1.000 por número y por mes). Con el `StreamMode.SENTENCE` por defecto, celai manda una burbuja por oración, lo que multiplica el costo y acerca al bot al límite por par usuario-negocio (131056).

### Top 5 mejoras de mayor ROI

| # | Mejora | Por qué | Prioridad | Esfuerzo |
| --- | --- | --- | --- | --- |
| 1 | **Política de entrega WhatsApp-aware**: agrupar el stream en pocas burbujas, pacing por destinatario y orden garantizado | Cada burbuja es un mensaje facturable desde 2026-10-01; además el pair rate limit (~1 msg cada 6 s por usuario, con ráfagas limitadas) produce 131056 y Meta no garantiza el orden de entrega de mensajes consecutivos. Es el cambio que más impacta costo y UX por línea de código. | P0 | M |
| 2 | **Cliente Graph con errores estructurados y retries seguros**, y envíos que devuelven el `wamid` | Hoy los errores se loguean con `log.error(await r.json())` y se pierden. Sin `wamid` no hay correlación con `statuses`, ni idempotencia, ni métricas. Habilita las mejoras 3 y 4. | P0 | M |
| 3 | **Parser inbound completo y tipado** (todos los `messages[].type`, `statuses`, `errors`, reacciones, `context`, `referral`) preservando los IDs de botones y listas | Hoy el `id` de `button_reply` y `list_reply` se pierde (solo queda el `title`), los audios llegan con `text=None` y `is_voice_message` siempre devuelve `False`, así que el STT no corre nunca en WhatsApp. | P0 | M |
| 4 | **Templates + tracker de ventana de servicio (CSW) + hook de fallback** | Sin templates el bot no puede retomar una conversación después de 24 h, ni enviar notificaciones, ni recuperarse de un 131047. Es requisito para cualquier caso de uso proactivo. | P0/P1 | M |
| 5 | **Media outbound nativa y async** (imagen, audio/voice, video, documento, sticker) + higiene de seguridad/PII | `send_image_message` y `send_voice_message` no existen en WhatsApp, por lo que `InvitationGuard` y `auto_voice_response` lanzan `NotImplementedError`. `send_document_message` usa el cliente sincrónico de pywa dentro de un handler async. El token de acceso se guarda en la metadata de los attachments. | P1 (la parte de seguridad es P0) | M |

---

## 2. Cómo funciona hoy el conector

### 2.1 Flujo inbound

1. `POST {endpoint_prefix}/` (`cel/connectors/whatsapp/whatsapp_connector.py:295-336`):
   - Si hay `app_secret`, verifica `X-Hub-Signature-256` sobre los bytes crudos (`verify_signature`, `:129-141`); 401 si falta el header, 403 si no coincide.
   - Parsea el JSON y lo loguea **completo** a nivel DEBUG (`:312`).
   - Deduplica con `extract_wamid` (`cel/connectors/whatsapp/deduplication.py:157-171`), que solo mira `entry[0].changes[0].value.messages[0].id`.
   - Filtra por `allowed_numbers` comparando `display_phone_number` (`:322-325`).
   - Despacha a `TaskDispatcher` o `BackgroundTasks` y responde `200` siempre, incluso ante excepciones (`:333-336`).
2. `__process_message` (`:340-368`):
   - Solo procesa `changes[0].field == "messages"`.
   - Si es reacción, la loguea y la descarta (`:344-346`).
   - `is_message` exige la clave `messages` (`cel/connectors/whatsapp/functions/utils.py:21-35`), así que los webhooks de `statuses` y `errors` se ignoran sin log.
   - Construye `WhatsappMessage`, marca como leído, arranca el typing indicator y corre `gateway.process_message`.
3. `WhatsappMessage.load_from_message` (`cel/connectors/whatsapp/model/whatsapp_message.py:39-118`) solo lee `messages[0]`:
   - `text.body`.
   - `interactive.button_reply.title` y `interactive.list_reply.title` (+ descripción). **El `id` se descarta.**
   - `location` como texto.
   - Attachments solo para `image`, `contacts` y `location` (`cel/connectors/whatsapp/model/whatsapp_attachment.py:115-135`).

### 2.2 Flujo outbound

- `MessageGateway._process_message_turn` (`cel/gateway/message_gateway.py:574-697`) emite el typing (`:598`) y, en `StreamMode.SENTENCE`, despacha **cada oración como un mensaje separado** (`:617-630`).
- `dispatch_outgoing_genai_message` (`cel/gateway/message_gateway.py:716-746`) aplica el enhancer, los middlewares de salida y llama a `connector.send_message`. Si `auto_voice_response` está activo, llama a `send_voice_message`.
- `WhatsappConnector.send_message` (`whatsapp_connector.py:761-822`) solo despacha `TEXT`, `SELECT`, `BUTTONS` y `LINK`. **Cualquier otro tipo se ignora sin error.**
- Todos los envíos usan una `aiohttp.ClientSession` compartida con timeouts (`:221-237`). Ante una respuesta no-2xx hacen `log.error(await r.json())` y siguen. No hay excepción, ni retry, ni valor de retorno.

### 2.3 Fortalezas que conviene preservar

| Capacidad | Dónde |
| --- | --- |
| Verificación HMAC en tiempo constante | `whatsapp_connector.py:129-141` |
| TLS configurable (`ssl`, `ssl_context`, `ca_bundle_path`) y advertencias en `/health/` | `whatsapp_connector.py:110-127`, `:247-255` |
| Dedup pluggable (in-memory LRU+TTL, Redis `SET NX EX`) | `deduplication.py` |
| Dispatcher durable con consumer groups y `XAUTOCLAIM` | `dispatcher.py` |
| Session locks por sesión (in-memory/Redis) | `cel/gateway/session_lock.py` |
| Typing indicator con auto-refresh cada 20 s | `whatsapp_connector.py:459-523` |
| Markdown → formato WhatsApp y partición a 4096 | `cel/message_enhancers/whatsapp_markdown_enhancer.py` |
| BSUID (`to` vs `recipient`) | `cel/connectors/whatsapp/model/whatsapp_lead.py:24-34` |
| `reply_to` → `context.message_id` | `whatsapp_connector.py:72-73` |
| Fallback textual de mensajes estructurados para otros canales (`__str__`) | `cel/gateway/model/outgoing/*` |
| Dobles de test offline con inyección de fallas | `cel/testing/` |

---

## 3. Matriz de soporte

Prioridades:

- **P0**: rompe funcionalidad, pierde datos, genera costo evitable o expone secretos/PII.
- **P1**: capacidad de Meta muy usada en bots y ausente en celai.
- **P2**: nicho, regional o de optimización.

### 3.1 Inbound (`messages[].type` y campos asociados)

| Capacidad | Estado en celai | Capacidad Meta | Brecha e impacto | Prioridad |
| --- | --- | --- | --- | --- |
| `text` | ✅ `whatsapp_message.py:84` | `text.body` | — | — |
| `interactive.button_reply` | ⚠️ Solo `title` (`whatsapp_message.py:86-91`) | `button_reply.id` + `title` | Se pierde el `id`. El asistente no puede distinguir opciones con el mismo texto ni usar payloads estables. Además, `ReplyButton` usa el título como id (`components/reply_button.py`). | P0 |
| `interactive.list_reply` | ⚠️ `title` + " — " + `description` (`whatsapp_message.py:92-98`) | `list_reply.id`, `title`, `description` | Se pierde el `id`, y el texto que llega al LLM mezcla título y descripción. | P0 |
| `interactive.nfm_reply` (Flows) | ❌ `text=None` | `nfm_reply.name="flow"`, `body="Sent"`, `response_json` (string JSON con `flow_token`) | Imposible usar WhatsApp Flows. | P1 |
| `interactive.call_permission_reply` | ❌ | Calling API | Nicho. | P2 |
| `button` (quick reply de template) | ❌ `text=None` | `button.payload`, `button.text` | Las respuestas a templates de marketing/utility no llegan al bot. | P1 (P0 al sumar templates) |
| `image` | ⚠️ Attachment con URL temporal; el caption **no** va a `text` (`whatsapp_attachment.py:138-184`) | `id`, `mime_type`, `sha256`, `caption`, `url` (desde 2025-10-16) | El caption no llega al LLM. La URL expira en 5 min y requiere bearer, por eso el token se guarda en la metadata (riesgo de fuga). | P0 (seguridad) / P1 |
| `audio` (voice note y archivo) | ❌ `text=None`, sin attachment; `is_voice_message` siempre devuelve `False` (`whatsapp_message.py:33-35`) | `audio.id`, `mime_type`, `voice: true` | `DeepgramSTTMiddleware` (`cel/middlewares/deepgram_stt.py`) nunca transcribe en WhatsApp, y el asistente recibe un mensaje vacío. Los audios son muy comunes en LatAm. | P0 |
| `video` | ❌ | `video.id`, `caption` | Se pierde el contenido. | P1 |
| `document` | ❌ | `document.id`, `filename`, `caption` | Se pierde el contenido (PDFs, comprobantes). | P1 |
| `sticker` | ❌ | `sticker.id`, `animated` | Llega como mensaje vacío. | P2 |
| `location` | ✅ Texto + `LocationAttachment` (`whatsapp_message.py:99-100`) | `latitude`, `longitude`, `name`, `address` | — | — |
| `contacts` | ✅ `ContactAttachment` (`whatsapp_attachment.py:202-211`) | Array `contacts[]` | Solo se toma el primer contacto (`contacts[0]` en `load_contact_from_message`). | P2 |
| `reaction` | ❌ Se descarta (`whatsapp_connector.py:344-346`) | `reaction.message_id`, `emoji` (ausente al quitarla) | No hay feedback implícito (👍/👎) ni eventos para el asistente. | P1 |
| `order` | ❌ | `order.catalog_id`, `product_items[]` | Sin commerce. | P2 |
| `system` | ❌ | `user_changed_number`, `user_changed_user_id` | No se actualiza la identidad del lead; con BSUID y usernames esto puede partir sesiones. | P1 |
| `unsupported` | ❌ | `unsupported.type`, `errors[]` (131051) | Mensaje vacío al LLM en vez de un aviso controlado. | P1 |
| `edit` / `revoke` | ❌ | Solo Coexistence (`original_message_id`) | Nicho. | P2 |
| `context` (reply/quoted, forwarded) | ❌ No se modela en `Message` (`cel/gateway/model/message.py`) | `context.id`, `from`, `forwarded`, `frequently_forwarded`, `referred_product` | El LLM no sabe a qué mensaje responde el usuario. | P1 |
| `referral` (Click-to-WhatsApp) | ❌ | `source_type`, `source_id`, `headline`, `ctwa_clid` (omitido en ads de Status) | Sin atribución de campañas ni detección de la Free Entry Point window. | P1 |
| `errors[]` a nivel mensaje o `value` | ❌ | Errores asíncronos | Se pierden. | P1 |
| Múltiples `entry` / `changes` / `messages` | ⚠️ Solo índice 0 (`whatsapp_message.py:81`, `functions/utils.py`) | El contrato modela arrays | Riesgo de perder mensajes si Meta agrupa. Ver nota de verificación V5. | P1 |
| `contacts[].profile.name`, `wa_id`, `user_id`, `username` | ✅ `whatsapp_lead.py:54-104` | BSUID, parent BSUID, username | El parent BSUID no está modelado. | P2 |

### 3.2 Outbound

| Capacidad | Estado en celai | Capacidad Meta | Brecha e impacto | Prioridad |
| --- | --- | --- | --- | --- |
| Texto | ✅ `send_text_message` (`whatsapp_connector.py:526-572`), partición a 4096 | `text.body` ≤ 4096, `preview_url` | `preview_url` fijo en `False` (`:557`). No devuelve `wamid`. Ante un error en un chunk corta en silencio. | P0 (retorno y error) / P2 (preview) |
| Reply buttons | ⚠️ `send_buttons_message` (`:639-690`) | ≤ 3 botones; título ≤ 20 y único; id ≤ 256; body ≤ 1024; header text/image/video/document; footer ≤ 60 | El body no se limita a 1024 (Meta rechaza). Más de 3 opciones se recortan con `log.critical`. Títulos duplicados tras truncar generan ids duplicados. Header de media solo para imagen por URL. | P1 |
| List messages | ⚠️ `send_select_message` (`:574-636`) | ≤ 10 secciones, ≤ 10 filas en total; botón requerido ≤ 20; fila: título ≤ 24, descripción ≤ 72, id ≤ 200 | Siempre una sola sección. Ids posicionales `"1".."n"` (el asistente no define el payload). `button` puede ser `None` y no se trunca a 20, así que Meta rechaza. | P1 |
| CTA URL | ⚠️ `send_link_message` (`:692-747`) | Un botón URL; body ≤ 1024; `display_text` ≤ 20; header text/image/video/document | Solo se usa `links[0]`; el resto se descarta sin aviso (`:740-741`). El body no se limita. | P1 |
| Location request (`location_request_message`) | ❌ | `action.name: "send_location"`, body ≤ 1024 | Muy útil para delivery y turnos. | P1 |
| WhatsApp Flows | ❌ | `interactive.type: "flow"`, `flow_id`/`flow_name`, `flow_cta`, `flow_token`, `flow_action` | Sin formularios nativos. | P1 |
| Media carousel | ❌ | 2-10 cards, header image/video, botones homogéneos (`quick_reply` o `cta_url`) | Nicho, pero de alto valor en retail. | P2 |
| Catalog / SPM / MPM / product carousel | ❌ | Requiere catálogo en Commerce Manager | Nicho. | P2 |
| Order details / payments | ❌ | Regional (IN/BR/MX según el doc) | Nicho y regional. | P2 |
| Address messages | ❌ | Solo India | No aplica en general. | P2 |
| Templates (utility/auth/marketing, parámetros nombrados y posicionales, botones, carousel templates) | ❌ | `type: "template"`, `components[]` | Sin templates no hay mensajes fuera de la ventana de 24 h ni notificaciones. | P0/P1 |
| Reacciones | ⚠️ `send_reaction` existe (`:824-853`) pero no es alcanzable desde `OutgoingMessage` | `reaction.message_id`, `emoji` | Solo se puede usar llamando al conector a mano. Las reacciones solo generan el status `sent`. | P2 |
| Reply contextual (`context.message_id`) | ✅ `reply_to` (`:72-73`); solo en el primer chunk | — | — | — |
| Imagen (id o link) | ❌ `send_image_message` / `send_image_url_message` no implementados (`cel/gateway/model/base_connector.py`) | JPEG/PNG ≤ 5 MB | `InvitationGuard` llama a `send_image_message` (`cel/middlewares/invitation_guard.py:434`, `:463`) → `NotImplementedError`. | P0 |
| Audio / voice note | ❌ `send_voice_message` no implementado | `audio` con `voice: true` (OGG/Opus mono; ≤ 512 KB para el ícono de "play") | `auto_voice_response` (`message_gateway.py:742-745`) falla en WhatsApp. | P0 |
| Video | ❌ | MP4/3GPP H.264+AAC ≤ 16 MB | — | P1 |
| Documento | ⚠️ `send_document_message` (`:1024-1068`) con `pywa.WhatsApp` **sincrónico** | `document` (id o link), `filename`, `caption` ≤ 100 MB | Bloquea el event loop. Crea un cliente por llamada. Con el `base_url` por defecto, pywa usa su propia versión de Graph y no `v25.0`. No soporta BSUID (lo advierte en un log). No devuelve `wamid` ni maneja errores. | P0 |
| Sticker | ❌ | WebP 100 KB estático / 500 KB animado | — | P2 |
| Location (enviar) | ❌ (existe `OutgoingMessageType.LOCATION` sin clase) | `location` lat/long/name/address | — | P1 |
| Contacts (enviar) | ❌ (existe `OutgoingMessageType.CONTACT` sin clase) | `contacts[]` | — | P2 |
| Typing indicator / read receipt | ✅ `whatsapp_connector.py:452-523` | `status: "read"` + `typing_indicator` | `send_typing_action` es no-op (`:749-758`) y el typing se muestra antes de los middlewares, que pueden descartar el mensaje. | P2 |
| Tipos `OutgoingMessage` no soportados | ❌ Se ignoran sin log (`:761-822`) | — | Bugs silenciosos. | P0 |
| `biz_opaque_callback_data` | ❌ | Se devuelve en los `statuses` | Sin correlación negocio ↔ entrega. | P1 |
| Groups API | ❌ | `recipient_type: "group"` | Nicho. | P2 |

### 3.3 Eventos de webhook

| Evento | Estado en celai | Capacidad Meta | Brecha e impacto | Prioridad |
| --- | --- | --- | --- | --- |
| `statuses[].status` = `sent`/`delivered`/`read`/`failed` | ❌ Se descarta (`functions/utils.py:21-35`). `get_delivery` existe pero no se usa. | Incluye `pricing`, `conversation` (solo FEP desde v24), `errors[]`, `recipient_id`/`recipient_user_id`, `biz_opaque_callback_data` | No hay métricas de entrega ni reintentos ante `failed`, y no se detecta 131047 ni 131026. | P0 |
| `statuses[].status = "played"` (voice) | ❌ | Disponible para voice messages | — | P2 |
| `failed` con 131047 (fuera de la ventana de 24 h) | ❌ | Respuesta esperada: reenviar con template | No hay fallback. | P0 |
| `failed` con 131056 / 130429 | ❌ | Backoff 4^X s | Se pierden mensajes en ráfagas de oraciones. | P0 |
| `failed` con 131026 (no entregable) | ❌ | — | Sin señal al asistente ni al CRM. | P1 |
| `message_template_status_update` | ❌ (`changed_field` ≠ `messages`) | `APPROVED`, `REJECTED`, `PAUSED`, `DISABLED`, `ARCHIVED`, … | Sin visibilidad del ciclo de vida de los templates. | P1 |
| `phone_number_quality_update`, `account_update`, `template_category_update` y otros | ❌ | Operacional | Sin alertas de calidad ni de cambios de tier. | P2 |
| Reacciones (`messages[].type = "reaction"`) | ❌ (ver 3.1) | — | — | P1 |
| Respuesta HTTP del webhook | ⚠️ `200` siempre, incluso ante errores internos | Meta reintenta durante hasta 7 días si no recibe 200 | Correcto para no generar storms, pero sin dispatcher durable un error post-ack pierde el mensaje. | P2 (documentar) |
| `GET` de verificación | ⚠️ No valida `hub.mode == "subscribe"`; `int(challenge)` puede lanzar excepción (`whatsapp_connector.py:276-282`) | — | Robustez menor. | P2 |

### 3.4 Operacional y uso de la API

| Tema | Estado en celai | Recomendación / capacidad Meta | Brecha e impacto | Prioridad |
| --- | --- | --- | --- | --- |
| Versión de Graph API | `v25.0` fijo en `constants.py:2`, con override vía `base_url` | Última: `v27.0` (2026-11-04). `v25.0` está disponible hasta 2028-07-29. El changelog de v27 no trae cambios de WhatsApp. | Sin urgencia. Conviene exponer `api_version` como parámetro y documentar la política de upgrade. pywa usa su propia versión. | P2 |
| Ciclo de vida del cliente HTTP | ✅ Sesión `aiohttp` compartida y lazy (`:221-237`), con cierre al apagar | — | Excepción: pywa crea un cliente sincrónico por documento. | P1 |
| Taxonomía de errores | ❌ Solo `WhatsAppMediaError` (`exceptions.py`) | Errores Graph: `code`, `error_subcode`, `error_data.details`, `fbtrace_id` | No hay manera programática de reaccionar a 131047, 190 (token expirado), 131056, etc. | P0 |
| Retry / backoff | ❌ | 130429, 131056 (4^X s), 131000/131016/5xx transitorios; 131057 durante el upgrade de throughput | Un 429 descarta la respuesta del bot. | P0 |
| Idempotencia de envío | ❌ | La API no tiene idempotency key; el `wamid` de la respuesta es la referencia | Reintentar a ciegas un POST que expiró por timeout puede duplicar mensajes. Solo se debe reintentar cuando hay certeza de que no se aceptó (4xx de throttling) o con deduplicación del lado del negocio. | P0 (diseño) |
| Idempotencia inbound (`wamid`) | ✅ Dedup pluggable (default `NoOpDeduplicator`) | Meta reintenta y puede duplicar o desordenar | La clave se marca **antes** de procesar: si el worker muere después, el mensaje se pierde. Con `RedisStreamDispatcher` el riesgo baja. Los `statuses` no se deduplican. | P1 |
| Session lock | ✅ Opcional (`session_lock.py`, TTL 30 s, timeout de adquisición 120 s) | — | Si vence el timeout de adquisición el mensaje se descarta. Turnos de LLM de más de 30 s pierden el lock (TTL). | P1 |
| Debouncing de ráfagas inbound | ❌ | Los usuarios mandan "hola" + "quería consultar" + audio en segundos | Cada mensaje dispara un turno de LLM, con más costo y respuestas cruzadas. | P1 |
| Ventana de 24 h (CSW) | ❌ | Fuera de ventana solo se pueden mandar templates (131047) | Ver templates. | P0 |
| Pricing y frecuencia de mensajes | ❌ No contemplado; `StreamMode.SENTENCE` por defecto | Desde 2026-10-01 cada service message entregado se cobra (free tier de 1.000 por número y por mes) y los utility dentro de la CSW pasan a `pricing.type = "regular"` | **Costo multiplicado por la cantidad de oraciones.** | P0 |
| Throughput / pair rate | ❌ | 80 mps por número (hasta 1.000); por par usuario-negocio ~1 msg cada 6 s, con ráfagas de hasta 45 que "piden prestada" cuota | SENTENCE + chunking de 4096 generan ráfagas y 131056. | P0 |
| Orden de entrega | ❌ | Meta **no garantiza** el orden entre mensajes consecutivos; para forzarlo hay que esperar el `delivered` | Oraciones desordenadas en conversaciones largas. | P1 |
| Media inbound | ⚠️ Solo imágenes; `GET /{media-id}` (5 min), descarga en memoria | Desde 2025-10-16 el webhook incluye `url`. Las URLs expiran en 5 min y requieren bearer. Los IDs de webhook duran 7 días. | Ver bugs B1, B2 y B12. | P1 |
| Media outbound | ⚠️ `upload_media` existe (`media_utils.py:20-90`) pero no se usa para enviar | Upload (IDs por 30 días) o `link` (cache de 10 min) | Sin abstracción `MediaSource`. | P1 |
| Multi-número (`phone_number_id`) | ⚠️ Un conector por número; `allowed_numbers` filtra por `display_phone_number` | Un app/WABA puede tener varios números en el mismo webhook | No se valida que `metadata.phone_number_id` coincida con `self.phone_number_id`: dos conectores en el mismo webhook procesarían mensajes ajenos o responderían desde el número equivocado. | P1 |
| BSUID / usernames | ✅ `to` vs `recipient` (`whatsapp_lead.py:24-34`), detección por regex (`phone_utils.py`) | BSUID en webhooks desde abril de 2026; envío a BSUID desde julio de 2026; auth templates no van a BSUID (131062) | Falta el parent BSUID y el evento `user_changed_user_id`. `send_document_message` no soporta BSUID. | P1 |
| Normalización de teléfonos | ⚠️ `filter_phone_number` (`phone_utils.py:16-30`) | Meta recomienda E.164 con `+`. El doc solo advierte que la API puede modificar prefijos de BR/MX. | `replace('521', '52')` reemplaza **todas** las ocurrencias (incluso en medio del número). `54911 → 5411` solo cubre CABA. Ver V6. | P1 |
| Logging PII-safe | ❌ Payload completo a DEBUG (`whatsapp_connector.py:312`); `lead.metadata['raw']` con el payload entero (`whatsapp_lead.py:86`); teléfonos en logs INFO/DEBUG | — | PII (teléfono, nombre, contenido) en logs y en el estado serializado. | P0 |
| Secretos | ❌ `'token': token` en la metadata del attachment (`whatsapp_attachment.py:168`), serializado por `to_dict` | — | El access token puede terminar en logs, Redis o la historia del LLM. | P0 |
| TLS | ⚠️ `ssl=False` por defecto (con warning) | — | Ya está planificado volverlo obligatorio. | P1 |
| Dispatcher Redis | ⚠️ Sin máximo de entregas ni DLQ (`dispatcher.py:254-277`) | — | Un mensaje "venenoso" se reintenta para siempre vía `XAUTOCLAIM`. | P1 |
| Separación entre modelo core y extensiones WhatsApp | ⚠️ `OutgoingMessage` valida contra una lista fija de tipos (`cel/gateway/model/outgoing/outgoing_message.py`) | — | No hay manera limpia de agregar `template`, `flow` o `carousel` sin tocar el core. | P1 |
| Cobertura de `FakeGraphAPI` / `MetaEnvelopeBuilder` | ⚠️ Valida button/list/cta_url; los builders cubren text, replies, image, audio, document, location, contacts, reaction y status | — | Faltan builders para `nfm_reply`, `button`, `video`, `sticker`, `order`, `system`, `unsupported`, `referral`, `errors` y template status, y validación de `flow`, `location_request_message`, `carousel`, `template` y límites de longitud. | P1 |

---

## 4. Bugs y riesgos concretos encontrados

Estos ítems son correcciones acotadas que pueden ir en PRs chicos (fase 0 del roadmap). No se modifican en este PR.

| ID | Archivo | Problema | Impacto | Sugerencia |
| --- | --- | --- | --- | --- |
| B1 | `cel/connectors/whatsapp/model/media_utils.py:296` | La extensión sale de `mime_type.split("/")[1]`. Para `audio/ogg; codecs=opus` queda `ogg; codecs=opus`. | Nombres de archivo inválidos o raros. | Usar `mimetypes.guess_extension` sobre el MIME sin parámetros. |
| B2 | `media_utils.py:243` | `file_path="temp"` por defecto, relativo al CWD. | Descargas concurrentes se pisan entre sí; archivos con PII quedan en disco. | `tempfile.NamedTemporaryFile` / directorio configurable y borrado explícito. |
| B3 | `cel/connectors/whatsapp/phone_utils.py:27-28` | Si el número empieza con `521`, `replace('521', '52')` reemplaza todas las ocurrencias, no solo el prefijo. | Puede corromper números que contienen `521` en el medio. | Reemplazar solo el prefijo (`startswith`). |
| B4 | `whatsapp_connector.py:574-636` | `button` de la lista puede ser `None` y no se trunca a 20. | Meta rechaza el envío; solo queda un `log.error`. | Default traducible + truncado. |
| B5 | `whatsapp_connector.py:639-747` | Body de buttons/CTA sin límite de 1024. | Rechazo silencioso de respuestas largas del LLM. | Truncar o degradar a texto + botones. |
| B6 | `components/reply_button.py` + `whatsapp_connector.py:669-676` | `id = title`; títulos iguales tras truncar a 20 colisionan. | Meta exige títulos únicos; el asistente no distingue las opciones. | Ids estables (`opt_{i}` o payload explícito). |
| B7 | `whatsapp_connector.py:740-741` | `OutgoingLinkMessage` con varios links usa solo el primero. | Se pierde información sin aviso. | Un mensaje CTA por link o los extras al body. |
| B8 | `whatsapp_connector.py:761-822` | Sin rama `else` en `send_message`. | Tipos no soportados se pierden sin log. | Fallback a `str(message)` + warning. |
| B9 | `whatsapp_connector.py:1024-1068` | `pywa.WhatsApp` sincrónico dentro de una corrutina; `footer=caption`. | Bloquea el event loop durante el upload; version drift de Graph. | Reimplementar con `upload_media` + `POST /messages` async. |
| B10 | `cel/gateway/model/base_connector.py` + `invitation_guard.py:434,463` + `message_gateway.py:742-745` | `send_image_message` y `send_voice_message` no implementados en WhatsApp. | `NotImplementedError` en runtime. | Implementarlos (fase 5). |
| B11 | `whatsapp_message.py:33-35` | `is_voice_message` devuelve `False` siempre. | STT inutilizable en WhatsApp. | Detectar `audio.voice` y cargar el attachment de audio. |
| B12 | `whatsapp_attachment.py:168` | Access token en la metadata del attachment. | Fuga de secretos. | Resolver la descarga a través del conector (callback o `MediaResolver`) en vez de guardar el token. |
| B13 | `whatsapp_lead.py:86`, `whatsapp_connector.py:312` | Payload crudo en `lead.metadata['raw']` y en el log DEBUG. | PII en estado y logs. | Opt-in explícito y redacción. |
| B14 | `whatsapp_message.py:104` | El caption de imagen no se copia a `text`. | El LLM no ve el texto que acompaña la imagen. | `text = caption` cuando no hay `text.body`. |
| B15 | `whatsapp_connector.py:340-368` | No se valida `metadata.phone_number_id`. | Cruces entre números en setups multi-número. | Ignorar (o rutear) si no coincide. |
| B16 | `dispatcher.py:254-277` | Sin límite de reintentos. | Loop infinito de un mensaje fallido. | `max_deliveries` + stream DLQ. |
| B17 | `deduplication.py` | Marca el `wamid` antes de procesar. | Pérdida si el proceso cae justo después. | Con dispatcher durable, marcar post-ACK o usar estado "processing" con TTL corto. |
| B18 | `whatsapp_message.py:121-125` | `__str__` dice `TelegramMessage`. | Logs confusos. | Cosmético. |
| B19 | `whatsapp_connector.py:276-282` | `GET` no valida `hub.mode` e `int(challenge)` puede fallar. | 500 ante un challenge no numérico. | Devolver el challenge como texto plano. |
| B20 | `whatsapp_attachment.py` (`from_dict`) | Pasa `content=` a un `__init__` que no lo acepta. | Fallo al deserializar attachments. | Alinear la firma. |

---

## 5. Recomendaciones de arquitectura y diseño de API

### 5.1 Principios

1. **El core sigue siendo channel-agnostic.** Lo que existe en dos o más canales (media, ubicación, contactos, reacciones, reply context, estados de entrega) va a `cel.gateway.model`. Lo exclusivo de Meta (templates, Flows, carousel, catálogo, CSW, pricing) vive en `cel.connectors.whatsapp`.
2. **Degradación explícita, nunca silenciosa.** Todo `OutgoingMessage` tiene un fallback textual (`__str__` ya cumple ese rol). Un conector que no soporta un tipo debe degradar y loguear, no descartar.
3. **Errores como datos.** Los envíos devuelven un `SendResult` o lanzan excepciones tipadas; los webhooks asíncronos (`statuses`, `errors`) se convierten en eventos.
4. **Sin secretos ni PII en modelos serializables.** Las credenciales viven en el conector y los modelos guardan referencias (`media_id`), no tokens.
5. **Todo cambio se testea offline** con `FakeGraphAPI` y `MetaEnvelopeBuilder`. Los cambios profundos deben sumar escenarios de bench (ver `agent.md`).

### 5.2 Ubicación de cada capacidad

| Capacidad | Core (`cel.gateway.model`) | WhatsApp (`cel.connectors.whatsapp`) | Extra / middleware opcional |
| --- | --- | --- | --- |
| Media outbound | `OutgoingMediaMessage(kind=image\|audio\|voice\|video\|document\|sticker, source=MediaSource, caption, filename)` | Mapeo a `image`/`audio`(`voice: true`)/…; validación MIME/tamaño; upload vs `link` | `MediaStore` (S3/GCS) para URLs públicas |
| Media inbound | `FileAttachment` con `MessageAttachmentType` AUDIO/VOICE/VIDEO/DOCUMENT (ya existen) + STICKER | `MediaResolver` que descarga con el token del conector (stream a disco o memoria con límite) | — |
| Location / contacts outbound | `OutgoingLocationMessage`, `OutgoingContactMessage` (los tipos ya existen en el enum) | Mapeo directo | — |
| Reacciones | `OutgoingReactionMessage` + evento inbound `ReactionEvent` | `send_reaction` existente | — |
| Reply context | `Message.reply_to` (id + preview opcional) | `context.id`, `forwarded`, `referred_product` en `metadata["whatsapp"]` | — |
| Respuestas interactivas | `InteractiveReply(id, title, description)` en `Message` | `button_reply`, `list_reply`, template `button` | — |
| Estados de entrega | `DeliveryStatus(message_id, status, timestamp, error)` + `assistant.call_event("delivery_status", ...)` | Parseo de `statuses[]`, `pricing` y `biz_opaque_callback_data` en metadata | Exportador de métricas |
| Errores | `ConnectorSendError` base | `WhatsAppAPIError(code, subcode, title, details, fbtrace_id, retryable)` y subclases: `ReengagementWindowClosed` (131047), `RateLimited` (130429/131056/131048/80007/4), `AuthError` (190/0), `InvalidParameter` (131008/131009), `RecipientUnavailable` (131026), `TemplateError` (132xxx) | — |
| Templates | — | `WhatsAppTemplateMessage(name, language, components)` con builders para parámetros nombrados y posicionales | Gestión de templates (CRUD/sync) en el extra `celai-whatsapp` |
| Ventana de servicio | — | `ServiceWindowTracker` (último inbound por lead, en el state store) + `on_window_closed` / `TemplateFallbackPolicy` | Middleware de salida que intercepta texto fuera de ventana |
| Flows | — | `WhatsAppFlowMessage` y parseo de `nfm_reply` | Endpoint de data exchange (cifrado RSA/AES-GCM) en el extra |
| Interactive extra | — | `WhatsAppLocationRequestMessage`, `WhatsAppCarouselMessage`, CTA con header de media | Catálogo/SPM/MPM, order details, address, Groups y Calling en el extra |
| Política de entrega | `DeliveryPolicy` en el gateway (coalescing de oraciones por ventana de tiempo o caracteres) | Defaults para WhatsApp (por ejemplo, agrupar hasta ~1.000 caracteres o 2-3 s) y pacing por destinatario | — |
| Debounce inbound | `InboundDebounceMiddleware` (channel-agnostic, apoyado en el session lock) | — | — |
| Multi-número | — | Validación de `phone_number_id` + `WhatsAppRouter` (un webhook, N números) | — |
| Token | — | `token_provider: Callable[[], Awaitable[str]]` además de `token: str` | — |

### 5.3 Tipos de salida extensibles

Hoy `OutgoingMessage.__init__` valida `type` contra una lista fija. Se propone:

- Un registro de tipos (`register_outgoing_type("whatsapp.template", WhatsAppTemplateMessage)`) que también use `outgoing_message_from_dict`, para que los enhancers estructurados (`SmartMessageEnhancerOpenAI`) puedan producir tipos de extensión.
- Una capacidad declarativa por conector (`connector.supports(message_type) -> bool`) para que el gateway degrade antes de enviar.
- Un `description()` (ya existe) para cada tipo nuevo, así el LLM puede elegirlo.

Conviene registrar esta decisión como **ADR-0002** ("Modelo de capacidades por canal y mensajes de salida extensibles") antes de la fase 5.

### 5.4 Facades públicas

- `cel.connectors.whatsapp`: mantener las exportaciones lazy actuales y sumar `WhatsAppAPIError` y subclases, `SendResult`, `DeliveryStatus` (re-export), `WhatsAppTemplateMessage`, `WhatsAppFlowMessage`, `ServiceWindowTracker` y `WhatsAppDeliveryPolicy`.
- `cel.message_enhancers`: `WhatsAppMarkdownEnhancer` debería aplicar también los límites por tipo (body de 1024 en buttons y CTA, títulos), no solo a texto plano.
- `cel.testing`: builders para cada tipo inbound nuevo, `emit_template_status`, `emit_error` y presets de error (`graph.fail_next(131047)`).
- **Extra `celai-whatsapp`** (opcional, vía `[tool.poetry.extras]`): endpoint de Flows, gestión de templates, commerce, Groups API y Calling API. Al mismo tiempo, **quitar `pywa` como dependencia obligatoria del core** cuando se reemplace `send_document_message`.

### 5.5 Delivery policy recomendada para WhatsApp

| Situación | Comportamiento recomendado |
| --- | --- |
| Respuesta del LLM en streaming | Agrupar oraciones hasta un umbral de caracteres o de tiempo; nunca una burbuja por oración. Typing indicator activo mientras tanto. |
| Respuesta mayor a 4096 | Partir (ya existe) y enviar secuencialmente con pacing. |
| 130429 / 131056 | Backoff exponencial (4^X s, con tope) sin reordenar la cola del destinatario. |
| 131047 | Lanzar `ReengagementWindowClosed` y, si hay `TemplateFallbackPolicy`, enviar el template configurado. |
| Timeout de red sin respuesta | No reintentar automáticamente (podría duplicar); emitir un evento para que la app decida. |
| Tipo no soportado | Degradar a `str(message)` y loguear WARNING. |

---

## 6. Roadmap priorizado

El esfuerzo se expresa en tamaño técnico (S: un módulo y tests; M: varios módulos del conector y del gateway, más builders de test; L: cambios en el core, ADR y bench). Las fases 1 a 7 van al core de celai salvo que se indique otra cosa.

| Fase | Contenido (PR-sized) | Prioridad | Esfuerzo | Depende de | Destino |
| --- | --- | --- | --- | --- | --- |
| 0 — Quick wins de seguridad y correctness | B1-B8, B12-B15, B18-B20: token fuera de la metadata, logging PII-safe (redacción y payload crudo opt-in), validar `phone_number_id`, límites de body y botón, ids de botones estables, caption a `text`, rama `else` en `send_message` | P0 | S-M (2-3 PRs) | — | Core |
| 1 — Cliente Graph tipado | `WhatsAppGraphClient` interno: `SendResult(wamid, message_status)`, `WhatsAppAPIError` y taxonomía, retry/backoff para errores retryables, `api_version` configurable; todos los `send_*` lo usan; `FakeGraphAPI` con presets de errores Meta | P0 | M | 0 | Core |
| 2 — Parser inbound completo | `parse_webhook(data) -> list[InboundEvent]` que recorre `entry[]`/`changes[]`/`messages[]`/`statuses[]`; todos los tipos de 3.1; `InteractiveReply` con ids; audio/voice/video/document/sticker como attachments; `is_voice_message`; `context` y `referral` en metadata; `unsupported`/`system` controlados; usar `url` del webhook cuando esté presente; builders nuevos en `MetaEnvelopeBuilder` | P0 | M-L | 1 (para el `MediaResolver`) | Core (+ `Message.reply_to` / `InteractiveReply` en core) |
| 3 — Estados y eventos | `DeliveryStatus`, hook `on_status` en el conector y `call_event("delivery_status")` en el asistente; dedup de statuses por `(wamid, status)`; reacciones inbound como evento; `biz_opaque_callback_data` | P0 | M | 1, 2 | Core |
| 4 — Delivery policy | Coalescing de oraciones para WhatsApp (nuevo default o `StreamMode` dedicado), pacing por destinatario, manejo de 131056/130429 sin reordenar, documentación de costos | P0 | M | 1 | Core (gateway) — **requiere escenarios de bench** |
| 5 — Media y tipos outbound | ADR-0002, `OutgoingMediaMessage`/`OutgoingLocationMessage`/`OutgoingContactMessage`/`OutgoingReactionMessage`, `MediaSource`, `send_image_message`/`send_voice_message` (OGG/Opus `voice: true`), reemplazo de pywa por upload async, validación MIME/tamaño | P1 (B10 es P0) | L | 1, ADR | Core |
| 6 — Templates + CSW | `WhatsAppTemplateMessage`, `ServiceWindowTracker`, `TemplateFallbackPolicy`, evento `message_template_status_update`, quick replies de templates (`button`) ruteados al asistente | P0/P1 | M | 1, 3 | Core (envío) / extra (gestión de templates) |
| 7 — Interactive nativos | Registro de tipos de extensión; `location_request_message`; CTA URL con header de media y multi-link; Flows (envío + `nfm_reply`); media carousel; validación en `FakeGraphAPI` | P1 | M-L | 5 (registro), 2 | Core (mensajes) / extra (endpoint de Flows) |
| 8 — Operación a escala | `InboundDebounceMiddleware`, `WhatsAppRouter` multi-número, `token_provider`, `max_deliveries` + DLQ en `RedisStreamDispatcher`, dedup post-procesamiento, TLS obligatorio | P1/P2 | M | 1 | Core |
| 9 — Extra `celai-whatsapp` | Endpoint de Flows (data exchange cifrado), gestión de templates, catálogo/SPM/MPM/order, payments regionales, Groups API, Calling API, webhooks de calidad y cuenta, edit/revoke (Coexistence) | P2 | L (varios PRs) | 6, 7 | Extra |

### Notas de secuencia

- Las fases 0 y 1 desbloquean todo lo demás y tienen el menor riesgo de regresión funcional.
- Las fases 2 a 4 tocan el loop del gateway (`process_message`, streaming, eventos del asistente). Según `agent.md`, son cambios profundos: cada PR debe incluir `## Bench impact` y escenarios (por ejemplo, ráfaga de inbound, audio con STT, 131056 inyectado y respuesta larga en streaming).
- El bump de `v25.0` a `v27.0` puede ir en cualquier fase como PR separado, porque `v25.0` sigue soportada hasta 2028-07-29.

---

## 7. Notas de verificación

### 7.1 Verificado contra la documentación pública de Meta (2026-12-21)

| Tema | Dato | Fuente |
| --- | --- | --- |
| Versiones | `v27.0` publicada el 2026-11-04 sin cambios específicos de WhatsApp; `v25.0` disponible hasta 2028-07-29 | [Graph API changelog](https://developers.facebook.com/docs/graph-api/changelog) |
| Ventana de servicio | 24 h; fuera de ella solo templates; error 131047 | [Send messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages) |
| Orden y TTL | El orden de entrega no está garantizado; el TTL por defecto es 30 días (10 min para auth templates) | Send messages |
| Pricing | Cobro por mensaje; desde 2026-10-01 se cobran service messages (free tier de 1.000 por número y por mes) y utility dentro de la CSW (`pricing.type = "regular"`); Free Entry Point window de hasta 7 días | [Pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing) |
| Límites de interactive | Buttons (3, título 20, body 1024), list (10 filas, título 24, descripción 72, botón 20), CTA URL, location request, media carousel (2-10 cards) | [Reply buttons](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-reply-buttons-messages), [List](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-list-messages), [CTA URL](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-cta-url-messages), [Location request](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/location-request-messages), [Media carousel](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-media-carousel-messages) |
| Flows | `interactive.type: "flow"`, `nfm_reply` con `response_json` | [Flow messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-flow-messages), [Response message webhook](https://developers.facebook.com/docs/whatsapp/flows/reference/responsemsgwebhook) |
| Webhooks | Tipos de `messages[]`, `statuses[]`, reintentos hasta 7 días, duplicados y desorden posibles, payload de hasta 3 MB, `url` en webhooks de media desde 2025-10-16 | [Webhooks overview](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview), [Messages webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages) |
| Reacciones | Las enviadas solo generan el status `sent`; el webhook de una reacción quitada llega sin emoji | [Reaction messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/reaction-messages) |
| Media | Formatos y tamaños; URL de descarga válida 5 min y con bearer; IDs de upload 30 días, IDs de webhook 7 días | [Media](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/media) |
| Throughput | 80 mps por defecto (hasta 1.000); pair rate ~1 msg cada 6 s con ráfagas; códigos 130429, 131056, 131057 | [Throughput](https://developers.facebook.com/documentation/business-messaging/whatsapp/throughput) |
| Códigos de error | 0, 4, 190, 368, 80007, 130429, 130472, 130497, 131000, 131005, 131008, 131009, 131016, 131021, 131026, 131031, 131037, 131042, 131045, 131047, 131048, 131049, 131050, 131051, 131052, 131053, 131056, 131057, 131059, 131062, 132000, 132001, 132007, 132012, 132015, 132016, 132018, 132068, 133010, 135000 | [Error codes](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes) |
| BSUID | En webhooks desde abril de 2026; envío a BSUID desde julio de 2026; auth templates no admiten BSUID (131062); evento `system.user_changed_user_id` | [Business-scoped user IDs](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids) |
| Address messages | Solo India | [Address messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/address-messages) |

### 7.2 Pendiente de verificación con una cuenta real

Ninguna de estas afirmaciones se probó contra la API en vivo: este assessment no envió requests a Meta.

| ID | Tema | Qué verificar |
| --- | --- | --- |
| V1 | `call_permission_reply` | Forma exacta del payload y disponibilidad por región. |
| V2 | Catálogo y payments | Requisitos actuales de Commerce Manager y países habilitados para order details. |
| V3 | Lista con una sola sección | Si Meta acepta una sección sin `title` (el doc lo marca como requerido; celai envía `list_title` opcional). |
| V4 | Templates carousel | Límites actuales de cards y de botones por card. |
| V5 | Batching de webhooks | Con qué frecuencia Meta agrupa varios `messages` o `changes` en un mismo POST (celai solo lee el índice 0). |
| V6 | Normalización AR/MX | Si `54911… → 5411…` y `521… → 52…` siguen siendo necesarios en producción o solo para la allow-list de números de prueba. |
| V7 | BSUID (actualización del 2026-11-05) | Detalle de los cambios más recientes y del parent BSUID. |
| V8 | `played` | Disponibilidad del status para voice notes según la versión de API. |
| V9 | `to` sin `+` | Comportamiento exacto del prefijo de país del negocio en números internacionales. |
| V10 | Meta Business Agent | Si aplica a integraciones de terceros como celai (el doc lo describe como plataforma propia de Meta; las respuestas de celai son *service messages*). |
