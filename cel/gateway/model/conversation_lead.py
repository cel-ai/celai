from abc import ABC
import importlib
import inspect
import json
from typing import Dict, Iterable, Optional, Type

import shortuuid
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_peer import ConversationPeer, ConversationPeerEncoder


# Allowlist of ConversationLead subclasses that ConversationLead.deserialize()
# may instantiate, keyed by the "<module>.<ClassName>" path written by serialize().
_LEAD_REGISTRY: Dict[str, Type['ConversationLead']] = {}

# Built-in leads are imported lazily on first use: connector modules import this
# module, so importing them here would be circular. Keys are the exact class paths
# already stored by serialize() (e.g. in Redis); values are trusted constants.
_BUILTIN_LEAD_MODULES: Dict[str, str] = {
    "cel.connectors.cli.model.cli_lead.CliLead":
        "cel.connectors.cli.model.cli_lead",
    "cel.connectors.livekit.model.livekit_lead.LiveKitLead":
        "cel.connectors.livekit.model.livekit_lead",
    "cel.connectors.telegram.model.telegram_lead.TelegramLead":
        "cel.connectors.telegram.model.telegram_lead",
    "cel.connectors.vapi.model.vapi_lead.VAPILead":
        "cel.connectors.vapi.model.vapi_lead",
    "cel.connectors.whatsapp.model.whatsapp_lead.WhatsappLead":
        "cel.connectors.whatsapp.model.whatsapp_lead",
}


def _class_path(cls: type) -> str:
    return f"{cls.__module__}.{cls.__name__}"


def register_lead_class(cls: Optional[type] = None, *, aliases: Iterable[str] = ()):
    """Allow a ConversationLead subclass to be restored by ConversationLead.deserialize().

    Usable as a plain decorator (``@register_lead_class``), with arguments
    (``@register_lead_class(aliases=["old.module.MyLead"])``) or as a function
    (``register_lead_class(MyLead)``). ``aliases`` are extra class paths that
    should resolve to ``cls``, e.g. when a lead class moved to another module
    but payloads with the old path are still stored.
    """
    def _register(lead_cls: type) -> type:
        if not (isinstance(lead_cls, type) and issubclass(lead_cls, ConversationLead)):
            raise TypeError(f"{lead_cls!r} is not a subclass of ConversationLead")
        paths = (_class_path(lead_cls), *aliases)
        for path in paths:
            existing = _LEAD_REGISTRY.get(path)
            if existing is not None and existing is not lead_cls:
                raise ValueError(
                    f"Lead class path '{path}' is already registered to {_class_path(existing)}"
                )
        for path in paths:
            _LEAD_REGISTRY[path] = lead_cls
        return lead_cls

    if cls is None:
        return _register
    return _register(cls)


def get_registered_lead_class(class_path: str) -> Type['ConversationLead']:
    """Resolve a serialized class path to a registered ConversationLead subclass.

    Raises ValueError for any path that is not on the allowlist.
    """
    if not isinstance(class_path, str):
        raise ValueError(f"Invalid ConversationLead class name: {class_path!r}")

    cls = _LEAD_REGISTRY.get(class_path)
    if cls is None and class_path in _BUILTIN_LEAD_MODULES:
        module = importlib.import_module(_BUILTIN_LEAD_MODULES[class_path])
        cls = register_lead_class(getattr(module, class_path.rsplit('.', 1)[1]))

    if cls is None or not (isinstance(cls, type) and issubclass(cls, ConversationLead)):
        raise ValueError(
            f"Unknown or disallowed ConversationLead class '{class_path}'. "
            "Register custom lead classes with register_lead_class()."
        )
    return cls


class ConversationLead(ABC):

    def __init__(self,
                 metadata: dict = None,
                 connector_name: str = None,
                 conversation_from: ConversationPeer = None,
                 connector: BaseConnector = None):
        self.metadata = metadata
        self.conversation_from = conversation_from
        self.tmp_id = shortuuid.uuid()
        self.connector = connector
        self.connector_name = connector.name() if connector else connector_name or None

    def get_session_id(self):
        """ This method should be overriden in the child class """
        return self.tmp_id

    def to_dict(self):
        return {
            'connector_name': self.connector_name,
            'metadata': self.metadata,
            'conversation_from': self.conversation_from.to_dict() if self.conversation_from else None
        }

    def to_json(self):
        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, lead_dict):
        # connector_name=lead_dict.get("connector_name")
        return ConversationLead(
            metadata=lead_dict.get("metadata", {}),
            conversation_from=ConversationPeer.from_dict(lead_dict.get("conversation_from", {}) or {})
        )

    def __str__(self):
        return f"ConversationLead: {self.connector_name}"

    @staticmethod
    def serialize(lead: 'ConversationLead') -> str:
        """ Serialize a ConversationLead object to JSON. If you want to take this
        this object outside the process, you can use this method to serialize it
        It allows you to serialize the object and then deserialize it in another process.
        Custom subclasses must be registered with register_lead_class() to be deserialized."""

        # Obtener el nombre de la clase
        class_name = _class_path(lead.__class__)
        # Obtener los atributos del objeto
        attributes = {k: v for k, v in lead.__dict__.items() if k != 'metadata'}
        #  remove connector from attributes
        attributes.pop('connector', None)
        # Crear un diccionario con el nombre de la clase y los atributos
        data = {
            'class_name': class_name,
            'attributes': attributes
        }
        # Serializar a JSON
        return json.dumps(data, cls=ConversationPeerEncoder)

    @staticmethod
    def deserialize(serialized_data: str) -> 'ConversationLead':
        """ Deserialize a JSON string to a ConversationLead object.
        and re-attach the source connector to the object attribute connector.

        Only classes registered with register_lead_class() (and the built-in
        connector leads) are accepted; any other class name raises ValueError."""

        data = json.loads(serialized_data)
        if not isinstance(data, dict):
            raise ValueError("Serialized ConversationLead must be a JSON object")
        attributes = data.get('attributes', {})
        if not isinstance(attributes, dict):
            raise ValueError("Serialized ConversationLead 'attributes' must be a JSON object")

        cls = get_registered_lead_class(data.get('class_name'))

        # Inspeccionar el constructor de la clase
        constructor_params = inspect.signature(cls).parameters

        # Filtrar los atributos que coinciden con los parámetros del constructor
        init_args = {k: attributes[k] for k in constructor_params if k in attributes}

        # Crear una instancia de la clase con los argumentos
        instance = cls(**init_args)

        # set attributes
        for k, v in attributes.items():
            if k not in constructor_params and not (k.startswith('__') and k.endswith('__')):
                setattr(instance, k, v)

        if isinstance(instance.conversation_from, dict):
            instance.conversation_from = ConversationPeer.from_dict(instance.conversation_from)

        # set connector
        connector_name = instance.connector_name
        instance.connector = BaseConnector.get_connector_by_name(connector_name) if connector_name else None

        return instance


register_lead_class(ConversationLead)
