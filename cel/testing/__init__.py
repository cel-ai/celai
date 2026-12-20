"""Offline test doubles for the WhatsApp (Meta Cloud API) connector.

- :class:`MetaEnvelopeBuilder` builds inbound webhook payloads.
- :class:`WebhookDriver` signs and POSTs them to one or more app replicas.
- :class:`FakeGraphAPI` stands in for ``graph.facebook.com`` on 127.0.0.1;
  pass ``base_url=fake.base_url`` to ``WhatsappConnector``.

Nothing here talks to Meta, and no real credentials are needed.
"""
from cel.testing.driver import (
    SIGNATURE_HEADER,
    SignatureMode,
    WebhookDriver,
    WebhookResult,
    WebhookTarget,
    sign_body,
)
from cel.testing.envelope import (
    DEFAULT_DISPLAY_PHONE_NUMBER,
    DEFAULT_PHONE_NUMBER_ID,
    DEFAULT_WA_ID,
    DEFAULT_WABA_ID,
    MetaEnvelopeBuilder,
    StatusType,
    dumps,
    envelope_wamid,
    new_wamid,
)
from cel.testing.fake_graph_api import (
    ANY_ROUTE,
    ROUTE_MEDIA_DELETE,
    ROUTE_MEDIA_DOWNLOAD,
    ROUTE_MEDIA_INFO,
    ROUTE_MEDIA_UPLOAD,
    ROUTE_MESSAGES,
    FakeGraphAPI,
    Fault,
    GraphCall,
    MediaFixture,
    graph_error,
)
from cel.testing.server import ThreadedASGIServer

__all__ = [
    "ANY_ROUTE",
    "DEFAULT_DISPLAY_PHONE_NUMBER",
    "DEFAULT_PHONE_NUMBER_ID",
    "DEFAULT_WABA_ID",
    "DEFAULT_WA_ID",
    "FakeGraphAPI",
    "Fault",
    "GraphCall",
    "MediaFixture",
    "MetaEnvelopeBuilder",
    "ROUTE_MEDIA_DELETE",
    "ROUTE_MEDIA_DOWNLOAD",
    "ROUTE_MEDIA_INFO",
    "ROUTE_MEDIA_UPLOAD",
    "ROUTE_MESSAGES",
    "SIGNATURE_HEADER",
    "SignatureMode",
    "StatusType",
    "ThreadedASGIServer",
    "WebhookDriver",
    "WebhookResult",
    "WebhookTarget",
    "dumps",
    "envelope_wamid",
    "graph_error",
    "new_wamid",
    "sign_body",
]
