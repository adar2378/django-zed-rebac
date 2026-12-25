from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from .errors import MissingActorError
from .types import Actor, SystemActor, is_system_actor


@dataclass
class AuthContext:
    """Per-request authorization context with memoized scope frontiers."""

    actor: Actor
    elevated: bool = False
    sudo_reason: str | None = None
    allowed_internal: frozenset[str] = frozenset()
    internal_reasons: tuple[str, ...] = ()
    frontiers: dict[int, dict[tuple[str, str], object]] = field(
        default_factory=dict[int, dict[tuple[str, str], object]]
    )
    generations: dict[int, int] = field(default_factory=dict[int, int])

    def invalidate(self) -> None:
        """Clear all cached scope frontiers in this context."""
        self.frontiers.clear()
        self.generations.clear()


_current_context: ContextVar[AuthContext | None] = ContextVar("rebac_auth_context", default=None)


@contextmanager
def actor_context(actor: Actor) -> Generator[AuthContext, None, None]:
    """Bind an actor to the current execution context."""
    ctx = AuthContext(actor=actor)
    token = _current_context.set(ctx)
    try:
        yield ctx
    finally:
        _current_context.reset(token)


@contextmanager
def system_context(reason: str = "") -> Generator[AuthContext, None, None]:
    """Elevate the current execution context while preserving any active actor."""
    outer = _current_context.get()
    actor: Actor = outer.actor if outer is not None else SystemActor(reason=reason)
    ctx = AuthContext(
        actor=actor,
        elevated=True,
        sudo_reason=reason,
        allowed_internal=outer.allowed_internal if outer is not None else frozenset(),
        internal_reasons=outer.internal_reasons if outer is not None else (),
    )
    token = _current_context.set(ctx)
    try:
        yield ctx
    finally:
        _current_context.reset(token)


@contextmanager
def allow_internal(resources: Iterable[str], *, reason: str) -> Generator[AuthContext, None, None]:
    """Temporarily allow internal access to the named resource types."""
    ctx = _current_context.get()
    if ctx is None:
        raise MissingActorError("allow_internal requires an active actor context")
    elevated = AuthContext(
        actor=ctx.actor,
        allowed_internal=ctx.allowed_internal | frozenset(resources),
        internal_reasons=(*ctx.internal_reasons, reason),
    )
    token = _current_context.set(elevated)
    try:
        yield elevated
    finally:
        _current_context.reset(token)


@contextmanager
def evaluator_scope() -> Generator[AuthContext | None, None, None]:
    """Open an isolated frontier-memoization scope for the current context."""
    ctx = _current_context.get()
    if ctx is None:
        yield None
        return
    scoped = replace(ctx, frontiers={}, generations={})
    token = _current_context.set(scoped)
    try:
        yield scoped
    finally:
        _current_context.reset(token)


def current_context() -> AuthContext | None:
    """Return the active AuthContext, or None if unset."""
    return _current_context.get()


def current_actor() -> Actor:
    """Return the active actor, raising MissingActorError if unset."""
    ctx = _current_context.get()
    if ctx is None:
        raise MissingActorError("No active actor in current context")
    return ctx.actor


def is_sudo() -> bool:
    """Return True if the active context is elevated via system_context or SystemActor."""
    ctx = _current_context.get()
    return ctx is not None and (ctx.elevated or is_system_actor(ctx.actor))


def current_sudo_reason() -> str | None:
    """Return the active elevation reason, or None if not elevated."""
    ctx = _current_context.get()
    if ctx is None:
        return None
    if ctx.elevated:
        return ctx.sudo_reason
    if is_system_actor(ctx.actor):
        return ctx.actor.reason
    return None


def is_internal_allowed(resource_type: str) -> bool:
    """Return True if internal access to resource_type is explicitly granted in this context."""
    ctx = _current_context.get()
    return ctx is not None and resource_type in ctx.allowed_internal
