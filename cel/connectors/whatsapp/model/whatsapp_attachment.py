from aiogram import Bot
from loguru import logger as log
from cel.connectors.whatsapp.model.media_utils import query_media_url
from cel.connectors.whatsapp.errors import WhatsAppMediaError
from cel.gateway.model.attachment import FileAttachment, \
                                        LocationAttachment, \
                                        MessageAttachmentType, \
                                        ContactAttachment
from typing import Optional
import aiohttp


sample_data = {
  "object": "whatsapp_business_account",
  "entry": [
    {
      "id": "11232312744885411",
      "changes": [
        {
          "value": {
            "messaging_product": "whatsapp",
            "metadata": {
              "display_phone_number": "15553453411",
              "phone_number_id": "16563546234234211"
            },
            "contacts": [
              {
                "profile": { "name": "Ruben Sarasa" },
                "wa_id": "52161231257911"
              }
            ],
            "messages": [
              {
                "from": "52161231257911",
                "id": "wamid.SDFAASDASDSADS==",
                "timestamp": "1746830741",
                "type": "contacts",
                "contacts": [
                  {
                    "name": {
                      "first_name": "Jonathan",
                      "last_name": "Doe",
                      "formatted_name": "Jonathan Doe"
                    },
                    "phones": [
                      {
                        "phone": "+1 123 205 1111",
                        "wa_id": "5216621111",
                        "type": "CELL"
                      }
                    ]
                  }
                ]
              }
            ]
          },
          "field": "messages"
        }
      ]
    }
  ]
}


class WhatsappAttachment(FileAttachment):

    def __init__(self,
                 type: MessageAttachmentType = None,
                 title: str = None,
                 description: str = None,
                 mimeType: str = None,
                 metadata: any = None,
                 fileSize: int = None,
                 width: int = None,
                 height: int = None,
                 file_url: str = None,
                 caption: str = None):

        super().__init__(title, description, mimeType=mimeType, metadata=metadata, type=type)
        self.fileSize: int = fileSize
        self.width: int = width
        self.height: int = height
        if file_url is not None and not isinstance(file_url, str):
            raise TypeError(f"file_url must be a string or None, got {type(file_url).__name__}")
        self.file_url = file_url
        self.caption: str = caption

    def to_dict(self):
        data = super().to_dict()
        data['fileSize'] = self.fileSize
        data['width'] = self.width
        data['height'] = self.height
        data['file_url'] = self.file_url
        return data

    @classmethod
    def from_dict(cls, attachment_dict):
        return WhatsappAttachment(
            title=attachment_dict.get("title"),
            description=attachment_dict.get("description"),
            content=attachment_dict.get("content"),
            mimeType=attachment_dict.get("mimeType"),
            metadata=attachment_dict.get("metadata"),
            fileSize=attachment_dict.get("fileSize"),
            width=attachment_dict.get("width"),
            height=attachment_dict.get("height"),
            file_url=attachment_dict.get("file_url")
        )

    def __str__(self):
        return f"WhatsappAttachment: {self.title}"

    def __repr__(self):
        return f"WhatsappAttachment: {self.title}"


    @classmethod
    async def load_from_message(cls, data: dict, token: str, phone_number_id: str,
                                base_url: str | None = None,
                                session: Optional[aiohttp.ClientSession] = None,
                                timeout: Optional[aiohttp.ClientTimeout] = None):
        """Load an attachment from a WhatsApp webhook payload.

        Args:
            data: The webhook payload dict.
            token: The Meta Access Token.
            phone_number_id: The Meta Phone Number Id.
            base_url: Graph API base URL, defaults to Meta's.
            session: Optional aiohttp session for connection pooling.
            timeout: Optional timeout for media lookups.

        Returns:
            A WhatsappAttachment, LocationAttachment, ContactAttachment, or None
            if the message type is not supported or media lookup fails.

        Note:
            Media lookup failures are logged but do not raise exceptions.
            The caller receives None and should handle accordingly.
        """
        if not isinstance(data, dict):
            raise TypeError("data must be a dictionary")
        msg = data.get("entry")[0].get("changes")[0].get("value").get("messages")[0]

        if 'image' in msg:
            log.info("Loading image from message")
            return await cls.load_image_from_message(
                data, token, phone_number_id,
                base_url=base_url, session=session, timeout=timeout
            )
        if 'contacts' in msg:
            log.info("Loading contact from message")
            return await cls.load_contact_from_message(data)

        if 'location' in msg:
            log.info("Loading location from message")
            return cls.load_location_from_message(data)

        return None

    @classmethod
    async def load_image_from_message(cls, data: dict, token: str, phone_number_id: str,
                                      base_url: str | None = None,
                                      session: Optional[aiohttp.ClientSession] = None,
                                      timeout: Optional[aiohttp.ClientTimeout] = None):
        """Load an image attachment from a WhatsApp webhook payload.

        Args:
            data: The webhook payload dict.
            token: The Meta Access Token.
            phone_number_id: The Meta Phone Number Id.
            base_url: Graph API base URL, defaults to Meta's.
            session: Optional aiohttp session for connection pooling.
            timeout: Optional timeout for media lookups.

        Returns:
            A WhatsappAttachment with image data, or None if the media lookup fails.
        """
        msg = data.get("entry")[0].get("changes")[0].get("value").get("messages")[0]
        image = msg.get('image')

        caption = image.get('caption', '')
        mime_type = image.get('mime_type', 'image/jpeg')
        file_id = image.get('id')
        sha256 = image.get('sha256')
        wamid = msg.get('id')

        file_url = None
        try:
            file_url = await query_media_url(
                file_id, token,
                base_url=base_url, session=session, timeout=timeout
            )
        except WhatsAppMediaError as e:
            log.error(
                f"Media lookup failed for image: wamid={wamid}, media_id={file_id}, "
                f"status={e.status_code}, reason={e.reason}"
            )
            return None

        metadata = {
            'sha256': sha256,
            'file_id': file_id,
            'caption': caption,
            'phone_number_id': phone_number_id,
            'token': token
        }

        return WhatsappAttachment(
            type=MessageAttachmentType.IMAGE,
            title=caption,
            description="photo",
            file_url=file_url,
            mimeType=mime_type,
            metadata=metadata,
            fileSize=None,
            width=None,
            height=None
        )


    @classmethod
    def load_location_from_message(cls, data: dict):
        msg = data.get("entry")[0].get("changes")[0].get("value").get("messages")[0]
        location = msg.get('location') or {}
        description = ", ".join(
            str(part) for part in (location.get('name'), location.get('address')) if part
        ) or None
        return LocationAttachment(
            latitude=location.get('latitude'),
            longitude=location.get('longitude'),
            description=description,
            metadata=location
        )

    @classmethod
    async def load_contact_from_message(cls, data: dict):
        msg = data.get("entry")[0].get("changes")[0].get("value").get("messages")[0]
        contact = msg.get('contacts')[0]
        name = contact.get('name', {}).get('formatted_name', '')
        metadata = contact

        return ContactAttachment(
            name=name,
            metadata=metadata
        )
