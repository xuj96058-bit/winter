"""Bind an explicitly selected news model only to the caller's replay or research task."""
from contextlib import contextmanager
from contextvars import ContextVar

from . import vibe_local_model

_news_model = ContextVar("winter_news_model", default=vibe_local_model)


def current():
    return _news_model.get()


@contextmanager
def using(provider):
    token = _news_model.set(provider if provider is not None else vibe_local_model)
    try:
        yield
    finally:
        _news_model.reset(token)


@contextmanager
def inference_slot(backend):
    if backend is not vibe_local_model:
        yield True
        return
    from .inference_queue import slot
    with slot(backend) as acquired:
        yield acquired
