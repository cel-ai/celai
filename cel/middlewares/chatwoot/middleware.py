"""Chatwoot middleware.

Deprecated: ChatwootMiddleware is out of the active Cel.ai roadmap. It still works
and receives security and statelessness fixes, but it is scheduled for removal in a
future release. Do not build new integrations on it.
"""
import asyncio
import hmac
import re
import secrets
import warnings
from typing import Any, Dict, Optional
from urllib.parse import urljoin
from fastapi import HTTPException
from cel.assistants.base_assistant import BaseAssistant
from cel.gateway.message_gateway import StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.gateway.model.middleware import BaseMiddleware
from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage
from cel.middlewares.chatwoot.assignment_store import (
    DEFAULT_ASSIGNMENT_KEY_PREFIX,
    DEFAULT_ASSIGNMENT_TTL_SECONDS,
    ChatwootAssignmentStore,
    InMemoryChatwootAssignmentStore,
    RedisChatwootAssignmentStore,
)
from cel.middlewares.chatwoot.conversation_manager import ConversationManager
from cel.middlewares.chatwoot.model import ContactLead
from loguru import logger as log


_URL_SAFE_TOKEN = re.compile(r"[A-Za-z0-9._~-]+")


class ChatwootMiddleware(BaseMiddleware):
    """Mirrors conversations into a Chatwoot inbox and lets human agents take over.

    .. deprecated::
        ChatwootMiddleware is out of the active roadmap and scheduled for removal in a
        future release. Instantiating it emits a ``DeprecationWarning``.

    Args:
        base_url, access_key, account_id, inbox_name, auto_create_inbox: Chatwoot settings.
        security_token: Secret in the webhook URL registered in Chatwoot
            (``/middleware/chatwoot/messages/<security_token>``), compared in constant
            time. URL-safe characters only. When omitted a random token is generated
            per process: every pod must share the same token, so set it explicitly
            when running more than one.
        redis: Async Redis client (``redis.asyncio.Redis``) that stores agent
            assignments, shared by every pod. Without it assignments are kept in
            process memory.
        assignment_key_prefix: Redis key prefix of the assignment store.
        assignment_namespace: Optional namespace (tenant/partner) for the Redis keys.
        assignment_ttl_seconds: Expiration of an assignment (default 7 days, None
            never expires).
        assignment_store: Custom ``ChatwootAssignmentStore``, overrides ``redis``.
    """

    def __init__(self,
                 base_url: str,
                 access_key: str,
                 account_id: str,
                 inbox_name: str,
                 auto_create_inbox: bool = True,
                 security_token: Optional[str] = None,
                 redis: Any = None,
                 assignment_key_prefix: str = DEFAULT_ASSIGNMENT_KEY_PREFIX,
                 assignment_namespace: str = "",
                 assignment_ttl_seconds: Optional[int] = DEFAULT_ASSIGNMENT_TTL_SECONDS,
                 assignment_store: Optional[ChatwootAssignmentStore] = None):
        warnings.warn(
            "ChatwootMiddleware is deprecated: it is out of the active roadmap and "
            "scheduled for removal in a future release.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.conversation_manager = None
        self.base_url = base_url    
        self.access_key = access_key
        self.account_id = account_id
        self.inbox_name = inbox_name
        self.auto_create_inbox = auto_create_inbox

        if security_token is None:
            log.warning("ChatwootMiddleware: security_token not set, using a random per-process token. "
                        "Set security_token explicitly when running more than one worker or pod.")
            security_token = secrets.token_urlsafe(32)
        if not isinstance(security_token, str) or not _URL_SAFE_TOKEN.fullmatch(security_token):
            raise ValueError("security_token must be a non-empty string of URL-safe characters "
                             "(letters, digits, '.', '_', '~', '-')")
        self.security_token = security_token

        if assignment_store is not None:
            assert isinstance(assignment_store, ChatwootAssignmentStore), \
                "assignment_store must be an instance of ChatwootAssignmentStore"
            self.assignment_store = assignment_store
        elif redis is not None:
            self.assignment_store = RedisChatwootAssignmentStore(redis,
                                                                 key_prefix=assignment_key_prefix,
                                                                 namespace=assignment_namespace,
                                                                 ttl_seconds=assignment_ttl_seconds)
        else:
            self.assignment_store = InMemoryChatwootAssignmentStore(ttl_seconds=assignment_ttl_seconds)

    def is_valid_security_token(self, security_token: Optional[str]) -> bool:
        if not isinstance(security_token, str):
            return False
        return hmac.compare_digest(security_token.encode("utf-8"), self.security_token.encode("utf-8"))

    def create_contact_from_incoming_message(self, message: Message) -> ContactLead:
        
        return ContactLead(
            identifier=message.lead.get_session_id(),
            name=message.lead.conversation_from.name,
            phone_number=message.lead.conversation_from.phone,
            celai_lead=ConversationLead.serialize(message.lead)
        )

            
    async def startup(self, ctx: MessageGatewayContext):
        
        endpoint_url = await self.setup_routes(ctx.app)
        
        webhook_url = urljoin(ctx.webhook_url, endpoint_url)
        
        self.conversation_manager = ConversationManager(
            base_url=self.base_url,
            access_key=self.access_key,
            webhook_url=webhook_url,
            account_id=self.account_id,
            inbox_name=self.inbox_name
        )
    
        await self.conversation_manager.init(auto_create_inbox=self.auto_create_inbox)
        
        
    async def setup_routes(self, app):
        log.debug("Setting up Chatwoot middleware routes")
        prefix = "/middleware/chatwoot"
        
        
        # Add echo route
        @app.get(prefix + "/echo")
        async def echo():
            return {"status": "ok"}
        
        @app.post(prefix + "/messages/{security_token}", 
                 summary="Incoming message",
                 description="This endpoint receives incoming messages from Chatwoot")
        async def incoming_message(security_token: str, payload: Dict[Any, Any]):
            if not self.is_valid_security_token(security_token):
                raise HTTPException(status_code=401, detail="Unauthorized")
            
            try:
                log.debug(f"Incoming message: {payload}")
                await self.process_webhook(payload)
            except Exception as e:
                log.error(f"Chatwoot Middleware: Error processing incoming message: {e}")
            return {"status": "ok"}

        message_endpoint_url = f"{prefix}/messages/{self.security_token}"
        return message_endpoint_url

    async def process_webhook(self, payload: Dict[Any, Any]):
        """Handle an authenticated Chatwoot webhook payload."""
        if payload.get("event") == "conversation_updated":
            await self.handle_conversation_updated(payload)

        if payload.get("message_type") == "outgoing" and not payload.get("private"):
            await self.handle_agent_message(payload)

    async def handle_conversation_updated(self, payload: Dict[Any, Any]):
        """Record (un)assignments of the conversation to a human agent, so Cel.ai
        stops (or resumes) answering it on every pod."""
        changes = payload.get("changed_attributes") or []
        assignee_id = next((item for item in changes if "assignee_id" in item), {}).get("assignee_id")
        if not assignee_id:
            return

        conversation_id = self._conversation_id_of(payload)
        if conversation_id is None:
            log.warning("Chatwoot conversation_updated without conversation id, assignment ignored")
            return

        if assignee_id.get("current_value"):
            assigned = True
        elif assignee_id.get("previous_value"):
            assigned = False
        else:
            return

        identifier = self._contact_identifier_of(payload, conversation_id)
        await self.assignment_store.set_assigned(conversation_id, identifier=identifier, assigned=assigned)

        conversation = self.conversation_manager.get_conversation_by_id(conversation_id) \
            if self.conversation_manager else None
        if conversation:
            conversation.assigned = assigned
        log.debug(f"Conversation {conversation_id} {'assigned to' if assigned else 'unassigned from'} "
                  f"an agent, marking it in Celai")

    async def handle_agent_message(self, payload: Dict[Any, Any]):
        """Forward a public message written by an agent in Chatwoot to the user."""
        content = payload.get("content") or ""
        if content.startswith("[LOLA]: "):
            # This is a message from Celai, we can ignore it
            log.debug("Ignoring Celai message from Chatwoot")
            return

        celai_lead = payload.get("conversation", {}).get("custom_attributes", {}).get("celai_lead")
        if not celai_lead:
            log.error("No celai_lead found in the message payload", payload=payload)
            return

        # Deserialize the lead, context aware
        lead = ConversationLead.deserialize(celai_lead)
        await lead.connector.send_text_message(lead=lead, text=content)
        log.debug(f"Message from Chatwoot sent to lead: {lead.get_session_id()} with content: {content}")

    @staticmethod
    def _conversation_id_of(payload: Dict[Any, Any]):
        messages = payload.get("messages") or []
        if messages and messages[-1].get("conversation_id") is not None:
            return messages[-1].get("conversation_id")
        return payload.get("id")

    def _contact_identifier_of(self, payload: Dict[Any, Any], conversation_id) -> Optional[str]:
        identifier = ((payload.get("meta") or {}).get("sender") or {}).get("identifier")
        if identifier:
            return identifier

        if self.conversation_manager:
            conversation = self.conversation_manager.get_conversation_by_id(conversation_id)
            if conversation:
                return conversation.identifier

        celai_lead = (payload.get("custom_attributes") or {}).get("celai_lead")
        if celai_lead:
            try:
                return ConversationLead.deserialize(celai_lead).get_session_id()
            except Exception as e:
                log.warning(f"Chatwoot: cannot read celai_lead of conversation {conversation_id}: {e}")
        return None

    async def incoming_message(self,  message: Message, connector: BaseConnector, assistant: BaseAssistant):
        
        try:
            assert self.conversation_manager is not None, "ChatwootMiddleware is not initialized"
            
            cto = self.create_contact_from_incoming_message(message)
            asyncio.create_task(self.conversation_manager.send_incoming_text_message(cto, message.text))
            
            conv = await self.conversation_manager.get_conversation(cto.identifier)
            if await self.assignment_store.is_assigned(conversation_id=conv.id if conv else None,
                                                       identifier=cto.identifier):
                log.warning(f"Session {cto.identifier} is assigned to an agent, skipping Celai response")
                return False
            
            return True
        except Exception as e:
            log.error(f"Middleware Chatwoot: Error processing incoming message: {e}")
            return True
    
    
    
    async def outgoing_message(self, 
                               message: OutgoingMessage, 
                               connector: BaseConnector, 
                               assistant: BaseAssistant,
                               is_partial: bool = False, 
                               is_summary: bool = False,
                               mode: StreamMode = None):
        
        try:
            assert self.conversation_manager is not None, "ChatwootMiddleware is not initialized"
                    
            if (mode == StreamMode.FULL and not is_summary) or (mode != StreamMode.FULL and is_summary):
                cto = self.create_contact_from_incoming_message(message)
                asyncio.create_task(self.conversation_manager.send_outgoing_text_message(cto,  '[LOLA]: ' + str(message)))
            
            return True
        except Exception as e:
            log.error(f"Middleware Chatwoot: Error processing outgoing message: {e}")
            return True
