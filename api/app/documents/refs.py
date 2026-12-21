"""Reference numbers compared the way they're meant, not the way they're printed.

Kept free of other app imports, so the pipeline's save stage can use it too.
"""

import re

_NOT_REF = re.compile(r"[^0-9a-z]+")


def normalise_ref(value: str | None) -> str | None:
    """`INV-1042`, `#inv 1042` → `inv1042`. Leading zeros are kept: they're part of the number."""
    if not value:
        return None
    return _NOT_REF.sub("", value.casefold()) or None
