import importlib
import json
import subprocess
import sys

import pytest

from cel.connectors.cli.model.cli_lead import CliLead
from cel.connectors.livekit.model.livekit_lead import LiveKitLead
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.connectors.vapi.model.vapi_lead import VAPILead
from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.gateway.model import conversation_lead as conversation_lead_module
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import (
    ConversationLead,
    get_registered_lead_class,
    register_lead_class,
)
from cel.gateway.model.conversation_peer import ConversationPeer


PEER_JSON = (
    '{"name": "John Doe", "metadata": {"user_id": "AR.123"}, "id": "5491155550000", '
    '"phone": "5491155550000", "avatarUrl": null, "email": null}'
)

# Payloads exactly as written by ConversationLead.serialize() before the
# allowlist existed (e.g. leads stored in Redis with a 30-day TTL).
LEGACY_PAYLOADS = {
    WhatsappLead: (
        '{"class_name": "cel.connectors.whatsapp.model.whatsapp_lead.WhatsappLead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "whatsapp", "phone": "541155550000", "user_id": "AR.123"}}'
    ),
    TelegramLead: (
        '{"class_name": "cel.connectors.telegram.model.telegram_lead.TelegramLead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "telegram", "chat_id": "1320141991"}}'
    ),
    CliLead: (
        '{"class_name": "cel.connectors.cli.model.cli_lead.CliLead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "cli", "process_id": 4242}}'
    ),
    VAPILead: (
        '{"class_name": "cel.connectors.vapi.model.vapi_lead.VAPILead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "vapi", "call_object": {"id": "c7719e5c"}}}'
    ),
    LiveKitLead: (
        '{"class_name": "cel.connectors.livekit.model.livekit_lead.LiveKitLead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "livekit", "call_object": {"session_id": "s1"}}}'
    ),
    ConversationLead: (
        '{"class_name": "cel.gateway.model.conversation_lead.ConversationLead", '
        '"attributes": {"conversation_from": ' + PEER_JSON + ', "tmp_id": "TMPID", '
        '"connector_name": "whatsapp"}}'
    ),
}


@pytest.fixture(autouse=True)
def clean_connectors():
    BaseConnector._instances.clear()
    yield
    BaseConnector._instances.clear()


@pytest.fixture
def peer():
    return ConversationPeer(
        name="John Doe", id="5491155550000", phone="5491155550000", metadata={"user_id": "AR.123"}
    )


def _payload(class_name: str, attributes: dict = None) -> str:
    return json.dumps({"class_name": class_name, "attributes": attributes or {}})


def _assert_peer(restored_peer, expected: ConversationPeer):
    assert isinstance(restored_peer, ConversationPeer)
    assert restored_peer.to_dict() == expected.to_dict()


# --- round trips -----------------------------------------------------------

def test_roundtrip_base_lead(peer):
    lead = ConversationLead(connector_name="whatsapp", conversation_from=peer, metadata={"a": 1})
    restored = ConversationLead.deserialize(ConversationLead.serialize(lead))

    assert type(restored) is ConversationLead
    assert restored.connector_name == "whatsapp"
    assert restored.tmp_id == lead.tmp_id
    _assert_peer(restored.conversation_from, peer)


def test_roundtrip_whatsapp_lead(peer):
    lead = WhatsappLead(phone="5491155550000", user_id="AR.123", connector_name="whatsapp",
                        conversation_from=peer)
    restored = ConversationLead.deserialize(ConversationLead.serialize(lead))

    assert type(restored) is WhatsappLead
    assert restored.phone == lead.phone
    assert restored.user_id == "AR.123"
    assert restored.get_session_id() == lead.get_session_id()
    assert restored.destination_fields() == lead.destination_fields()
    _assert_peer(restored.conversation_from, peer)


@pytest.mark.parametrize("make_lead", [
    lambda p: TelegramLead(chat_id=1320141991, connector_name="telegram", conversation_from=p),
    lambda p: CliLead(connector_name="cli", conversation_from=p),
    lambda p: VAPILead(call_object={"id": "call-1"}, connector_name="vapi", conversation_from=p),
    lambda p: LiveKitLead(call_object={"session_id": "s1"}, conversation_from=p),
])
def test_roundtrip_builtin_leads(make_lead, peer):
    lead = make_lead(peer)
    restored = ConversationLead.deserialize(ConversationLead.serialize(lead))

    assert type(restored) is type(lead)
    assert restored.get_session_id() == lead.get_session_id()
    _assert_peer(restored.conversation_from, peer)


