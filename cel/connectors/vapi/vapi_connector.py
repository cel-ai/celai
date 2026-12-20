""" VAPI Connector
    This connector is used to connect to the VAPI platform.
    It is a dummy connector that will be used to test the streaming capabilities of the platform.
    
    The VAPI platform is a platform that allows the creation of voice assistants.
    
    This connector will use DIRECT stream mode to send messages to the platform. Core events,
    and Middleware events are availables.
    
    Smart Message Enhancer is disabled for this connector. No need to implement it.
    
    Based on: 
    https://github.com/VapiAI/server-side-example-python-flask/blob/main/app/api/custom_llm.py
    
"""

from fastapi.responses import StreamingResponse
from loguru import logger as log
from typing import Any, Callable, Dict
from fastapi import APIRouter, BackgroundTasks, Request, Response
from loguru import logger as log
import shortuuid
import json
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.connectors.vapi.model.vapi_message import VAPIMessage
from cel.connectors.vapi.utils import create_chunk_response
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.message_gateway import StreamMode
from cel.gateway.model.message import Message
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.gateway.model.outgoing import OutgoingMessage


UNAUTHENTICATED_DEPRECATED_WARNING = (
    "VAPIConnector has no authentication on POST /vapi/chat/completions: anyone who can "
    "reach the endpoint can abuse the LLM and its tools (generating costs), impersonate "
    "sessions, and exfiltrate conversation context via the stream. "
    "VAPIConnector is also unmaintained: it has not been updated in over a year and "
    "probably does not work. Do not expose it publicly."
)


class VAPIConnector(BaseConnector):
    
    endpoint = '/chat/completions'
       
    def __init__(self):
        log.debug("Creating VAPI connector")
        self.prefix = '/vapi'
        self.router = APIRouter(prefix=self.prefix)
        # generate shortuuid for security token
        self.__create_routes(self.router)
        log.warning(UNAUTHENTICATED_DEPRECATED_WARNING)

    def security_warnings(self) -> list[dict]:
        return [{"code": "unauthenticated_unmaintained",
                 "message": UNAUTHENTICATED_DEPRECATED_WARNING}]
    

    
    def on_message(self, listener: Callable[[Message, StreamMode], None]):
        self.__on_message = listener

    def __create_routes(self, router: APIRouter):
        
        @router.post(f"{VAPIConnector.endpoint}")
        async def chat_complition(request: Request, background_tasks: BackgroundTasks):
            data = await request.json()
            streaming = data.get('stream', False)
            if streaming:
                log.debug("Streaming response")
                return StreamingResponse(self.__process_stream(data), media_type='text/event-stream')
            
            else:
                #  TODO:
                raise NotImplementedError("Non-streaming response is not implemented yet")
        

            
    async def __process_stream(self, payload: dict):
        try:
            log.debug(f"Received VAPI text for Stream Processing: {payload}")
            
            msg = await VAPIMessage.load_from_message(payload, connector=self)
            
                        
            if self.gateway:
                id = "vapi-" + shortuuid.uuid()
                async for chunk in self.gateway.process_message(msg, mode=StreamMode.DIRECT, capture_response=True):
                    assert isinstance(chunk, StreamContentChunk), "stream chunk must be a StreamContentChunk object"
                    yield f"data: {json.dumps(create_chunk_response(id=id, text=chunk.content))}\n\n"
                
                # end of stream 
                yield f"data: {json.dumps(create_chunk_response(id=id))}\n\n"
                
        except Exception as e:
            log.error(f"Error processing VAPI message: {e}")
                   
    
    async def send_text_message(self, lead: TelegramLead, text: str, metadata: dict = {}, is_partial: bool = True):
        log.warning("send_text_message must be implemented in VAPI connector")


    async def send_select_message(self, 
                                  lead: TelegramLead, 
                                  text: str, 
                                  options: list[str], 
                                  metadata: dict = {}, 
                                  is_partial: bool = True):
        log.warning("send_select_message must be implemented in VAPI connector")

    async def send_link_message(self, 
                                lead: TelegramLead, 
                                text: str, 
                                links: list, 
                                metadata: dict = {}, 
                                is_partial: bool = True):
        log.warning("send_link_message must be implemented in VAPI connector")

        
    async def send_typing_action(self, lead: TelegramLead):
        log.warning("send_typing_action must be implemented in VAPI connector")
        
        
        
    async def send_message(self, message: OutgoingMessage):
        log.warning("send_message must be implemented in VAPI connector")
        
        
    # TODO: Implement a disambiguation name for the connector
    # in order to support multiple instances of the same connector 
    # in the same assistant. Follow the TelegramConnector for reference.
    def name(self) -> str:
        return "vapi"
    
    def set_gateway(self, gateway):
        from cel.gateway.message_gateway import MessageGateway
        assert isinstance(gateway, MessageGateway), \
            "gateway must be an instance of MessageGateway"
        self.gateway = gateway    
        
    def get_router(self) -> APIRouter:
        return self.router
    
    def startup(self, context: MessageGatewayContext):
        # verify if the webhook_url is set and is HTTPS
        assert context.webhook_url, "webhook_url must be set in the context"
        assert context.webhook_url.startswith("https"),\
            f"webhook_url must be HTTPS, got: {context.webhook_url}.\
            Be sure that your url is public and has a valid SSL certificate."
        
        webhook_url = f"{context.webhook_url}{self.prefix}{VAPIConnector.endpoint}"
        log.debug(f"Starting VAPI connector with url: {webhook_url}")
        log.debug("Be sure to setup this url in the VAPI Assistant, \
            go to Assistant Settings -> Model and select Custom LLM.\
            Then set the url in the Custom LLM URL field")
        for warning in self.security_warnings():
            log.warning(warning["message"])
        

    
    def shutdown(self, context: MessageGatewayContext):
        log.debug("Shutting down VAPI connector")
        
        
