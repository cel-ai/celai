import asyncio
import hmac
import inspect
import warnings
from typing import Callable, Sequence
from langsmith import tracing_context
from loguru import logger as log
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger as log

from cel.assistants.common import EventResponse
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.comms.sentense_detection import streaming_sentence_detector_async
from cel.gateway.model.base_connector import BaseConnector
from cel.assistants.base_assistant import BaseAssistant
from cel.gateway.http_callbacks import HttpCallbackProvider
from cel.gateway.model.message import ConversationLead, Message 
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.gateway.model.middleware import BaseMiddleware
from cel.gateway.model.outgoing import OutgoingMessage, OutgoingTextMessage
from cel.gateway.session_lock import (
    BaseSessionLockProvider,
    SessionLockTimeoutError,
    build_session_lock_key,
)
from cel.message_enhancers.base_message_enhancer import BaseMessageEnhancer, enhancer_name
from cel.message_enhancers.default_message_enhancer import DefaultMessageEnhancer
from cel.message_enhancers.message_enhancer_pipeline import (
    MessageEnhancerPipeline,
    MessageEnhancerSpec,
    MessageEnhancerStage,
)


DEFAULT_CHARS_SLEEP_TIME_RATIO = 25

SINGLETON_REMOVAL_VERSION = "0.9.0"


def _warn_singleton_deprecated(what: str, stacklevel: int = 3):
    warnings.warn(
        f"{what} is deprecated and scheduled for removal in {SINGLETON_REMOVAL_VERSION}. "
        "The MessageGateway singleton is process-global state: it breaks with several gateways "
        "in one process and hides dependencies that must be explicit to scale horizontally. "
        "Keep a reference to the gateway you created instead (connectors expose it as "
        "        connector.gateway).",
        DeprecationWarning,
        stacklevel=stacklevel,
    )


def _resolve_message_enhancer(message_enhancer: MessageEnhancerSpec | None):
    if message_enhancer is None:
        return DefaultMessageEnhancer()
    if isinstance(message_enhancer, BaseMessageEnhancer):
        return message_enhancer
    if isinstance(message_enhancer, Sequence) and not isinstance(message_enhancer, (str, bytes)):
        return MessageEnhancerPipeline(message_enhancer)
    if not callable(message_enhancer):
        raise TypeError(
            "message_enhancer must be None, a message enhancer, a MessageEnhancerPipeline "
            f"or a sequence of message enhancers, got {type(message_enhancer).__name__}"
        )
    return message_enhancer


class _MessageGatewayMeta(type):
    """Warns on class-level reads and writes of the deprecated ``MessageGateway._instance``."""

    @property
    def _instance(cls):
        _warn_singleton_deprecated("MessageGateway._instance")
        return MessageGateway._singleton

    @_instance.setter
    def _instance(cls, value):
        _warn_singleton_deprecated("MessageGateway._instance")
        MessageGateway._singleton = value

class StreamMode:
    """
    StreamMode is a class that defines different modes for streaming messages.

    Attributes:
        DIRECT (str): The response is sent as soon as it is ready.
        WORD (str): TODO: not implemented yet.
        SENTENCE (str): pySBD based streaming sentence detector available.
        FULL (str): The whole response is sent at once.
    """
    # the response is sent as soon as it is ready
    DIRECT = "direct"
    # TODO: not implemented yet
    WORD = "word"
    
    # pySBD based streaming sentence detector available
    SENTENCE = "sentence"
    
    # the whole response is sent at once
    FULL = "full"


