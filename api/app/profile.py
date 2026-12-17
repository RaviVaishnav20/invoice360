"""Choices a user can pick for their profile (S-2.3).

The database accepts any ISO code (see the checks on `users`); these lists only limit what the
forms offer and the API accepts.
"""

from typing import Literal

DisplayCurrency = Literal["AED", "INR", "USD", "EUR", "GBP", "SAR"]
HomeCountry = Literal["AE", "IN"]
