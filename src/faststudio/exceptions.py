"""Exception hierarchy for FastStudio, and its deprecation warning (ADR-0029 §2)."""

__all__ = ["ConfigurationError", "FastStudioDeprecationWarning", "FastStudioError"]


class FastStudioError(Exception):
    """Base class for every error raised by FastStudio."""


class ConfigurationError(FastStudioError):
    """Raised when FastStudio or a host-provided component is misconfigured.

    Usually raised at startup by ``Admin(...)`` and ``register()``. It can also
    be raised at request time when a host-provided component misbehaves, e.g.
    a custom ``AuthBackend`` returning an ``AuthenticatedUser`` with an empty
    ``auth_version``; the API layer turns that into a logged 500.
    """


class FastStudioDeprecationWarning(DeprecationWarning):
    """Emitted when code uses a deprecated FastStudio name, argument, option or flag.

    The message names the replacement and the version that removes the old
    form; the warning points at the line of your code that used it. Like any
    ``DeprecationWarning`` it is shown by default only under ``__main__`` and
    in test runners: run your tests with ``-W default::DeprecationWarning``
    (or as errors) to see uses before an upgrade. It is a warning, not a
    `FastStudioError`.
    """
