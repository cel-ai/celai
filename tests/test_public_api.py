"""Public import surface: lazy facades, ``__all__``, ``py.typed`` and the deep
import paths that existing code, ``mock.patch`` targets and serialized leads rely on."""
import importlib
import json
import pkgutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import cel
from cel.gateway.model.conversation_lead import _BUILTIN_LEAD_MODULES, ConversationLead

CEL_DIR = Path(cel.__file__).parent
REPO_ROOT = CEL_DIR.parent

FACADES = [
    "cel",
    "cel.assistants.router",
    "cel.connectors",
    "cel.connectors.telegram",
    "cel.connectors.whatsapp",
    "cel.gateway",
    "cel.gateway.model.outgoing",
    "cel.message_enhancers",
    "cel.middlewares",
    "cel.rag",
    "cel.stores",
    "cel.voice",
]

EXPORTS = [
    (facade, name)
    for facade in FACADES
    for name in importlib.import_module(facade).__all__
]

HEAVY_DEPENDENCIES = {
    "aiogram",
    "aiohttp",
    "chromadb",
    "deepgram",
    "elevenlabs",
    "fastapi",
    "geopy",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langsmith",
    "livekit",
    "openai",
    "pymongo",
    "pywa",
    "redis",
}

# Import paths used by 0.8.x / 0.9.x code, mapped to the public facade that now
# exposes the same object.
LEGACY_IMPORTS = [
    ("cel.gateway.message_gateway", "MessageGateway", "cel"),
    ("cel.gateway.message_gateway", "StreamMode", "cel"),
    ("cel.gateway.model.message_gateway_context", "MessageGatewayContext", "cel"),
    ("cel.gateway.model.message", "ConversationLead", "cel"),
    ("cel.gateway.model.message", "Message", "cel"),
    ("cel.gateway.model.conversation_lead", "register_lead_class", "cel"),
    ("cel.gateway.model.base_connector", "BaseConnector", "cel"),
    ("cel.gateway.model.middleware", "BaseMiddleware", "cel"),
    ("cel.gateway.model.outgoing", "OutgoingTextMessage", "cel"),
    ("cel.gateway.model.outgoing", "outgoing_message_from_dict", "cel"),
    ("cel.gateway.model.outgoing.outgoing_message_buttons", "OutgoingButtonsMessage", "cel"),
    ("cel.assistants.base_assistant", "BaseAssistant", "cel"),
    ("cel.assistants.macaw.macaw_assistant", "MacawAssistant", "cel"),
    ("cel.assistants.macaw.macaw_settings", "MacawSettings", "cel"),
    ("cel.assistants.router.logic_router", "LogicRouter", "cel"),
    ("cel.assistants.router.agentic_router", "AgenticRouter", "cel"),
    ("cel.assistants.router.logic_router", "LogicRouter", "cel.assistants.router"),
    ("cel.assistants.router.agentic_router", "AgenticRouter", "cel.assistants.router"),
    ("cel.assistants.request_context", "RequestContext", "cel"),
    ("cel.assistants.function_context", "FunctionContext", "cel"),
    ("cel.assistants.function_response", "FunctionResponse", "cel"),
    ("cel.prompt.prompt_template", "PromptTemplate", "cel"),
    ("cel.connectors.whatsapp", "WhatsappConnector", "cel.connectors"),
    ("cel.connectors.whatsapp", "WhatsappLead", "cel.connectors"),
    ("cel.connectors.whatsapp", "WhatsappMessage", "cel.connectors"),
    ("cel.connectors.whatsapp.whatsapp_connector", "WhatsappConnector", "cel.connectors"),
    ("cel.connectors.whatsapp.whatsapp_connector", "hash_token", "cel.connectors"),
    ("cel.connectors.whatsapp.model.whatsapp_lead", "WhatsappLead", "cel.connectors"),
    ("cel.connectors.telegram", "TelegramConnector", "cel.connectors"),
    ("cel.connectors.telegram", "TelegramLead", "cel.connectors"),
    ("cel.connectors.telegram.telegram_connector", "hash_token", "cel.connectors"),
    ("cel.connectors.telegram.model.telegram_lead", "TelegramLead", "cel.connectors"),
    ("cel.connectors.cli.cli_connector", "CliConnector", "cel.connectors"),
    ("cel.gateway.session_lock", "RedisSessionLockProvider", "cel.gateway"),
    ("cel.stores.state.state_redis_provider", "RedisChatStateProvider", "cel.stores"),
    ("cel.stores.state.state_inmemory_provider", "InMemoryStateProvider", "cel.stores"),
    ("cel.stores.history.history_redis_provider_async", "RedisHistoryProviderAsync", "cel.stores"),
    ("cel.stores.history.history_inmemory_provider", "InMemoryHistoryProvider", "cel.stores"),
    ("cel.middlewares.deepgram_stt", "DeepgramSTTMiddleware", "cel.middlewares"),
    ("cel.middlewares.session_middleware", "SessionMiddleware", "cel.middlewares"),
    ("cel.middlewares.chatwoot.middleware", "ChatwootMiddleware", "cel.middlewares"),
    ("cel.rag.providers.markdown_rag", "MarkdownRAG", "cel.rag"),
    ("cel.rag.providers.markdown_rag", "CachedOpenAIEmbedding", "cel.rag"),
    ("cel.rag.slicers.markdown", "MarkdownSlicer", "cel.rag"),
]

