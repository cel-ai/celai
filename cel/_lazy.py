"""Lazy attribute loading for the public package facades (PEP 562).

A facade declares ``{module_path: (name, ...)}`` and gets a module-level
``__getattr__`` / ``__dir__`` pair. Names are imported from their defining module
on first access and cached in the facade's globals, so ``import cel`` stays cheap
and optional SDKs (aiogram, deepgram, chromadb...) load only when used.

Unknown names fall back to importing the submodule of the same name, which keeps
``pkg.submodule`` attribute access working for packages that used to import their
submodules eagerly.
"""
import importlib
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple


def lazy_exports(
    package: str,
    exports: Mapping[str, Sequence[str]],
    package_globals: Dict[str, Any],
) -> Tuple[Callable[[str], Any], Callable[[], List[str]]]:
    origins = {name: module for module, names in exports.items() for name in names}

    def __getattr__(name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        module_path = origins.get(name)
        if module_path is not None:
            value = getattr(importlib.import_module(module_path), name)
        else:
            submodule = f"{package}.{name}"
            try:
                value = importlib.import_module(submodule)
            except ModuleNotFoundError as exc:
                if exc.name != submodule:
                    raise
                raise AttributeError(f"module {package!r} has no attribute {name!r}") from None
        package_globals[name] = value
        return value

    def __dir__() -> List[str]:
        return sorted(set(package_globals) | set(origins))

    return __getattr__, __dir__
