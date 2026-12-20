from fastapi import APIRouter
from typing import Any, BinaryIO
from .message_gateway_context import MessageGatewayContext


class ConnectorsRegistry(type):
    def __init__(cls, name, bases, namespace):
        super().__init__(name, bases, namespace)
        if not hasattr(cls, '_instances'):
            cls._instances = []  # Crear solo en BaseLead

    def __call__(cls, *args, **kwargs):
        instance = super().__call__(*args, **kwargs)
        # Añadir instancia a BaseLead._instances
        BaseConnector._instances.append(instance)
        return instance
    
    def get_connector_by_name(cls, name):
        for instance in cls._instances:
            if instance.name() == name:
                return instance
        return None
    
    def get_all_connectors(cls):
        return cls._instances or []
    

class BaseConnector(metaclass=ConnectorsRegistry):

    def name(self) -> str:
        raise NotImplementedError

    def get_router(self) -> APIRouter:
        raise NotImplementedError

    def startup(self, context: MessageGatewayContext):
        raise NotImplementedError

    def shutdown(self, context: MessageGatewayContext):
        raise NotImplementedError

    def pause(self):
        """Hook called when the MessageGateway is paused. No-op by default.

        Pause is centralized in MessageGateway: it drops incoming messages in
        process_message(), so connectors must not filter messages themselves.
        Override only to react to the pause (e.g. to release resources).
        """
        return None

    def resume(self):
        """Hook called when the MessageGateway is resumed. No-op by default.

        Pause is centralized in MessageGateway; see pause().
        """
        return None

    def set_gateway(self, gateway):
        raise NotImplementedError

    def security_warnings(self) -> list[dict]:
        """Insecure settings the connector runs with, each as {"code", "message"}.
        Reported by the gateway health check."""
        return []

    async def send_text_message(self, lead, text: str, metadata: dict = {}, is_partial: bool = True):
        raise NotImplementedError
    
    async def send_voice_message(self, lead, text: str, options: dict = {}, is_partial: bool = False):
        raise NotImplementedError
    
    # Send an image message from memory
    async def send_image_message(self, lead, image: Any, filename:str, caption:str = None, metadata: dict = {}, is_partial: bool = True):
        raise NotImplementedError

    async def send_document_message(self, lead, content: str | bytes | BinaryIO, filename:str, caption:str = None, metadata: dict = {}):
        raise NotImplementedError
    
    async def send_image_url_message(self, lead, image_url: str, caption:str = None, metadata: dict = {}, is_partial: bool = True):
        raise NotImplementedError
    
    async def send_typing_action(self, lead):
        raise NotImplementedError
    
    async def send_message(self, message):
        raise NotImplementedError
    
    async def send_link_message(self, 
                            lead, 
                            text: str, 
                            links: list, 
                            metadata: dict = {}, 
                            is_partial: bool = True):
        raise NotImplementedError

    async def send_reaction(self, lead, message_id: str, emoji: str):
        """Reacts with an emoji to a received message. No-op where the platform has no reactions."""
        return None