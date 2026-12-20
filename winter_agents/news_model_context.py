"""Bind an explicitly selected news model only to the caller's replay or research task."""
from contextlib import contextmanager
from contextvars import ContextVar

_news_model = ContextVar("winter_news_model", default=None)


def provider():
    """Only a provider explicitly bound to this task can make a paid request."""
    return _news_model.get()


def current():
    from . import model_tools
    selected = provider()
    return model_tools if selected is None else selected


@contextmanager
def using(provider):
    from . import model_tools
    token = _news_model.set(None if provider is model_tools else provider)
    try:
        yield
    finally:
        _news_model.reset(token)