MODULES_NOT_IMPORTABLE_IN_TESTS = {
    # Instantiates ChatOpenAI at import time, which needs OPENAI_API_KEY.
    "cel.assistants.macaw.macaw_test_chat_model",
    # Needs the optional livekit-agents package, which is not a celai dependency.
    "cel.connectors.livekit.livekit_adapter",
}


def _run_fresh(code: str):
    """Run ``code`` in a fresh interpreter; it must print one JSON value on its last line."""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def _modules_loaded_by(code: str) -> set:
    """Full names of the modules in ``sys.modules`` after running ``code`` in a fresh interpreter."""
    return set(_run_fresh(f"{code}\nimport json, sys\nprint(json.dumps(sorted(sys.modules)))"))


def _top_level(modules: set) -> set:
    return {name.split(".")[0] for name in modules}


# --- facades ------------------------------------------------------------------

@pytest.mark.parametrize("facade", FACADES)
def test_all_is_a_sorted_list_of_unique_names(facade):
    exported = importlib.import_module(facade).__all__
    assert isinstance(exported, list)
    assert all(isinstance(name, str) for name in exported)
    assert len(exported) == len(set(exported))
    assert exported == sorted(exported)


@pytest.mark.parametrize("facade, name", EXPORTS)
def test_export_comes_from_a_cel_module(facade, name):
    module = importlib.import_module(facade)
    obj = getattr(module, name)

    assert obj.__module__.startswith("cel.")
    assert obj.__name__ == name
    assert hasattr(importlib.import_module(obj.__module__), name)
    assert name in dir(module)


def test_every_export_is_the_object_from_its_defining_module():
    # Fresh interpreter: other tests reload modules, which would leave stale objects behind.
    failures = _run_fresh(
        "import importlib, json\n"
        "failures = []\n"
        f"for facade in {FACADES!r}:\n"
        "    module = importlib.import_module(facade)\n"
        "    for name in module.__all__:\n"
        "        obj = getattr(module, name)\n"
        "        if getattr(importlib.import_module(obj.__module__), name) is not obj:\n"
        "            failures.append(f'{facade}.{name}')\n"
        "print(json.dumps(failures))\n"
    )
    assert failures == []


@pytest.mark.parametrize("facade, name", EXPORTS)
def test_from_import_works(facade, name):
    namespace = {}
    exec(f"from {facade} import {name}", namespace)
    assert namespace[name] is getattr(importlib.import_module(facade), name)


@pytest.mark.parametrize("facade", FACADES)
def test_unknown_attribute_raises(facade):
    module = importlib.import_module(facade)
    with pytest.raises(AttributeError):
        getattr(module, "does_not_exist")
    with pytest.raises(ImportError):
        exec(f"from {facade} import does_not_exist", {})


def test_same_object_through_every_public_path():
    import cel.connectors
    import cel.connectors.telegram
    import cel.connectors.whatsapp
    import cel.gateway.model.outgoing

    assert cel.connectors.WhatsappConnector is cel.connectors.whatsapp.WhatsappConnector
    assert cel.connectors.WhatsappLead is cel.connectors.whatsapp.WhatsappLead
    assert cel.connectors.TelegramConnector is cel.connectors.telegram.TelegramConnector
    assert cel.OutgoingTextMessage is cel.gateway.model.outgoing.OutgoingTextMessage
    assert cel.outgoing_message_from_dict is cel.gateway.model.outgoing.outgoing_message_from_dict


def test_routing_names_are_the_same_object_in_cel_and_the_router_facade():
    import cel.assistants.router as router

    for name in set(cel.__all__) & set(router.__all__):
        assert getattr(cel, name) is getattr(router, name)
    assert {"RouterAssistant", "RouteDecision", "RoutingContext", "RoutingStrategy"} <= set(cel.__all__)


def test_router_submodules_stay_importable_by_path():
    import cel.assistants.router as router

    assert router.logic_router is sys.modules["cel.assistants.router.logic_router"]
    assert router.agentic_router.AgenticRouter is router.AgenticRouter


def test_submodules_are_reachable_as_package_attributes():
    import cel.connectors.whatsapp
    import cel.middlewares

    assert cel.connectors.whatsapp.whatsapp_connector is sys.modules["cel.connectors.whatsapp.whatsapp_connector"]
    assert cel.middlewares.deepgram_stt is sys.modules["cel.middlewares.deepgram_stt"]


# --- backward compatibility ---------------------------------------------------

@pytest.mark.parametrize("module_path, name, facade", LEGACY_IMPORTS)
def test_legacy_import_path_still_works(module_path, name, facade):
    legacy = getattr(importlib.import_module(module_path), name)
    assert legacy is getattr(importlib.import_module(facade), name)


def test_hash_token_is_shared_and_unchanged():
    from cel.connectors import hash_token
    from cel.connectors.telegram.telegram_connector import hash_token as telegram_hash_token

    assert hash_token is telegram_hash_token
    assert hash_token("123456:ABC") == "b2bf6b31"


