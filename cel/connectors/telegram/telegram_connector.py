import os
import hmac
import json
import asyncio
import shortuuid
from loguru import logger as log
from typing import Any, Dict
from aiogram import Bot, Dispatcher
from fastapi import APIRouter, HTTPException

from aiogram.types.input_file import BufferedInputFile
from aiogram.types import Message as AiogramMessage
from cel.comms.utils import async_run
from cel.connectors.telegram.run_mode import RunMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.message_gateway import StreamMode
from cel.gateway.model.message import Message
from cel.connectors.telegram.model.telegram_message import TelegramMessage
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.gateway.session_lock import InMemorySessionLockProvider
from cel.voice.base_voice_provider import BaseVoiceProvider
from cel.gateway.model.outgoing import OutgoingMessage,\
                                            OutgoingMessageType,\
                                            OutgoingLinkMessage,\
                                            OutgoingSelectMessage,\
                                            OutgoingTextMessage


def hash_token(token: str) -> str:
    """Hash the token using SHA256. Returns last 8 characters of the hash."""
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()[-8:]
    


class TelegramConnector(BaseConnector):
    """Telegram connector (webhook or polling).

    Messages of the same chat are serialized by the MessageGateway session lock
    (``MessageGateway(session_lock=...)``); use ``RedisSessionLockProvider`` when
    running several workers or pods. If the gateway has no session lock, the
    connector serializes each chat inside this process with an
    ``InMemorySessionLockProvider``.

    Args:
        security_token: Secret in the webhook path (``/telegram/webhook/<token>``).
            Random per process by default; every pod must share the same value,
            because the last pod to start registers its own webhook URL.
    """

    def __init__(self, 
                 token: str = None, 
                 stream_mode: StreamMode = StreamMode.SENTENCE,
                 voice_provider: BaseVoiceProvider = None,
                 report_errors_to_telegram: bool = False,
                 run_mode: str = RunMode.get_default(),
                 security_token: str = None):
        
        log.debug("Creating telegram connector")
        self.token = token or os.getenv("TELEGRAM_TOKEN")     
        self.router = APIRouter(prefix="/telegram")
        self.bot = Bot(token)
        self.security_token = security_token or shortuuid.uuid()
        self.__create_routes(self.router)
        self.stream_mode = stream_mode
        self.gateway = None
        # Only used when the gateway has no session lock.
        self._fallback_session_lock = InMemorySessionLockProvider(acquire_timeout_s=None,
                                                                  key_prefix="telegram:")
        # Strong references to in-flight message tasks, so they are not garbage collected.
        self._tasks: set[asyncio.Task] = set()
        self.voice_provider = voice_provider
        self.run_mode = RunMode.get_mode(run_mode)  
        
        
        self.report_errors_to_telegram = report_errors_to_telegram or os.getenv("REPORT_ERRORS_TO_TELEGRAM", False)
        
        assert self.token, "TELEGRAM_TOKEN env var must be set"
        
        
    def __create_routes(self, router: APIRouter):        
        @router.post("/webhook/{security_token}")
        async def telegram_webhook(security_token: str, payload: Dict[Any, Any]):
            
            if not hmac.compare_digest(security_token.encode("utf-8"), self.security_token.encode("utf-8")):
                raise HTTPException(status_code=401, detail="Unauthorized")
            # process message in background in order to quickly return 200 OK to telegram 
            # long running tasks should be processed in background
            # telegram timeout policy will retry sending the message if it does 
            # not receive 200 OK in ~30 seconds
            # return anything different than 200 OK will make telegram retry 
            # sending the message up to 3 times.
            try:
                self.dispatch_update(payload)
            except Exception as e:
                log.error(f"Error processing message: {e}")
                return {"status": "error", "message": str(e)}
            return {"status": "ok"}

    def dispatch_update(self, payload: dict) -> asyncio.Task:
        """Validate a Telegram update and process it in a background task.

        Per-chat ordering is enforced by the gateway session lock (or, without
        one, by the connector's in-process fallback lock), not by a local queue.
        """
        if "edited_message" in payload:
            log.error("Edited messages are not supported")
            raise Exception("Edited messages are not supported")
        if "message" not in payload:
            raise Exception("Unsupported Telegram update: no message")

        task = asyncio.create_task(self._handle_update(payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _handle_update(self, payload: dict):
        gateway_lock = getattr(self.gateway, "session_lock", None)
        if gateway_lock is not None:
            # The gateway serializes the session, across pods with a Redis lock. Taking
            # the fallback lock as well would only serialize this process.
            await self.__process_message(payload)
            return

        chat_id = str(payload["message"]["chat"]["id"])
        async with self._fallback_session_lock.lock(chat_id):
            await self.__process_message(payload)


    async def __process_message(self, msg: dict | AiogramMessage):
        try:
            log.debug("Received Telegram webhook")
            log.debug(msg)
            msg = await TelegramMessage.load_from_message(msg, self.token, connector=self)
            
            
            if self.gateway:
                async for m in self.gateway.process_message(msg, mode=self.stream_mode):
                    pass
            else:
                log.critical("Gateway not set in Telegram Connector")
                raise Exception("Gateway not set in Telegram Connector")
                
        except Exception as e:
            # TODO: TEST!
            log.exception("Error processing message", e)
            try:
                if self.report_errors_to_telegram:
                    if isinstance(msg, dict):
                        msg =  msg.get("message")
                        lead = TelegramLead.from_telegram_message(msg, connector=self)
                        await self.send_text_message(lead, f"Error processing message: {e}")
                    else:
                        await msg.answer(f"Error processing message: {e}")
            except Exception as e:
                log.error(f"Error reporting error to telegram: {e}")
                   
    
    async def send_text_message(self, lead: TelegramLead, text: str, metadata: dict = {}, is_partial: bool = True):
        """ Send a text message to the lead. The simplest way to send a message to the lead.
        
        Args:
            - lead[TelegramLead]: The lead to send the message
            - text[str]: The text to send
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
        """        
        log.debug(f"Sending message to chat_id: {lead.chat_id}, text: {text}, is_partial: {is_partial}")
        await self.bot.send_message(chat_id=lead.chat_id, text=text)      


    async def send_image_message(self, lead: TelegramLead, image: Any, filename: str,  caption:str = None, metadata: dict = {}, is_partial: bool = True):
        """ Send an image message from memory to the lead. The image must be an image file in memory.
        The image will be sent to the lead.
        
        Args:
            - lead[TelegramLead]: The lead to send the message
            - image[Any]: The image file to send
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
        """
        log.debug(f"Sending Image Message to chat_id: {lead.chat_id}, is_partial: {is_partial}")
        photo = BufferedInputFile(image, filename=filename)
        await self.bot.send_photo(chat_id=lead.chat_id, photo=photo, caption=caption)


    async def send_select_message(self, 
                                  lead: TelegramLead, 
                                  text: str, 
                                  options: list[str], 
                                  metadata: dict = {}, 
                                  is_partial: bool = True):
        """ Send a select message to the lead. This will send a message with a list of options
        to the lead. The lead will be able to select one of the options.
        
        Args:
            - lead[TelegramLead]: The lead to send the message
            - text[str]: The text to send with the options
            - options[list[str]]: A list of options to send to the lead
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
        """
        
        from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
        log.debug(f"Sending select message to chat_id: {lead.chat_id}, text: {text}, options: {options}, is_partial: {is_partial}")
        
        # Crear el teclado con los botones
        if len(options) > 2: 
            keys = [[KeyboardButton(text=opt) for opt in options[i:i+2]] for i in range(0, len(options), 2)]
        else:
            keys = [[KeyboardButton(text=opt) for opt in options]]
        markup = ReplyKeyboardMarkup(resize_keyboard=True, 
                                     is_persistent=False,
                                     one_time_keyboard=True,
                                     keyboard=keys)

        await self.bot.send_message(chat_id=lead.chat_id, text=text, reply_markup=markup)


    async def send_link_message(self, 
                                lead: TelegramLead, 
                                text: str, 
                                links: list, 
                                metadata: dict = {}, 
                                is_partial: bool = True):
        """ Send a link message to the lead. When you need to send a link to some platforms
        like WhatsApp, the platform will automatically generate a preview of the link and embed a link
        to the text in a normal message.
        This method will help you to send a link message most effectively, hidden the preview and 
        embeding the link into a button. This will bring a better user experience.
        
        Args:
        
            - lead[TelegramLead]: The lead to send the message
            - text[str]: The text to send with the link
            - links[list]: A list of dictionaries containing the link data. 
            Each dictionary must have a `text` and `url` key.
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
            
        Example:
            
            ```python
            links = [
                {"text": "Go to Google", "url": "https://www.google.com"},
                {"text": "Go to Facebook", "url": "https://www.facebook.com"}
            ]
            await conn.send_link_message(ctx.lead, text="Please follow this link", links=links)
            ```
    
        """
        
        # from aiogram.utils.keyboard import InlineKeyboardBuilder
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
        log.debug(f"Sending Link Message to chat_id: {lead.chat_id}, text: {text}, url: {links}, is_partial: {is_partial}")
        # Crear el teclado con los botones
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=link.get("text"), url=link.get("url"))] for link in links
        ])

        await self.bot.send_message(chat_id=lead.chat_id, text=text, reply_markup=reply_markup)

    async def send_voice_message(self, lead: TelegramLead, text: str, options: dict = {}, is_partial: bool = False):
        assert isinstance(lead, TelegramLead), "lead must be an instance of TelegramLead"
        assert isinstance(text, str), "text must be a string"
        assert isinstance(self.voice_provider, BaseVoiceProvider), "voice_provider must be an instance of BaseVoiceProvider"
        
        if not self.voice_provider:
            log.critical("Error: Voice provider not set in Telegram Connector")
        # Convert text to voice
        voice = self.voice_provider.TTS(text, **options)
        data = BufferedInputFile(b"".join(voice), filename="voice.ogg")
        await self.bot.send_voice(chat_id=lead.chat_id, voice=data)
        
        
    async def send_typing_action(self, lead: TelegramLead):
        """Send typing action to the lead. This will show the typing action in the chat.
        
        Args:
            - lead[TelegramLead]: The lead to send the typing action
        """
        
        
        log.debug(f"Sending typing action to chat_id: {lead.chat_id}")
        await self.bot.send_chat_action(chat_id=lead.chat_id, action="typing")
        
        
        
    async def send_message(self, message: OutgoingMessage):
        assert isinstance(message, OutgoingMessage),\
            "message must be an instance of OutgoingMessage"
        assert isinstance(message.lead, TelegramLead),\
            "lead must be an instance of TelegramLead"
        lead = message.lead
        
        if message.type == OutgoingMessageType.TEXT:
            assert isinstance(message, OutgoingTextMessage),\
            "message must be an instance of OutgoingMessage"
            await self.send_text_message(lead, 
                                         message.content, 
                                         metadata=message.metadata, 
                                         is_partial=message.is_partial)
            
        if message.type == OutgoingMessageType.SELECT:
            assert isinstance(message, OutgoingSelectMessage),\
            "message must be an instance of OutgoingSelectMessage"
            
            await self.send_select_message(lead, 
                                           message.content, 
                                           options=message.options, 
                                           metadata=message.metadata, 
                                           is_partial=message.is_partial)
            
        if message.type == OutgoingMessageType.BUTTONS:
            assert isinstance(message, OutgoingSelectMessage),\
            "message must be an instance of OutgoingSelectMessage"
            
            await self.send_select_message(lead, 
                                           message.content, 
                                           options=message.options, 
                                           metadata=message.metadata, 
                                           is_partial=message.is_partial)
            
        if message.type == OutgoingMessageType.LINK:
            assert isinstance(message, OutgoingLinkMessage),\
            "message must be an instance of OutgoingLinkMessage"
            
            await self.send_link_message(lead, 
                                           message.content, 
                                           links=message.links, 
                                           metadata=message.metadata, 
                                           is_partial=message.is_partial)
        
        
        
    def name(self) -> str:
        """ This method returns the name of the connector. This is used to identify the connector
        In order to allow multiple connectors of the same type to be used in the same application 
        this method must return a unique name for the connector. 
        A good practice is to return the name and a hash of the token.
        """
        hashed_token = hash_token(self.token)
        return f"telegram:{hashed_token}"
        
    def get_router(self) -> APIRouter:
        return self.router
    
    def set_gateway(self, gateway):
        from cel.gateway.message_gateway import MessageGateway
        assert isinstance(gateway, MessageGateway), \
            "gateway must be an instance of MessageGateway"
        self.gateway = gateway
    
    def startup(self, context: MessageGatewayContext):
        # verify if the webhook_url is set and is HTTPS
        assert context.webhook_url, "webhook_url must be set in the context"
        assert context.webhook_url.startswith("https"),\
            f"webhook_url must be HTTPS, got: {context.webhook_url}.\
            Be sure that your url is public and has a valid SSL certificate."
        
        if getattr(self.gateway, "session_lock", None) is None:
            log.warning("Telegram connector: MessageGateway has no session_lock, messages of a chat are "
                        "serialized only inside this process. Use RedisSessionLockProvider with several "
                        "workers or pods.")

        webhook_url = f"{context.webhook_url}/telegram/webhook/{self.security_token}"
        log.debug(f"Starting telegram connector with webhook url: {webhook_url}")
        if self.run_mode == RunMode.WEBHOOK:
            log.debug("Starting telegram connector in webhook mode")
            async_run(self.bot.set_webhook(webhook_url), then=lambda r: log.debug(f'Webhook set: {r}'))
        else:
            log.debug("Starting telegram connector in polling mode")
            
            asyncio.create_task(self.bot.delete_webhook())
            dp = Dispatcher()
            
            @dp.message()
            async def message_handler(message: AiogramMessage) -> None:
                try:
                    message_dict=json.loads(message.model_dump_json(exclude_none=True, by_alias=True))
                    self.dispatch_update({"message": message_dict})
                except Exception as e:
                    log.error(f"Error processing message: {e}")
                    if self.report_errors_to_telegram:
                        await message.answer("Error processing message:" + str(e))
                    
            async def run_pulling() -> None:
                await self.bot.delete_webhook()
                # And the run events dispatching
                await dp.start_polling(self.bot)
                    
            task = asyncio.create_task(run_pulling())
            log.debug("Telegram Polling started")
                              
    
    def shutdown(self, context: MessageGatewayContext):
        log.debug("Shutting down telegram connector")
        async_run(self.bot.delete_webhook(), then=lambda r: log.debug(f'Webhook deleted: {r}'))
