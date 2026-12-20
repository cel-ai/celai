from cel.gateway.model.base_connector import BaseConnector
from cel.connectors.whatsapp.model.whatsapp_attachment import WhatsappAttachment
from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message


def location_text(location: dict) -> str:
    """Readable text for a shared location. name and address only come when the user picked a place."""
    text = f"Location: {location.get('latitude')}, {location.get('longitude')}"
    place = ", ".join(str(part) for part in (location.get("name"), location.get("address")) if part)
    return f"{text} ({place})" if place else text


class WhatsappMessage(Message):
    
    def __init__(self, 
                 lead: ConversationLead, 
                 text: str = None, 
                 metadata: dict = None, 
                 date: int = None,
                 attachments: list[WhatsappAttachment] = None,
                 id: str = None
                ):
        super().__init__(lead, 
                         text=text, 
                         date=date, 
                         metadata=metadata, 
                         attachments=attachments, 
                         id=id)
    
    
    def is_voice_message(self):
        # TODO: Implement voice message check
        return False
  
    
    
    @classmethod
    async def load_from_message(cls, 
                                data: dict, 
                                connector: BaseConnector, 
                                token: str,
                                phone_number_id: str = None,
                                session=None,
                                timeout=None):
        
        if token is None:
            raise ValueError("token must be provided for attachment download")
        
        if not isinstance(data, dict):
            raise TypeError("data must be a dictionary")
        if not isinstance(connector, BaseConnector):
            raise TypeError("connector must be an instance of BaseConnector")
        if "entry" not in data:
            raise ValueError("data must have an entry key")
        
        entry = data.get("entry")
        if not isinstance(entry, list):
            raise TypeError("entry must be a list")
        if len(entry) == 0:
            raise ValueError("entry must have at least one element")
        
        entry0 = entry[0]
        if not isinstance(entry0, dict):
            raise TypeError("first entry must be a dictionary")
        if "changes" not in entry0:
            raise ValueError("first entry must have a changes key")
        
        changes = entry0.get("changes")
        if not isinstance(changes, list):
            raise TypeError("changes must be a list")
        if len(changes) == 0:
            raise ValueError("changes must have at least one element")
        
        change0 = changes[0]
        if not isinstance(change0, dict):
            raise TypeError("first change must be a dictionary")
        
        change0 = change0.get("value")
        msg0 = change0.get("messages")[0]

        # get text from message or caption if it is a media message
        text = msg0.get("text", {}).get("body") 
        
        type = msg0.get("type")
        if type == 'interactive':
            interactive = msg0.get("interactive", {})
            if interactive.get("type") == 'button_reply':
                text = interactive.get("button_reply", {}).get("title")
            # {'type': 'list_reply', 'list_reply': {'id': '2', 'title': '...', 'description': '...'}}
            if interactive.get("type") == 'list_reply':
                list_reply = interactive.get("list_reply", {})
                text = list_reply.get("title")
                # row ids are positions, so the description is what tells
                # apart two rows whose titles were shortened
                if text and list_reply.get("description"):
                    text = f"{text} — {list_reply['description']}"
        if type == 'location':
            text = location_text(msg0.get("location") or {})
        
        date = int(msg0.get("timestamp"))
        id = msg0.get("id")
        metadata = {}
        lead = WhatsappLead.from_whatsapp_message(data, connector=connector)
        attach = await WhatsappAttachment.load_from_message(
            data, token, phone_number_id,
            base_url=getattr(connector, "base_url", None),
            session=session,
            timeout=timeout
        )
        return WhatsappMessage(lead=lead,
                               id=id,
                               text=text,
                               date=date,
                               metadata=metadata,
                               attachments=[attach] if attach else None
                            )
        

    def __str__(self):
        return f"TelegramMessage: {self.text}"
        
    def __repr__(self):
        return f"TelegramMessage: {self.text}"
    
    