def test_every_cel_module_imports():
    failures = {}
    for module in pkgutil.walk_packages(cel.__path__, prefix="cel."):
        if module.name in MODULES_NOT_IMPORTABLE_IN_TESTS:
            continue
        try:
            importlib.import_module(module.name)
        except Exception as exc:  # pragma: no cover - reported below
            failures[module.name] = repr(exc)
    assert failures == {}


def test_deep_mock_patch_targets_still_resolve():
    from cel.connectors.whatsapp import whatsapp_connector
    from cel.rag.providers import markdown_rag

    with mock.patch("cel.connectors.whatsapp.whatsapp_connector.aiohttp.ClientSession") as session:
        assert whatsapp_connector.aiohttp.ClientSession is session
    with mock.patch("cel.rag.providers.markdown_rag.CachedOpenAIEmbedding") as embedding:
        assert markdown_rag.CachedOpenAIEmbedding is embedding
    assert markdown_rag.CachedOpenAIEmbedding is cel.rag.CachedOpenAIEmbedding


def test_patching_a_facade_attribute_restores_it():
    import cel.connectors
    from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector

    with mock.patch("cel.connectors.WhatsappConnector") as patched:
        assert cel.connectors.WhatsappConnector is patched
    assert cel.connectors.WhatsappConnector is WhatsappConnector


# --- serialized leads ---------------------------------------------------------

@pytest.mark.parametrize("name", ["CliLead", "LiveKitLead", "TelegramLead", "VAPILead", "WhatsappLead"])
def test_public_lead_classes_keep_their_serialized_class_path(name):
    import cel.connectors

    cls = getattr(cel.connectors, name)
    assert f"{cls.__module__}.{cls.__name__}" in _BUILTIN_LEAD_MODULES


def test_lead_from_facade_serializes_with_deep_class_path():
    from cel.connectors import TelegramLead

    payload = json.loads(ConversationLead.serialize(TelegramLead(chat_id="1320141991", connector_name="telegram")))
    assert payload["class_name"] == "cel.connectors.telegram.model.telegram_lead.TelegramLead"

    restored = ConversationLead.deserialize(json.dumps(payload))
    assert type(restored) is TelegramLead
    assert restored.chat_id == "1320141991"


def test_stored_whatsapp_lead_deserializes_to_public_class():
    from cel.connectors import WhatsappLead

    stored = json.dumps({
        "class_name": "cel.connectors.whatsapp.model.whatsapp_lead.WhatsappLead",
        "attributes": {
            "conversation_from": {"name": "John Doe", "id": "5491155550000", "phone": "5491155550000",
                                  "metadata": None, "avatarUrl": None, "email": None},
            "tmp_id": "TMPID",
            "connector_name": "whatsapp",
            "phone": "541155550000",
            "user_id": None,
        },
    })
    restored = ConversationLead.deserialize(stored)
    assert type(restored) is WhatsappLead
    assert restored.phone == "541155550000"


# --- packaging and import cost ------------------------------------------------

def test_py_typed_marker_exists():
    assert (CEL_DIR / "py.typed").is_file()


def test_every_package_directory_has_an_init():
    missing = [
        str(directory.relative_to(REPO_ROOT))
        for directory in [CEL_DIR, *CEL_DIR.rglob("*")]
        if directory.is_dir()
        and directory.name != "__pycache__"
        and any(directory.glob("*.py"))
        and not (directory / "__init__.py").is_file()
    ]
    assert missing == []


def test_importing_facades_loads_no_heavy_dependency():
    loaded = _modules_loaded_by("\n".join(f"import {facade}" for facade in FACADES))
    assert _top_level(loaded) & HEAVY_DEPENDENCIES == set()


def test_whatsapp_connector_does_not_load_telegram():
    loaded = _modules_loaded_by("from cel.connectors import WhatsappConnector")
    assert "aiogram" not in _top_level(loaded)
    assert "cel.connectors.telegram.telegram_connector" not in loaded


def test_core_imports_do_not_load_optional_sdks():
    loaded = _modules_loaded_by("from cel import MessageGateway, ConversationLead, Message, StreamMode")
    optional_sdks = {"aiogram", "chromadb", "deepgram", "elevenlabs", "geopy", "livekit", "pymongo", "pywa"}
    assert _top_level(loaded) & optional_sdks == set()


def test_routing_core_does_not_load_llm_sdks():
    loaded = _modules_loaded_by(
        "from cel.assistants.router import RouterAssistant, CascadeRoutingStrategy, LogicRoutingStrategy, "
        "DecisionModelRoutingStrategy, StickyAgentStrategy, LLMIntentRoutingStrategy, SystemOneDecisionAdapter"
    )
    assert _top_level(loaded) & {"langchain_openai", "openai", "httpx"} == set()


def test_middlewares_load_only_what_is_used():
    loaded = _modules_loaded_by("from cel.middlewares import InMemBlackListMiddleware")
    assert _top_level(loaded) & {"deepgram", "geopy", "redis"} == set()
