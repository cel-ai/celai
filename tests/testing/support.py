"""Shared helpers for the cel.testing test suite."""
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.connectors.whatsapp import WhatsappConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.testing import DEFAULT_PHONE_NUMBER_ID, FakeGraphAPI

# Test-only values, not real credentials.
APP_SECRET = "test-app-secret-for-cel-testing"
VERIFY_TOKEN = "test-verify-token"
ACCESS_TOKEN = "test-access-token"


class EchoAssistant:
    """Replies 'Echo: <text>' and records every message it receives."""

    def __init__(self, name: str = "echo"):
        self.name = name
        self.messages = []

    async def eval_client_command(self, command, args, message):
        return True

    async def process_client_command(self, lead, command, args):
        yield f"command {command}"

    async def call_event(self, event_name, lead, message=None, connector=None, data=None):
        return None

    async def new_message(self, message, local_state=None):
        self.messages.append(message)
        yield StreamContentChunk(content=f"Echo: {message.text}", is_partial=False)


class Replica:
    """One app instance: gateway + WhatsappConnector wired to the fake Graph API."""

    def __init__(self, graph: FakeGraphAPI, name: str = "replica"):
        self.assistant = EchoAssistant(name)
        self.connector = WhatsappConnector(token=ACCESS_TOKEN,
                                           phone_number_id=DEFAULT_PHONE_NUMBER_ID,
                                           verify_token=VERIFY_TOKEN,
                                           app_secret=APP_SECRET,
                                           stream_mode=StreamMode.FULL,
                                           base_url=graph.base_url)
        self.gateway = MessageGateway(assistant=self.assistant)
        self.gateway.register_connector(self.connector)

    @property
    def app(self):
        return self.gateway.app
