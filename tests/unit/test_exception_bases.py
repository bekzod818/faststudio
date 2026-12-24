"""Every exception FastStudio defines subclasses `FastStudioError` (ADR-0030 §2, M70)."""

from __future__ import annotations

import pytest

from faststudio import FastStudioError
from faststudio.actions import ActionRefused
from faststudio.auth.guard import WriteRefused
from faststudio.security.rate_limit import RateLimiterUnavailable
from faststudio.sessions import StoreUnavailable
from faststudio.storage import StorageUnavailable


@pytest.mark.parametrize(
    "exception",
    [
        ActionRefused("refused"),
        WriteRefused("last_admin", "refused"),
        RateLimiterUnavailable(),
        StoreUnavailable(),
        StorageUnavailable(),
    ],
    ids=lambda exc: type(exc).__name__,
)
def test_a_broad_except_fast_studio_error_catches_it(exception: Exception) -> None:
    assert isinstance(exception, FastStudioError)
    with pytest.raises(FastStudioError):
        raise exception


@pytest.mark.parametrize(
    "cls", [ActionRefused, WriteRefused, RateLimiterUnavailable, StoreUnavailable]
)
def test_the_new_base_comes_right_before_exception(cls: type[Exception]) -> None:
    """Adding the base is additive: `except Exception` and `except <the class>` still match."""
    assert cls.__mro__[1:] == (FastStudioError, Exception, BaseException, object)
