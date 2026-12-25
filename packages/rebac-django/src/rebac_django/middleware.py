from __future__ import annotations

from collections.abc import Awaitable, Callable
from inspect import iscoroutinefunction, markcoroutinefunction
from typing import cast

from django.conf import settings
from django.http import HttpRequest, HttpResponseBase
from rebac_core import ANONYMOUS, Actor, SubjectRef, actor_context

DEFAULT_USER_SUBJECT_TYPE = "auth/user"


def _actor_from_user(user: object) -> Actor:
    if user is None or not getattr(user, "is_authenticated", False):
        return ANONYMOUS
    pk: object = getattr(user, "pk", None)
    if pk is None:
        return ANONYMOUS
    subject_type = str(getattr(settings, "REBAC_USER_SUBJECT_TYPE", DEFAULT_USER_SUBJECT_TYPE))
    return SubjectRef.of(subject_type, pk)


class ActorMiddleware:
    """Sync and async Django middleware binding the request user into actor_context."""

    sync_capable = True
    async_capable = True

    def __init__(
        self,
        get_response: Callable[[HttpRequest], HttpResponseBase | Awaitable[HttpResponseBase]],
    ) -> None:
        """Store the next middleware or view callable."""
        self.get_response = get_response
        self._is_async = iscoroutinefunction(get_response)
        if self._is_async:
            markcoroutinefunction(self)

    def __call__(self, request: HttpRequest) -> HttpResponseBase | Awaitable[HttpResponseBase]:
        """Wrap sync or async request handling in an actor_context."""
        if self._is_async:
            return self._acall(request)
        with actor_context(_actor_from_user(getattr(request, "user", None))):
            return cast(HttpResponseBase, self.get_response(request))

    async def _acall(self, request: HttpRequest) -> HttpResponseBase:
        auser = getattr(request, "auser", None)
        user: object = (
            await cast(Callable[[], Awaitable[object]], auser)()
            if callable(auser)
            else getattr(request, "user", None)
        )
        with actor_context(_actor_from_user(user)):
            return await cast(Awaitable[HttpResponseBase], self.get_response(request))