class MessageGateway(metaclass=_MessageGatewayMeta):
    """ A message gateway for handling messages from different sources.
    MessageGateway is a FastAPI application that can be run as a standalone server. It can be used to
    handle messages from different sources and send them to an assistant for processing.
    
    Since the gateway is a FastAPI application, it can be extended with additional routes and middlewares.
    We strongly recommend using async functions for the middlewares and the routes in connectors.
    Avoid using blocking code in all components of the gateway and the connectors.
    

    Args:
        - webhook_url (str): The webhook url for the gateway. This is the url that the 
        connectors will use to send messages to the gateway. It should be a public url with ssl.
        If you are running the gateway locally, you can use ngrok to create a public url for your local server.
        This is required for connectors that need to receive messages from external sources in a webhook.
        No need to set this if you are using the gateway in a local environment.
        
        - host (str, optional): The host for the gateway. Defaults to '127.0.0.1'.
        
        - port (int, optional): The port for the gateway. Defaults to 8000.
        
        - assistant (BaseAssistant, optional): The assistant to use for processing messages. 
        Defaults to None.
        
        - delivery_rate_control (bool, optional): If True, the gateway will control the delivery rate
        of messages based on the length of the message. Defaults to True. Only available in StreamMode.SENTENCE
        this is useful to prevent the assistant from sending messages too fast to the user. A delay is added
        between messages based on the length of the message.
        
        - delivery_rate_control_ratio (int, optional): The ratio of characters to sleep time. Defaults to 25.
        
        - middlewares (list[Callable[[Message, BaseConnector], bool]], optional): A list of middlewares to
        process messages before they are sent to the assistant. Defaults to None.
        
        - message_enhancer (optional): Turns each genAI text into the OutgoingMessage sent to the
        connector. Accepts an async callable ``(lead, text, is_partial) -> OutgoingMessage``, a
        BaseMessageEnhancer, a MessageEnhancerPipeline, or a list of enhancers (wrapped in a
        MessageEnhancerPipeline and run in order). Defaults to None (DefaultMessageEnhancer).
        More enhancers can be appended later with register_enhancer().
        
        - gateway_api_key (str, optional): An API key for securing the gateway admin routes. If set, the
        gateway will require the API key to be sent in the header of every request to /gateway/* and
        /middlewares/*. If not set (None or empty), those routes are not exposed at all. Defaults to None.
        
        - gateway_api_key_header (str, optional): The header key for the API key. Defaults to "x-api-key".
        
        - auto_voice_response (bool, optional): If True, the gateway will automatically send voice messages in 
        response to text messages from users. Defaults to False.
        
        - session_lock (BaseSessionLockProvider, optional): Serializes process_message() per session:
        a message waits until the previous message of the same session went through incoming
        middlewares, the assistant and response delivery. Use InMemorySessionLockProvider for a
        single worker and RedisSessionLockProvider for multiple workers or pods. Defaults to None
        (no locking). If the lock cannot be acquired before the provider's timeout, the message
        is dropped and an error is logged.
        
        - session_lock_key_fn (Callable[[ConversationLead], str], optional): Builds the lock key of a
        lead, overriding the default (the lead session id). Defaults to None.
        
        - include_partner_id (bool, optional): Scope the default lock key by the lead's partner_id
        (attribute or metadata["partner_id"]) when present. Defaults to False.

    Deprecated: the singleton accessors ``MessageGateway.instance()`` and
    ``MessageGateway._instance`` still return the last gateway created, but emit a
    ``DeprecationWarning`` and will be removed in 0.9.0. Keep a reference to the
    gateway instead; connectors expose it as ``connector.gateway``.
    """

    # Last gateway created, kept only for the deprecated singleton accessors.
    _singleton = None

    @staticmethod
    def instance():
        """Deprecated, scheduled for removal in 0.9.0: returns the last gateway created."""
        _warn_singleton_deprecated("MessageGateway.instance()")
        if MessageGateway._singleton is None:
            raise Exception("MessageGateway not initialized")
        return MessageGateway._singleton

    @property
    def _instance(self):
        _warn_singleton_deprecated("MessageGateway._instance")
        return MessageGateway._singleton

    @_instance.setter
    def _instance(self, value):
        _warn_singleton_deprecated("MessageGateway._instance")
        MessageGateway._singleton = value

    def __init__(self, 
                 assistant: BaseAssistant = None,
                 host: str = '127.0.0.1', 
                 port: int = 8000,
                 webhook_url: str = None,
                 delivery_rate_control: bool = False,
                 delivery_rate_control_ratio: int = DEFAULT_CHARS_SLEEP_TIME_RATIO,
                 middlewares: list[Callable[[Message, BaseConnector], bool]] = None,
                 message_enhancer: MessageEnhancerSpec = None,
                 gateway_api_key: str = None,
                 gateway_api_key_header: str = "x-api-key",
                 auto_voice_response: bool = False,
                 on_startup: list[Callable] = None,
                 session_lock: BaseSessionLockProvider = None,
                 session_lock_key_fn: Callable[[ConversationLead], str] = None,
                 include_partner_id: bool = False
                ):
        MessageGateway._singleton = self
        self.callbacks_manager = HttpCallbackProvider()
        self.webhook_url = webhook_url or f"http://{host}:{port}"
        self.host = host
        self.port = port
        self.connectors : list[BaseConnector] = []
        self.paused: bool = False
        self.secured_paths = ["/gateway", "/middlewares"]
        self.on_startup = on_startup
        
        self.app = FastAPI(
            title="Message Gateway",
            description="A message gateway for handling messages from different sources",
            on_startup=[self.__startup],
            on_shutdown=[self.__shutdown]
        )
        
        self.gateway_api_key = gateway_api_key or None
        self.gateway_api_key_header = gateway_api_key_header

        if self.gateway_api_key:
            def path_is_secure(path: str):
                for p in self.secured_paths:
                    if path.startswith(p):
                        return True
                return False
            
            
            @self.app.middleware("http")
            async def secure_middleware(request: Request, call_next):
                
                if path_is_secure(request.url.path):
                    # The request must not reach the route handler when the key is
                    # missing or wrong: calling call_next first would execute the
                    # protected action and only then dress the response as a 401.
                    key = request.headers.get(self.gateway_api_key_header)
                    if key is None:
                        log.error(f"API key not found in headers: {request.url}")
                        log.warning(f"Add your API Key into header: {self.gateway_api_key_header}")
                        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
                    
                    if not self.is_valid_api_key(key):
                        log.error(f"Invalid API key: {request.url}")
                        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
                
                response = await call_next(request)
                return response
            
        health_router = APIRouter(prefix="/health", tags=["health"])
        
        @health_router.get("/")
        async def health():
            warnings = self.security_warnings()
            if warnings:
                return {"status": "ok", "warnings": warnings}
            return {"status": "ok"}
        
        self.app.include_router(health_router)
        if self.gateway_api_key:
            self.app.include_router(self.base_routes())
        else:
            log.warning("/gateway admin routes (pause, resume) are disabled because "
                        "gateway_api_key is not set")
        self.assistant: BaseAssistant = assistant
        self.delivery_rate_control = delivery_rate_control
        self.delivery_rate_control_ratio = delivery_rate_control_ratio
        self.middlewares = middlewares or []
        self.message_enhancer = _resolve_message_enhancer(message_enhancer)
        self.auto_voice_response = auto_voice_response
        assert session_lock is None or isinstance(session_lock, BaseSessionLockProvider),\
            "session_lock must be an instance of BaseSessionLockProvider"
        self.session_lock = session_lock
        self.session_lock_key_fn = session_lock_key_fn
        self.include_partner_id = include_partner_id
        
    def register_middleware(self, 
                            middleware: Callable[[Message, BaseConnector, BaseAssistant], bool]):
        self.middlewares.append(middleware)
        log.debug(f"Middleware {middleware.__class__.__name__} registered")
        # if middleware has a setup method, call it, passing self.app as the argument
        # only if the setup method has one argument
        if hasattr(middleware, "setup"):
            if not self.gateway_api_key:
                log.warning(f"HTTP routes of middleware {middleware.__class__.__name__} are not exposed "
                            f"under /middlewares because gateway_api_key is not set")
                return
            try:
                # get middleware class name
                name = middleware.__class__.__name__
                # create a router with prefix: middlewares
                router = APIRouter(prefix=f"/middlewares/{name}", tags=["middlewares"])
                middleware.setup(router)
                # register the router with the app
                self.app.include_router(router)
            except Exception as e:
                log.error(f"Error setting up middleware: {e}")

    def register_enhancer(self, enhancer: MessageEnhancerStage) -> MessageEnhancerPipeline:
        """Append an enhancer stage, run after the enhancers already configured.

        The gateway enhancer becomes a MessageEnhancerPipeline if it was not one already.
        A DefaultMessageEnhancer is dropped rather than kept as the first stage, since the
        pipeline starts from the same plain text message. Returns the pipeline."""
        current = self.message_enhancer
        if isinstance(current, MessageEnhancerPipeline):
            current.add(enhancer)
        elif type(current) is DefaultMessageEnhancer:
            self.message_enhancer = MessageEnhancerPipeline([enhancer])
        else:
            self.message_enhancer = MessageEnhancerPipeline([current, enhancer])
        log.debug(f"Message enhancer {enhancer_name(enhancer)} registered")
        return self.message_enhancer
        
        
        
    def is_valid_api_key(self, key: str | None) -> bool:
        if not self.gateway_api_key or not isinstance(key, str):
            return False
        return hmac.compare_digest(key.encode("utf-8"), self.gateway_api_key.encode("utf-8"))

    def base_routes(self):
       
        router = APIRouter(prefix="/gateway", 
                           tags=["gateway"])
                
        @router.post("/pause")
        async def post_pause():
            self.pause()
            return {"message": "paused"}
        
        @router.post("/resume")
        async def post_resume():
            self.resume()
            return {"message": "resumed"}
        
        return router

    def pause(self):
        """Stop processing incoming messages. While paused, process_message() drops
        every message before any middleware, command, event or assistant runs.
        Connectors are notified through their pause() hook but do not filter messages."""
        self.paused = True
        log.warning("Message gateway paused: incoming messages will be ignored")
        for connector in self.connectors:
            connector.pause()

    def resume(self):
        """Resume processing incoming messages after pause()."""
        self.paused = False
        log.warning("Message gateway resumed: incoming messages will be processed")
        for connector in self.connectors:
            connector.resume()
        
    def __startup(self):
        log.debug("Starting message gateway")
        for connector in self.connectors:
            connector.startup(self.get_context())
            
        for middleware in self.middlewares:
            # if middlerware implments BaseMiddleware, call the startup method
            if hasattr(middleware, "startup"):
                # if startup is async 
                asyncio.create_task(middleware.startup(self.get_context()))
            
        if self.on_startup:
            self.on_startup(self.get_context())
                
    
    async def __shutdown(self):
        log.debug("Shutting down message gateway")
        context = self.get_context()
        for connector in self.connectors:
            shutdown_method = connector.shutdown
            if inspect.iscoroutinefunction(shutdown_method):
                await shutdown_method(context)
            else:
                result = shutdown_method(context)
                if inspect.isawaitable(result):
                    await result

    def security_warnings(self) -> list[dict]:
        """Security warnings reported by the registered connectors."""
        warnings = []
        for connector in self.connectors:
            get_warnings = getattr(connector, "security_warnings", None)
            if not callable(get_warnings):
                continue
            try:
                name = connector.name()
                for warning in get_warnings() or []:
                    warnings.append({"connector": name, **warning})
            except Exception as e:
                log.error(f"Error reading security warnings from connector: {e}")
        return warnings

    def get_context(self):
        return MessageGatewayContext(router=APIRouter(), webhook_url=self.webhook_url, app=self.app)
    
    
    async def process_incoming_msg_middlewares(self, message: Message):
        try:
            for middleware in self.middlewares:
                # if middleware is instance of BaseMiddleware
                if isinstance(middleware, BaseMiddleware):
                    res = await middleware.incoming_message(message, message.lead.connector, self.assistant)
                else:
                    res = await middleware(message, message.lead.connector, self.assistant)
                    
                # Break the chain if any middleware returns False
                if not res:
                    log.error(f"Middleware {type(middleware)} rejected message: {message.text}")
                    return False
            return True
        except Exception as e:
            log.error(f"Middleware error processing incoming msg: {e}")
            return False
        
        
    async def process_outgoing_msg_middlewares(self, 
                                                 message: OutgoingMessage, 
                                                 is_partial=False, 
                                                 is_summary=False, 
                                                 mode: StreamMode = None):
        try:
            for middleware in self.middlewares:
                # if middleware is instance of BaseMiddleware
                if isinstance(middleware, BaseMiddleware):
                    res = await middleware.outgoing_message(message, 
                                                            message.lead.connector, 
                                                            self.assistant,
                                                            is_partial=is_partial,
                                                            is_summary=is_summary,
                                                            mode=mode)

                    # Break the chain if any middleware returns False
                    if not res:
                        log.error(f"Middleware {type(middleware)} rejected outgoing message: {message}")
                        return False
                    
            return True
        except Exception as e:
            log.error(f"Middleware error processing outgoing msg: {e}")
            return False        
        
    async def __process_events(self, message: Message):
        try:
            connector = message.lead.connector
            res = await self.assistant.call_event("message", message.lead, message)
            assert res is None or isinstance(res, EventResponse)
            
            if res is None:
                log.debug(f"Event: 'message' response is None for message: {message.text}")

            if res is not None and res.disable_ai_response:
                log.warning(f"Event 'message' response has disabled AI response for message: {message.text}")
                return False
            
            return True
        except Exception as e:
            log.error(f"Error processing events: {e}")
            return True
        
    async def __process_client_command(self, message: Message):
        # client commands are commands that are sent by the user to the assistant
        # message.text should be in the format: /command arg1 arg2 arg3
        text = message.text or ''
        if not text.startswith("/"):
            return True
        
        log.warning(f"Got a client command: {message.text}")
        parts = message.text.split(" ")
        command = parts[0][1:]
        args = parts[1:]
        
        # will return false if the command is handled by the assistant implementation
        cmd_executed = not await self.assistant.eval_client_command(
                                                            command=command,
                                                            args=args, 
                                                            message=message)
        
        # if the command was executed by the assistant, return False
        if cmd_executed:
            return False
        
        
        stream = self.assistant.process_client_command(message.lead, command, args)
        async for sentence in stream:
            await message.lead.connector.send_text_message(message.lead, sentence)
            
        return False


    async def process_message(self, message: Message, mode: StreamMode = StreamMode.SENTENCE, capture_response: bool = False):
        """Process a message using the assistant. 
        The message is sent to the assistant for processing.
        
        Args:
            - message (Message): The message to process.
            - mode (StreamMode, optional): The mode for streaming the response. Defaults to StreamMode.SENTENCE.
            - capture_repsonse (bool, optional): If True, the response is captured and returned as a generator.
            if False, the response from genAI is sent to the client immediately by the gateway. Defaults to False.
            Look at capture_repsonse as a fire and forget mode when set to False.
            Set to True if you want to capture the response and process it in the connector code. For example,
            if you are building a voice assistant, you can capture the response and use it to synthesize speech.
            
            Fire and Forget use example:
            ```python
            async for chunk in gateway.process_message(message, mode=StreamMode.SENTENCE):
                pass
            ```
            That's it. The gateway will send the response to the user.
            
            Capture response use example:
            ```python
            async for chunk in gateway.process_message(message, mode=StreamMode.SENTENCE, capture_repsonse=True):
                # HERE: process the chunk
                # THEN send the chunk to the user
            ```

            While the gateway is paused (see pause()), the message is dropped before
            any middleware, command, event or assistant call, and nothing is yielded.

            When a session_lock is configured, the session lock is acquired before the incoming
            middlewares and held until the response has been delivered (with capture_response=True,
            until the caller finishes consuming or closes the generator).
        """
        if self.paused:
            lead = getattr(message, "lead", None)
            session = lead.get_session_id() if lead is not None else None
            log.warning(f"Message gateway is paused, ignoring message from session: {session}")
            return

        lead = message.lead if isinstance(message, Message) else None
        if self.session_lock is None or lead is None:
            async for chunk in self._process_message_turn(message, mode, capture_response):
                yield chunk
            return

        try:
            lock_key = self.get_session_lock_key(lead)
        except Exception as e:
            log.error(f"Message Gateway Error: cannot build session lock key: {e}")
            raise ValueError("Message Gateway Error") from e

        try:
            handle = await self.session_lock.acquire(lock_key)
        except SessionLockTimeoutError as e:
            log.error(f"Dropping message from session {lead.get_session_id()}: {e}")
            return

        try:
            async for chunk in self._process_message_turn(message, mode, capture_response):
                yield chunk
        finally:
            try:
                await self.session_lock.release(handle)
            except Exception as e:
                log.error(f"Error releasing session lock '{lock_key}': {e}")

    def get_session_lock_key(self, lead: ConversationLead) -> str:
        """Lock key used by the session lock for this lead."""
        return build_session_lock_key(lead,
                                      include_partner_id=self.include_partner_id,
                                      lock_key_fn=self.session_lock_key_fn)

    async def _process_message_turn(self, message: Message, mode: StreamMode, capture_response: bool):
        try:
            assert message is not None, "Message is None"
            assert isinstance(message, Message), "Message is not of type Message"
            # assert mode in [StreamMode.SENTENCE, 
            #                 StreamMode.FULL, 
            #                 StreamMode.DIRECT], "Invalid StreamMode"
            
            
            log.warning(f"Handling message: {message}")
            connector = message.lead.connector
            lead = message.lead
            
            if not await self.process_incoming_msg_middlewares(message):
                log.warning(f"Message {message.lead.get_session_id()} rejected by middlewares")
                return
            
            if not await self.__process_client_command(message):
                return
            
            if not await self.__process_events(message):
                log.warning("Event response has disabled AI response")
                return
            
            await connector.send_typing_action(lead)
            if self.assistant:

                # Langsmith Tracing 
                from langsmith.run_trees import RunTree
                rt = RunTree(name="Chat Message")
                try:
                    rt.add_metadata({
                        "session_id": lead.get_session_id(),
                        "lead_metadata": lead.metadata
                    })
                    rt.add_tags(["message", lead.connector_name])
                    
                    with tracing_context(parent=rt):
                        stream = self.assistant.new_message(message, {})
                        content = ''
                        
                        if mode == StreamMode.SENTENCE:
                            rt.add_tags("sentence")
                            async for sentence in streaming_sentence_detector_async(stream): 
                                assert isinstance(sentence, StreamContentChunk), "stream must be a StreamChunk"
                                content += sentence.content
                                
                                if capture_response:
                                    yield sentence
                                    # pass
                                else:
                                    # Send the sentence to the connector
                                    await self.dispatch_outgoing_genai_message(message, 
                                                                        text=sentence.content, 
                                                                        is_partial=sentence.is_partial,
                                                                        mode=mode)
                                    await connector.send_typing_action(message.lead)
                                    # Time delation based on the length of the sentence
                                    if self.delivery_rate_control:
                                        length = len(sentence.content)
                                        wait_time = length / self.delivery_rate_control_ratio
                                        await asyncio.sleep(wait_time)


                        if mode == StreamMode.DIRECT:
                            rt.add_tags("direct")
                            async for chunk in stream:
                                assert isinstance(chunk, StreamContentChunk), "stream must be a StreamChunk"
                                content += chunk.content
                                
                                if capture_response:
                                    yield chunk
                                    # pass
                                else:
                                    await self.dispatch_outgoing_genai_message(message, 
                                                                               text=chunk.content, 
                                                                               is_partial=chunk.is_partial,
                                                                               mode=mode)                                
                                    
                                    await connector.send_typing_action(message.lead)
                            ## The summary message are not sent to client
                            await self.dispatch_outgoing_genai_message(message, 
                                                                   text=content, 
                                                                   is_partial=False, 
                                                                   is_summary=True,
                                                                   mode=mode)

                        
                        if mode == StreamMode.FULL:
                            rt.add_tags("full")
                            await connector.send_typing_action(message.lead)
                            async for chunk in stream:
                                assert isinstance(chunk, StreamContentChunk), "stream must be a StreamChunk"
                                content += chunk.content
                                
                            if content.strip():
                                if capture_response:
                                    yield chunk
                                    # pass
                                else:
                                    await self.dispatch_outgoing_genai_message(message, 
                                                                               text=content, 
                                                                               is_partial=False,
                                                                               mode=mode)                                
                                
                        
                        log.debug(f"Assistant response: {content}")
                        
                except Exception as e:
                    rt.end(error=str(e))
                    raise e
                finally:
                    rt.end()
                    rt.post()
            else: 
                log.critical("No assistant available")
                if capture_response:
                    yield "No assistant available"
                    # pass
                else:
                    await connector.send_text_message(message.lead, text="No assistant available")
        except Exception as e:
            log.error(f"Message Gateway Error: {e}")
            raise ValueError("Message Gateway Error") from e

    @staticmethod
    async def send_text_message(lead: ConversationLead, 
                                text: str, 
                                source_message: Message = None, 
                                is_partial=True):
        assert isinstance(lead, ConversationLead), "lead must be an instance of ConversationLead"
        assert isinstance(text, str), "text must be a string"
        assert source_message is None or isinstance(source_message, Message), "source_message must be an instance of Message"
        connector = lead.connector
        
        # await connector.send_text_message(lead, text)
        # create outgoing message
        message = OutgoingTextMessage(content=text, lead=lead, is_partial=is_partial)
        await connector.send_message(message)


    async def dispatch_outgoing_genai_message(self, 
                                              src_message: Message, 
                                              text: str, 
                                              is_partial=False,
                                              is_summary=False,
                                              mode: StreamMode = None):
        assert isinstance(src_message, Message), "src_message must be an instance of Message"
        lead = src_message.lead
        assert isinstance(text, str),\
            "text must be a string"
        assert isinstance(lead.connector, BaseConnector),\
            "connector must be an instance of BaseConnector"
        connector = lead.connector
        
        msg = await self.message_enhancer(lead, text, is_partial)

        assert isinstance(msg, OutgoingMessage), "message enhancer must return an instance of OutgoingMessage"        

        await self.process_outgoing_msg_middlewares(msg, is_partial=is_partial, is_summary=is_summary, mode=mode)

        # Summary messages are not sent to the connector
        # They are used for logging and debugging or middleware processing
        if is_summary:
            return

        await connector.send_message(msg)
        
        if not is_partial and src_message.isSTT and self.auto_voice_response:
            await connector.send_typing_action(lead)
            if isinstance(msg, OutgoingTextMessage):
                await connector.send_voice_message(lead, msg.content)



    def register_connector(self, connector: BaseConnector):
        assert isinstance(connector, BaseConnector), "Connector must be an instance of BaseConnector"
        conn = connector.get_router()
        assert conn is None or\
            isinstance(conn, APIRouter) or\
            isinstance(conn, FastAPI), "Router must be an instance of APIRouter or FastAPI"
        
        if conn is None:
            log.warning(f"Connector {connector.name()} has no router")
        else:
            if isinstance(conn, FastAPI):
                self.app.mount(f"/{connector.name()}", conn)
            else:
                self.app.include_router(conn)

        self.connectors.append(connector)
        connector.set_gateway(self)

    def run(self, enable_ngrok: bool = False):
        # check if uvicorn is installed
        try:
            import uvicorn
        except ImportError:
            log.error("Uvicorn is not installed. Please install uvicorn to run the gateway")
            return
    
        if enable_ngrok:
            
            try:
                import ngrok
            except ImportError:
                log.error("Ngrok is not installed."
                    "Please install ngrok to run the gateway with ngrok. "
                    "Execute the following command to install ngrok: "
                    "pip install ngrok")
                return
            

            log.info("Starting ngrok session")
            async def setup():
                session = await ngrok.SessionBuilder().authtoken_from_env().connect()
                listener = await session.http_endpoint().listen()
                log.info(f"Ngrok public endpoint: {listener.url()}")
                self.webhook_url = listener.url()
                
                # Bind this session to the gateway host and port
                forwardto = f"{self.host}:{self.port}"
                listener.forward(forwardto)
                log.info(f"Forwarding established from {listener.url()} to {forwardto}")

            asyncio.run(setup())
            # uvicorn.run(app=self.app)
            uvicorn.run(self.app, host=self.host, port=self.port)
            return 
                
        
        else:
            uvicorn.run(self.app, host=self.host, port=self.port)
            return

            
        
