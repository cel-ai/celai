"""
Level 5 · Voice notes in and out
================================

Users send voice notes; the assistant transcribes them, answers, and replies
with a voice note too.

What you learn:
- DeepgramSTTMiddleware: transcribes voice notes into message.text, so the
  assistant handles them like text. If transcription fails the message still
  goes through, with an explanation the LLM can relay.
- ElevenLabsAdapter as the connector's voice_provider (text to speech).
- auto_voice_response: answer voice with voice. Text messages still get text.

Requires:
- OPENAI_API_KEY
- DEEPGRAM_API_KEY
- ELEVENLABS_API_KEY
- TELEGRAM_TOKEN
- WEBHOOK_URL, or NGROK_AUTHTOKEN plus `pip install ngrok`.

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/04_voice_stt_tts.py

Send a voice note to your bot.
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.middlewares.deepgram_stt import DeepgramSTTMiddleware
from cel.prompt.prompt_template import PromptTemplate
from cel.voice.elevenlabs_adapter import ElevenLabsAdapter

load_dotenv()

prompt = PromptTemplate(
    "You are Celia, a voice assistant. Your answers are read aloud: use short "
    "spoken sentences, without lists, links or formatting."
)
assistant = MacawAssistant(prompt=prompt)

webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # Voice replies are generated from complete replies only, so pair this with
    # StreamMode.FULL to get one voice note per answer.
    auto_voice_response=True,
)

# Reads DEEPGRAM_API_KEY. detect_language lets users speak any language.
gateway.register_middleware(DeepgramSTTMiddleware(detect_language=True))

telegram = TelegramConnector(
    token=os.environ["TELEGRAM_TOKEN"],
    stream_mode=StreamMode.FULL,
    voice_provider=ElevenLabsAdapter(api_key=os.environ["ELEVENLABS_API_KEY"]),
)
gateway.register_connector(telegram)

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
