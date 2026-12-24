"""Consumer-owned ``SourceRegistry`` resolving clients by source id and protocol."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from typing import Any, Self, TypeVar

__all__ = ["SourceRegistry"]

T = TypeVar("T")


class SourceRegistry:
    """
    Thread-safe registry resolving external source clients by ``(name, protocol)``.

    Supports both eager instance registration (``register``) and lazy factory
    registration (``register_factory``) so rate limiters, daily quota latches,
    and circuit breakers are shared across threads within a run and deterministically
    closed when ``close()`` or context exit runs.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, dict[type[Any], Any]] = {}
        self._factories: dict[str, dict[type[Any], tuple[Callable[[], Any], bool]]] = {}
        self._shared_groups: dict[tuple[str, type[Any]], tuple[type[Any], ...]] = {}
        self._owned_instances: list[Any] = []

    def _detach_from_shared_group(self, name: str, protocol: type[Any]) -> None:
        old_group = self._shared_groups.pop((name, protocol), None)
        if old_group is None:
            return
        remaining = tuple(p for p in old_group if p is not protocol)
        for sibling in remaining:
            if len(remaining) > 1:
                self._shared_groups[(name, sibling)] = remaining
            else:
                self._shared_groups.pop((name, sibling), None)

    def register(self, name: str, protocol: type[T], source: T) -> None:
        """Register an existing ``source`` instance for ``(name, protocol)``."""
        with self._lock:
            self._detach_from_shared_group(name, protocol)
            self._entries.setdefault(name, {})[protocol] = source
            name_factories = self._factories.get(name)
            if name_factories is not None:
                name_factories.pop(protocol, None)

    def register_factory(
        self,
        name: str,
        protocol: type[T],
        factory: Callable[[], T],
        *,
        owned: bool = True,
    ) -> None:
        """Register a lazy factory materialized on first ``(name, protocol)`` access."""
        with self._lock:
            self._detach_from_shared_group(name, protocol)
            self._factories.setdefault(name, {})[protocol] = (factory, owned)
            name_entries = self._entries.get(name)
            if name_entries is not None:
                name_entries.pop(protocol, None)

    def register_shared_factory(
        self,
        name: str,
        protocols: Sequence[type[Any]],
        factory: Callable[[], Any],
        *,
        owned: bool = True,
    ) -> None:
        """Register one lazy factory shared across multiple protocols for ``name``."""
        group = tuple(dict.fromkeys(protocols))
        if not group:
            return
        with self._lock:
            name_factories = self._factories.setdefault(name, {})
            name_entries = self._entries.get(name)
            for proto in group:
                self._detach_from_shared_group(name, proto)
                name_factories[proto] = (factory, owned)
                if name_entries is not None:
                    name_entries.pop(proto, None)
            if len(group) > 1:
                for proto in group:
                    self._shared_groups[(name, proto)] = group

    def has(self, name: str, protocol: type[Any]) -> bool:
        """Return whether an instance or factory exists for ``(name, protocol)``."""
        with self._lock:
            return protocol in self._entries.get(
                name, {}
            ) or protocol in self._factories.get(name, {})

    def registered_sources(self) -> tuple[str, ...]:
        """Return sorted unique source identifiers registered in this registry."""
        with self._lock:
            return tuple(sorted(set(self._entries) | set(self._factories)))

    def try_get(self, name: str, protocol: type[T]) -> T | None:
        """Resolve ``(name, protocol)``, materializing a lazy factory if registered."""
        with self._lock:
            name_entries = self._entries.get(name)
            if name_entries is not None and protocol in name_entries:
                return name_entries[protocol]
            name_factories = self._factories.get(name)
            if name_factories is None or protocol not in name_factories:
                return None
            factory, owned = name_factories[protocol]
            instance = factory()
            target_entries = self._entries.setdefault(name, {})
            shared_group = self._shared_groups.get((name, protocol), (protocol,))
            for proto in shared_group:
                if name_factories.get(proto) == (factory, owned):
                    target_entries[proto] = instance
            if owned:
                self._owned_instances.append(instance)
            return instance

    def get(self, name: str, protocol: type[T]) -> T:
        """Resolve ``(name, protocol)`` or raise ``ValueError`` when unregistered."""
        source = self.try_get(name, protocol)
        if source is None:
            with self._lock:
                available = sorted(
                    {
                        p.__name__
                        for p in (
                            *self._entries.get(name, {}),
                            *self._factories.get(name, {}),
                        )
                    }
                )
            msg = (
                f"No source registered for {protocol.__name__} "
                f"under '{name}'. Available: {available}"
            )
            raise ValueError(msg)
        return source

    def get_all(self, protocol: type[T]) -> list[T]:
        """Return all registered sources implementing ``protocol``."""
        with self._lock:
            names = list(dict.fromkeys((*self._entries, *self._factories)))
        results: list[T] = []
        for name in names:
            resolved = self.try_get(name, protocol)
            if resolved is not None:
                results.append(resolved)
        return results

    def close(self) -> None:
        """
        Close every lazily instantiated client owned by this registry.

        Always attempts to close all remaining owned clients even if one raises;
        re-raises the first close failure after teardown completes.
        """
        with self._lock:
            instances = list(reversed(self._owned_instances))
            self._owned_instances.clear()
            for name, proto_map in self._factories.items():
                entries = self._entries.get(name)
                if entries is not None:
                    for proto in proto_map:
                        entries.pop(proto, None)
        seen: set[int] = set()
        first_error: Exception | None = None
        for inst in instances:
            obj_id = id(inst)
            if obj_id in seen:
                continue
            seen.add(obj_id)
            close_fn = getattr(inst, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    if first_error is None:
                        first_error = exc
        if first_error is not None:
            raise first_error

    def __enter__(self) -> Self:
        """Enter registry context."""
        return self

    def __exit__(self, *args: object) -> None:
        """Close owned clients upon context exit."""
        self.close()
