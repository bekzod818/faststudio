"""Per-locale names and labels of the contrib admins (ADR-0025 §4-5).

The texts use the public `LocalizedText` mapping form with every built-in
locale. Host subclasses may hide fields (``exclude``, ``many_to_many``):
`LabelledAdmin` then drops the labels of hidden fields, which `register()`
would refuse, unless the subclass sets its own ``column_labels``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar

from faststudio import ModelAdmin
from faststudio.i18n import LocalizedText


class LabelledAdmin(ModelAdmin):
    """A contrib admin whose default ``column_labels`` follow its subclasses' fields."""

    #: The contrib defaults, set by the factory class.
    _contrib_labels: ClassVar[Mapping[str, LocalizedText]] = MappingProxyType({})
    #: Which of those label many-to-many fields (kept only while listed).
    _contrib_many: ClassVar[Sequence[str]] = ()
    _labels_derived: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:  # noqa: ANN401 - ModelAdmin's keywords
        """Fit the default labels to a subclass's visible fields."""
        super().__init_subclass__(**kwargs)
        if "column_labels" in vars(cls):
            return  # the factory's defaults, or the host's own labels
        owner = next(k for k in cls.__mro__ if "column_labels" in vars(k))
        if "_contrib_labels" not in vars(owner) and not vars(owner).get("_labels_derived"):
            return  # labels a host set on a parent class: inherited as they are
        exclude: object = cls.exclude
        many: object = cls.many_to_many
        hidden = set(exclude) if isinstance(exclude, list | tuple) else set()
        shown = set(many) if isinstance(many, list | tuple) else set()
        cls.column_labels = MappingProxyType(
            {
                name: text
                for name, text in cls._contrib_labels.items()
                if name not in hidden and (name not in cls._contrib_many or name in shown)
            }
        )
        cls._labels_derived = True
