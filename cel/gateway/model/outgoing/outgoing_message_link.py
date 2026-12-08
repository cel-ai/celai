from cel.gateway.model.attachment import FileAttachment
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage, OutgoingMessageType


class OutgoingLinkMessage(OutgoingMessage):
    """This class represents a specific outgoing message object with a link"""
    
    def __init__(self, 
                 lead: ConversationLead, 
                 content: str = None,
                 links: list = None,
                 header: str = None,
                 header_image_url: str = None,
                 footer: str = None,
                 **kwargs
                ):
        super().__init__(OutgoingMessageType.LINK, 
                         lead, **kwargs)
        
        self.content = content
        self.links = links
        self.header = header
        self.header_image_url = header_image_url
        self.footer = footer

        assert isinstance(self.content, str), "body must be a string"
        assert isinstance(self.links, list), "link must be a list"
        assert header is None or isinstance(header, str), "header must be a string"
        assert header_image_url is None or isinstance(header_image_url, str),\
            "header_image_url must be a string"
        assert footer is None or isinstance(footer, str), "footer must be a string"

    def __str__(self):
        """Returns the content of the message plus the links"""
        return f"{self.content}\n\n" + "\n".join([f"{link['text']}: {link['url']}" for link in self.links])


    @staticmethod
    def from_dict(data: dict) -> 'OutgoingLinkMessage':
        """Creates an OutgoingLinkMessage instance from a dictionary"""
        assert isinstance(data, dict),\
            "data must be a dictionary"
        assert "content" in data,\
            "data must have a 'content' key"
        assert "links" in data,\
            "data must have a 'links' key"
        assert "lead" in data,\
            "data must have a 'lead' key"
        assert isinstance(data["lead"], ConversationLead),\
            "lead must be an instance of ConversationLead"
            
        for link in data["links"]:
            # link mus have a text and a url
            assert "text" in link, f"link: {link} must have a 'text' key"
            assert "url" in link, f"link: {link} must have a 'url' key"
        
        return OutgoingLinkMessage(
            content=data["content"],
            links=data["links"],
            header=data.get("header"),
            header_image_url=data.get("header_image_url"),
            footer=data.get("footer"),
            lead=data["lead"],
            metadata=data.get("metadata"),
            attachments=[FileAttachment.from_dict(attachment) for attachment in data.get("attachments", [])],
            is_partial=data.get("is_partial", True),
            reply_to=data.get("reply_to")
        )
        
    @staticmethod
    def description() -> str:
        return """If the contains a link, you will generate a message of type link with the information from the text.    
{
    "type": "link",
    "content": "A boody text",
    "links": [
        {"text": "link text", "url": "https://link.url"}
    ]
}"""