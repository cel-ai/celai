from abc import ABC
import datetime
from cel.gateway.model.attachment import FileAttachment
from cel.gateway.model.conversation_lead import ConversationLead

class OutgoingMessageType:
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VOICE = "voice"
    VIDEO = "video"
    DOCUMENT = "document"
    LOCATION = "location"
    CONTACT = "contact"
    
    SELECT = "select"
    LINK = "link"
    BUTTONS = "buttons"


class OutgoingMessage(ABC):
    """This class represents a generic outgoing message object"""
    
    def __init__(self, 
                #  outgoing message type:
                 type: str,
                 lead: ConversationLead, 
                 metadata: dict = None, 
                 attachments: list[FileAttachment] = None,
                 is_partial: bool = True,
                 is_private: bool = False,
                 reply_to: str = None
                ):
        self.date = datetime.datetime.now().timestamp()
        self.attachments: list[FileAttachment] = attachments
        self.lead = lead
        self.metadata = metadata
        self.is_partial = is_partial
        self.is_private = is_private
        self.type = type
        # id of the message being quoted (WhatsApp: context.message_id)
        self.reply_to = reply_to
        
        assert isinstance(self.lead, ConversationLead),\
            "lead must be an instance of ConversationLead"
        assert self.metadata is None or isinstance(self.metadata, dict),\
            "metadata must be a dictionary"
        assert self.attachments is None or isinstance(self.attachments, list),\
            "attachments must be a list"
        assert self.reply_to is None or isinstance(self.reply_to, str),\
            "reply_to must be a string"
        assert self.type in [OutgoingMessageType.TEXT, 
                        OutgoingMessageType.IMAGE, 
                        OutgoingMessageType.AUDIO, 
                        OutgoingMessageType.VIDEO, 
                        OutgoingMessageType.DOCUMENT, 
                        OutgoingMessageType.LOCATION, 
                        OutgoingMessageType.CONTACT, 
                        OutgoingMessageType.SELECT, 
                        OutgoingMessageType.BUTTONS,
                        OutgoingMessageType.LINK],\
            "type must be a valid OutgoingMessageType"
        
        
        
        