def test_roundtrip_without_peer_keeps_none():
    lead = WhatsappLead(phone="5491155550000", connector_name="whatsapp")
    restored = ConversationLead.deserialize(ConversationLead.serialize(lead))

    assert restored.conversation_from is None


def test_deserialize_reattaches_registered_connector(peer):
    class FakeConnector(BaseConnector):
        def name(self):
            return "whatsapp"

    connector = FakeConnector()
    lead = WhatsappLead(phone="5491155550000", connector=connector, conversation_from=peer)
    restored = ConversationLead.deserialize(ConversationLead.serialize(lead))

    assert restored.connector is connector


# --- payloads already stored in Redis ----------------------------------------

@pytest.mark.parametrize("cls", list(LEGACY_PAYLOADS))
def test_deserialize_legacy_payloads(cls):
    restored = ConversationLead.deserialize(LEGACY_PAYLOADS[cls])

    assert type(restored) is cls
    assert restored.tmp_id == "TMPID"
    assert isinstance(restored.conversation_from, ConversationPeer)
    assert restored.conversation_from.name == "John Doe"
    assert restored.conversation_from.metadata == {"user_id": "AR.123"}


def test_deserialize_legacy_whatsapp_payload_fields():
    restored = ConversationLead.deserialize(LEGACY_PAYLOADS[WhatsappLead])

    assert restored.connector_name == "whatsapp"
    assert restored.phone == "541155550000"
    assert restored.user_id == "AR.123"
    assert restored.get_session_id() == "whatsapp:541155550000"
    assert restored.conversation_from.phone == "5491155550000"


def test_builtin_leads_are_registered_under_their_serialized_paths():
    for cls in (ConversationLead, WhatsappLead, TelegramLead, CliLead, VAPILead, LiveKitLead):
        path = f"{cls.__module__}.{cls.__name__}"
        assert get_registered_lead_class(path) is cls
        assert path in conversation_lead_module._LEAD_REGISTRY


def test_builtin_lead_resolved_lazily_when_not_yet_registered(monkeypatch):
    path = "cel.connectors.whatsapp.model.whatsapp_lead.WhatsappLead"
    monkeypatch.delitem(conversation_lead_module._LEAD_REGISTRY, path)

    assert type(ConversationLead.deserialize(LEGACY_PAYLOADS[WhatsappLead])) is WhatsappLead


def test_legacy_whatsapp_payload_in_fresh_interpreter():
    """A process that never imported the WhatsApp connector (and so never ran
    its decorator) must still restore the lead, without circular imports."""
    code = (
        "import sys\n"
        "from cel.gateway.model.conversation_lead import ConversationLead\n"
        "from cel.gateway.model.conversation_peer import ConversationPeer\n"
        "assert 'cel.connectors.whatsapp.model.whatsapp_lead' not in sys.modules\n"
        "lead = ConversationLead.deserialize(sys.stdin.read())\n"
        "assert type(lead).__name__ == 'WhatsappLead', type(lead)\n"
        "assert isinstance(lead.conversation_from, ConversationPeer)\n"
        "print(lead.get_session_id())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], input=LEGACY_PAYLOADS[WhatsappLead],
        capture_output=True, text=True, timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "whatsapp:541155550000"


# --- conversation_from rehydration -------------------------------------------

def test_conversation_from_is_peer_not_dict(peer):
    restored = ConversationLead.deserialize(
        ConversationLead.serialize(WhatsappLead(phone="5491155550000", conversation_from=peer))
    )

    assert isinstance(restored.conversation_from, ConversationPeer)
    assert not isinstance(restored.conversation_from, dict)
    assert restored.conversation_from.phone == "5491155550000"
    assert restored.to_dict()["conversation_from"] == peer.to_dict()


def test_conversation_from_null_is_preserved():
    payload = _payload("cel.gateway.model.conversation_lead.ConversationLead",
                       {"conversation_from": None, "connector_name": "x"})

    assert ConversationLead.deserialize(payload).conversation_from is None


# --- rejection of unregistered classes ---------------------------------------

@pytest.fixture
def no_import(monkeypatch):
    calls = []

    def _fail(name, *args, **kwargs):
        calls.append(name)
        raise AssertionError(f"deserialize() tried to import {name!r}")

    monkeypatch.setattr(importlib, "import_module", _fail)
    return calls


@pytest.mark.parametrize("class_name", [
    "os.system",
    "builtins.eval",
    "builtins.exec",
    "subprocess.Popen",
    "posix.system",
    "pickle.loads",
    "cel.gateway.model.conversation_peer.ConversationPeer",
    "cel.gateway.model.base_connector.BaseConnector",
    "cel.connectors.whatsapp.model.whatsapp_lead.NotALead",
    "cel.connectors.whatsapp.WhatsappLead",
    "some_evil_module_that_does_not_exist.Payload",
    "WhatsappLead",
    "",
])
def test_rejects_unregistered_classes_without_importing(class_name, no_import):
    with pytest.raises(ValueError, match="Unknown or disallowed ConversationLead class"):
        ConversationLead.deserialize(_payload(class_name, {"command": "echo pwned"}))

    assert no_import == []


def test_rejects_arbitrary_module_without_importing_it():
    module_name = "tests_sec03_never_imported_module"
    with pytest.raises(ValueError):
        ConversationLead.deserialize(_payload(f"{module_name}.Payload"))

    assert module_name not in sys.modules


def test_subprocess_popen_payload_is_not_executed(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))

    with pytest.raises(ValueError):
        ConversationLead.deserialize(_payload("subprocess.Popen", {"args": ["echo", "pwned"]}))

    assert calls == []


def test_os_system_payload_is_not_executed(monkeypatch):
    import os
    calls = []
    monkeypatch.setattr(os, "system", lambda *a, **kw: calls.append((a, kw)))

    with pytest.raises(ValueError):
        ConversationLead.deserialize(_payload("os.system", {"command": "echo pwned"}))

    assert calls == []


@pytest.mark.parametrize("payload", [
    '{"attributes": {}}',
    '{"class_name": null, "attributes": {}}',
    '{"class_name": ["os", "system"], "attributes": {}}',
    '["cel.gateway.model.conversation_lead.ConversationLead"]',
    '{"class_name": "cel.gateway.model.conversation_lead.ConversationLead", "attributes": []}',
])
def test_rejects_malformed_payloads(payload):
    with pytest.raises(ValueError):
        ConversationLead.deserialize(payload)


def test_dunder_attributes_are_not_applied():
    payload = _payload("cel.gateway.model.conversation_lead.ConversationLead",
                       {"__class__": "os.system", "connector_name": "x"})

    assert type(ConversationLead.deserialize(payload)) is ConversationLead


# --- custom subclass registration --------------------------------------------

@pytest.fixture
def isolated_registry(monkeypatch):
    monkeypatch.setattr(conversation_lead_module, "_LEAD_REGISTRY",
                        dict(conversation_lead_module._LEAD_REGISTRY))


def test_custom_lead_requires_registration(isolated_registry, peer):
    class CustomLead(ConversationLead):
        def __init__(self, account_id: str = None, **kwargs):
            super().__init__(**kwargs)
            self.account_id = account_id

    serialized = ConversationLead.serialize(CustomLead(account_id="acc-1", conversation_from=peer))
    with pytest.raises(ValueError):
        ConversationLead.deserialize(serialized)

    register_lead_class(CustomLead)
    restored = ConversationLead.deserialize(serialized)

    assert type(restored) is CustomLead
    assert restored.account_id == "acc-1"
    _assert_peer(restored.conversation_from, peer)


def test_register_decorator_with_aliases(isolated_registry):
    @register_lead_class(aliases=["legacy.module.path.OldLead"])
    class MovedLead(ConversationLead):
        pass

    restored = ConversationLead.deserialize(_payload("legacy.module.path.OldLead", {"connector_name": "x"}))

    assert type(restored) is MovedLead
    assert get_registered_lead_class(f"{MovedLead.__module__}.MovedLead") is MovedLead


@pytest.mark.parametrize("not_a_lead", [ConversationPeer, dict, object(), "os.system"])
def test_register_rejects_non_lead_classes(isolated_registry, not_a_lead):
    with pytest.raises(TypeError):
        register_lead_class(not_a_lead)


def test_register_rejects_conflicting_path(isolated_registry):
    class SomeLead(ConversationLead):
        pass

    with pytest.raises(ValueError, match="already registered"):
        register_lead_class(SomeLead, aliases=["cel.connectors.whatsapp.model.whatsapp_lead.WhatsappLead"])
