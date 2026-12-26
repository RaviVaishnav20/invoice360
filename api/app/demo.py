"""Demo data: two synthetic users with a year of invoices, for building and testing dashboards
without real documents (S-14.1, architecture §17).

- `python -m app.demo seed` (`make seed-demo`) creates, or re-creates, the users in `DEMO_USERS`
  (password from `DEMO_PASSWORD`) with 12 months of invoices up to today:
  - groceries every 3 days, with bulk items once a month (staples such as milk on every trip, so
    they show as recurring),
    dining, fuel, a pharmacy run now and then
  - each grocery store has its own price level (Lulu and DMart cheaper, Spinneys and BigBasket
    dearer), so the same product's store comparison (S-21.2) has a clear order
  - monthly utilities, telecom and subscriptions (Netflix and iCloud+ as subscription bills with
    their period and renewal date, S-21.3; Dropbox only by its "Subscriptions" lines), and one
    yearly subscription
  - a few durables, and trips away (S-22.3): the UAE user to Paris and to Mumbai on 14-17 Jan
    (flight, hotel, Uber rides and meals; a relative date when 14-17 Jan isn't inside the year),
    the India user to Dubai. Tickets print their route and the hotel its stay, so trips group.
  - AE and IN merchants; AED, INR, USD and EUR
  - a card statement for the last full month, its charges linked to the card-paid invoices
    (S-28.1, `app.demo_statements`)
- `python -m app.demo clear` (`make clear-demo`) deletes them, and every merchant only demo data
  uses.

Everything is made up and deterministic (a fixed random seed per user and the day it runs), and no
AI is called. Line-item categories come from the category tree by name (an item whose category
the admin renamed or removed has none); purchase types and validation are worked out as the
pipeline does; line items are matched to products without AI (S-19.1) and checked for recurring
purchases (S-19.2); durable items get their category's default warranty (S-20.1); trips are
grouped (S-22.3). AED amounts use the stored exchange rate for the invoice date, or
`FALLBACK_AED` when there is none (a fresh database), so `make recompute-fx` can correct them
later.

Demo rows are marked `users.is_demo` and `merchants.is_demo`. Every other row (batches, documents,
invoices, line items) belongs to a demo user and goes with it. Each document's file is a one-page
PDF drawn from its invoice and marked "Demo data" (S-20.2), so the invoice downloads; it has no
page images. Clearing the demo users deletes their files too.
"""

import argparse
import datetime as dt
import hashlib
import io
import os
import random
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

import pymupdf
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.passwords import MIN_PASSWORD_LENGTH, hash_password
from app.categorise.nature import CategoryNature, load_natures, purchase_nature
from app.config import get_settings
from app.db import get_sessionmaker, user_session
from app.demo_statements import CardPurchase, seed_card_statement
from app.documents.keys import original_key
from app.fx.convert import FILS, RATE_PLACES, to_aed
from app.insights.dining import RESTAURANT
from app.matching.engine import refresh_links
from app.models import (
    Batch,
    Category,
    CategorySource,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Merchant,
    PurchaseNature,
    Trip,
    User,
    UserRole,
    UserStatus,
)
from app.pipeline.save import normalise_merchant_name
from app.products.recurring import detect_for_user
from app.products.service import match_lines
from app.recurring.subscriptions import SUBSCRIPTION, Period, shift
from app.storage import Storage, get_storage
from app.trips.grouping import group_trips
from app.validation.rules import Context, validate_invoice
from app.warranties.service import refresh_invoice_warranties

DEMO_PASSWORD_ENV = "DEMO_PASSWORD"  # noqa: S105 - name of the variable, not a password
DEMO_FILENAME = "demo-invoice.pdf"
DAYS = 365
# Roughly one invoice in 40 is seeded with a wrong total, so the review queue isn't empty.
WRONG_TOTAL_EVERY = 40
# Every this many-th purchase, if it's a meal out, leaves a tip of `TIP_PERCENT` (S-23.1).
TIP_EVERY = 4
TIP_PERCENT = Decimal(10)

# AED per unit when no rate is stored for the day: approximate 2025-26 values.
FALLBACK_AED: dict[str, Decimal] = {
    "AED": Decimal(1),
    "USD": Decimal("3.6725"),
    "INR": Decimal("0.0425"),
    "EUR": Decimal("4.10"),
}


@dataclass(frozen=True)
class DemoUser:
    email: str
    name: str
    home: str  # AE or IN
    display_currency: str
    seed: int


DEMO_USERS: tuple[DemoUser, ...] = (
    DemoUser("demo-ae@example.com", "Demo user (UAE)", "AE", "AED", 14_1),
    DemoUser("demo-in@example.com", "Demo user (India)", "IN", "INR", 14_2),
)


@dataclass(frozen=True)
class Item:
    description: str
    category: str  # path in the category tree: "Groceries/Dairy"
    low: Decimal
    high: Decimal
    tax_rate: Decimal | None = None  # None: no tax printed
    unit: str | None = None
    qty_range: tuple[Decimal, Decimal] | None = None  # weighed or metered items
    # The purchase type when the category's default doesn't fit: a ride is a service, though
    # "Fuel and transport" defaults to consumable (S-22.3).
    nature: PurchaseNature | None = None


def _item(
    description: str,
    category: str,
    low: str,
    high: str | None = None,
    tax: str | None = None,
    unit: str | None = None,
    qty: tuple[str, str] | None = None,
) -> Item:
    return Item(
        description,
        category,
        Decimal(low),
        Decimal(high or low),
        Decimal(tax) if tax is not None else None,
        unit,
        (Decimal(qty[0]), Decimal(qty[1])) if qty else None,
    )


@dataclass(frozen=True)
class Shop:
    name: str
    country: str
    currency: str
    kind: str  # invoices.extras.category: grocery, restaurant, utility…
    doc_kind: str  # receipt or invoice
    platform: str | None = None
    price_level: Decimal = Decimal(1)  # prices here, against the item's usual range
    # Printed category fields, e.g. a subscription's service, plan and period (S-21.3).
    category_fields: tuple[tuple[str, str], ...] = ()
    # A restaurant's service charge, in percent of the subtotal (S-23.1).
    service_charge: Decimal | None = None


def _subscription(
    name: str, country: str, currency: str, service: str, plan: str, period: str
) -> Shop:
    fields = (("service", service), ("plan", plan), ("period", period))
    return Shop(name, country, currency, "subscription", "invoice", name, category_fields=fields)


@dataclass
class Purchase:
    date: dt.date
    shop: Shop
    lines: list[tuple[Item, Decimal, Decimal]]  # item, quantity, unit price
    payment: str
    wrong_total: bool = False
    fields: dict[str, Any] | None = None  # printed category fields (a ticket's route, S-22.3)


@dataclass
class Plan:
    purchases: list[Purchase] = field(default_factory=list)


AE_VAT = "5"
GROCERY_AE: tuple[Item, ...] = (
    _item("ALMARAI FRESH MILK 2L", "Groceries/Dairy", "10.50", "12.50", AE_VAT),
    _item("LABAN UP 1L", "Groceries/Dairy", "5.00", "6.25", AE_VAT),
    _item("CHEDDAR SLICES 200G", "Groceries/Dairy", "12.00", "16.00", AE_VAT),
    _item("BANANA", "Groceries/Produce", "5.50", "7.95", AE_VAT, "kg", ("0.6", "1.8")),
    _item("TOMATO", "Groceries/Produce", "4.25", "6.95", AE_VAT, "kg", ("0.5", "1.5")),
    _item("APPLE RED", "Groceries/Produce", "8.50", "12.00", AE_VAT, "kg", ("0.5", "1.5")),
    _item("ARABIC BREAD 6PCS", "Groceries/Bakery", "2.00", "3.50", AE_VAT),
    _item("CROISSANT 4PCS", "Groceries/Bakery", "10.00", "14.00", AE_VAT),
    _item("TISSUE BOX 5X200", "Groceries/Household", "18.00", "25.00", AE_VAT),
    _item("DISHWASH LIQUID 1L", "Groceries/Household", "9.00", "14.00", AE_VAT),
    _item("BASMATI RICE 5KG", "Groceries", "45.00", "60.00", AE_VAT),
    _item("CHICKEN BREAST 1KG", "Groceries", "28.00", "36.00", AE_VAT),
    _item("EGGS 30PCS", "Groceries", "20.00", "26.00", AE_VAT),
)
GROCERY_IN: tuple[Item, ...] = (
    _item("AMUL TAAZA MILK 1L", "Groceries/Dairy", "54", "58"),
    _item("AMUL BUTTER 500G", "Groceries/Dairy", "270", "290", "5"),
    _item("PANEER 200G", "Groceries/Dairy", "85", "100", "5"),
    _item("ONION", "Groceries/Produce", "30", "50", None, "kg", ("1", "3")),
    _item("POTATO", "Groceries/Produce", "25", "40", None, "kg", ("1", "3")),
    _item("BANANA 1 DOZEN", "Groceries/Produce", "50", "70"),
    _item("BROWN BREAD 400G", "Groceries/Bakery", "45", "55"),
    _item("SURF EXCEL 1KG", "Groceries/Household", "130", "150", "18"),
    _item("VIM BAR 3PCS", "Groceries/Household", "30", "40", "18"),
    _item("TOOR DAL 1KG", "Groceries", "150", "180", "5"),
    _item("ATTA 5KG", "Groceries", "230", "280", "5"),
    _item("BASMATI RICE 5KG", "Groceries", "550", "700", "5"),
)
# Bought on every grocery trip (S-19.2: milk shows as recurring about every 3 days).
STAPLES: frozenset[str] = frozenset(
    {"ALMARAI FRESH MILK 2L", "ARABIC BREAD 6PCS", "AMUL TAAZA MILK 1L", "BROWN BREAD 400G"}
)
# Bulk items bought once a month, on the month's first grocery trip, as households stock up. Drawn
# at random into baskets they made one month's groceries half again another's (S-22.3).
MONTHLY_STOCK: frozenset[str] = frozenset(
    {"BASMATI RICE 5KG", "TISSUE BOX 5X200", "ATTA 5KG", "SURF EXCEL 1KG"}
)
DINING_AE: tuple[Item, ...] = (
    _item("FALAFEL WRAP", "Dining", "12.00", "16.00", AE_VAT),
    _item("MANAKEESH ZAATAR", "Dining", "8.00", "12.00", AE_VAT),
    _item("CAPPUCCINO", "Dining", "18.00", "22.00", AE_VAT),
    _item("CHEESE BURGER", "Dining", "45.00", "60.00", AE_VAT),
    _item("FRIES", "Dining", "15.00", "20.00", AE_VAT),
    _item("FRESH ORANGE JUICE", "Dining", "15.00", "22.00", AE_VAT),
    _item("MIXED GRILL", "Dining", "75.00", "95.00", AE_VAT),
    _item("HUMMUS", "Dining", "22.00", "28.00", AE_VAT),
)
DINING_IN: tuple[Item, ...] = (
    _item("MASALA DOSA", "Dining", "120", "160", "5"),
    _item("PANEER TIKKA", "Dining", "280", "340", "5"),
    _item("COLD COFFEE", "Dining", "180", "250", "5"),
    _item("VEG THALI", "Dining", "250", "350", "5"),
    _item("BUTTER NAAN", "Dining", "60", "80", "5"),
    _item("DAL MAKHANI", "Dining", "280", "340", "5"),
)
DINING_FR: tuple[Item, ...] = (
    _item("CROQUE MONSIEUR", "Dining", "14.00", "18.00", "10"),
    _item("CAFE CREME", "Dining", "5.00", "6.50", "10"),
    _item("SALADE NICOISE", "Dining", "16.00", "21.00", "10"),
    _item("CREPE SUCREE", "Dining", "8.00", "11.00", "10"),
)
PHARMACY_AE: tuple[Item, ...] = (
    _item("PANADOL EXTRA 24S", "Health and pharmacy", "15.00", "20.00", AE_VAT),
    _item("VITAMIN D3 1000IU", "Health and pharmacy", "45.00", "70.00", AE_VAT),
    _item("HAND SANITIZER 250ML", "Health and pharmacy", "10.00", "15.00", AE_VAT),
)
PHARMACY_IN: tuple[Item, ...] = (
    _item("DOLO 650 15S", "Health and pharmacy", "30", "35", "5"),
    _item("VITAMIN C 500MG", "Health and pharmacy", "150", "250", "5"),
    _item("ORS SACHET 4S", "Health and pharmacy", "80", "100", "5"),
)

SHOPS = {
    "grocery_ae": (
        Shop("Carrefour Hypermarket", "AE", "AED", "grocery", "receipt"),
        Shop("Lulu Hypermarket", "AE", "AED", "grocery", "receipt", price_level=Decimal("0.94")),
        Shop("Spinneys", "AE", "AED", "grocery", "receipt", price_level=Decimal("1.08")),
    ),
    "grocery_in": (
        Shop("DMart", "IN", "INR", "grocery", "receipt", price_level=Decimal("0.95")),
        Shop("Reliance Fresh", "IN", "INR", "grocery", "receipt"),
        Shop(
            "BigBasket", "IN", "INR", "grocery", "invoice", "BigBasket", price_level=Decimal("1.06")
        ),
    ),
    "dining_ae": (
        Shop("Operation Falafel", "AE", "AED", "restaurant", "receipt"),
        Shop("Al Mallah", "AE", "AED", "restaurant", "receipt"),
        Shop("Starbucks", "AE", "AED", "restaurant", "receipt"),
    ),
    "dining_in": (
        Shop("Saravana Bhavan", "IN", "INR", "restaurant", "receipt", service_charge=Decimal(5)),
        Shop("Haldiram's", "IN", "INR", "restaurant", "receipt"),
        Shop("Starbucks", "IN", "INR", "restaurant", "receipt"),
    ),
    "dining_fr": (Shop("Cafe de la Paix", "FR", "EUR", "restaurant", "receipt"),),
    "fuel_ae": (
        Shop("ENOC", "AE", "AED", "fuel", "receipt"),
        Shop("ADNOC", "AE", "AED", "fuel", "receipt"),
    ),
    "fuel_in": (
        Shop("Indian Oil", "IN", "INR", "fuel", "receipt"),
        Shop("HP Petrol Pump", "IN", "INR", "fuel", "receipt"),
    ),
    "pharmacy_ae": (Shop("Aster Pharmacy", "AE", "AED", "pharmacy", "receipt"),),
    "pharmacy_in": (Shop("Apollo Pharmacy", "IN", "INR", "pharmacy", "receipt"),),
}

FUEL_AE = _item("SUPER 98", "Fuel and transport", "2.60", "3.20", AE_VAT, "L", ("35", "55"))
FUEL_IN = _item("PETROL", "Fuel and transport", "94", "106", None, "L", ("20", "35"))

# Monthly bills: (shop, item, day of month, summer factor for electricity).
_UTILITY = "Utilities and telecom"
MONTHLY: dict[str, tuple[tuple[Shop, Item, int, bool], ...]] = {
    "AE": (
        (
            Shop("DEWA", "AE", "AED", "utility", "invoice"),
            _item("ELECTRICITY AND WATER", _UTILITY, "380", "520", AE_VAT),
            8,
            True,
        ),
        (
            Shop("Etisalat", "AE", "AED", "utility", "invoice"),
            _item("HOME INTERNET 500MBPS", _UTILITY, "389", None, AE_VAT),
            12,
            False,
        ),
        (
            Shop("du", "AE", "AED", "utility", "invoice"),
            _item("MOBILE POSTPAID PLAN", _UTILITY, "150", "210", AE_VAT),
            20,
            False,
        ),
        (
            _subscription("Netflix", "AE", "AED", "Netflix", "Standard", "monthly"),
            _item("NETFLIX STANDARD", "Subscriptions", "39", None, AE_VAT),
            3,
            False,
        ),
        (
            _subscription("Apple", "AE", "AED", "iCloud+", "200 GB", "monthly"),
            _item("ICLOUD+ 200GB", "Subscriptions", "10.99", None, AE_VAT),
            9,
            False,
        ),
        (
            Shop("Dropbox", "US", "USD", "services", "invoice", "Dropbox"),
            _item("DROPBOX PLUS MONTHLY", "Subscriptions", "11.99"),
            15,
            False,
        ),
    ),
    "IN": (
        (
            Shop("Tata Power", "IN", "INR", "utility", "invoice"),
            _item("ELECTRICITY CHARGES", _UTILITY, "1800", "2600"),
            6,
            True,
        ),
        (
            Shop("Airtel", "IN", "INR", "utility", "invoice"),
            _item("POSTPAID 599 PLAN", _UTILITY, "599", None, "18"),
            10,
            False,
        ),
        (
            Shop("ACT Fibernet", "IN", "INR", "utility", "invoice"),
            _item("BROADBAND 300MBPS", _UTILITY, "1050", None, "18"),
            14,
            False,
        ),
        (
            _subscription("Netflix", "IN", "INR", "Netflix", "Standard", "monthly"),
            _item("NETFLIX STANDARD", "Subscriptions", "499", None, "18"),
            3,
            False,
        ),
        (
            _subscription("Apple", "IN", "INR", "iCloud+", "200 GB", "monthly"),
            _item("ICLOUD+ 200GB", "Subscriptions", "219", None, "18"),
            9,
            False,
        ),
        (
            Shop("Dropbox", "US", "USD", "services", "invoice", "Dropbox"),
            _item("DROPBOX PLUS MONTHLY", "Subscriptions", "11.99"),
            15,
            False,
        ),
    ),
}

# Yearly subscriptions, paid once inside the demo year: (days before today, shop, item).
YEARLY: dict[str, tuple[tuple[int, Shop, Item], ...]] = {
    "AE": (
        (
            200,
            _subscription("Microsoft", "AE", "AED", "Microsoft 365", "Family", "yearly"),
            _item("MICROSOFT 365 FAMILY 12 MONTHS", "Subscriptions", "359", None, AE_VAT),
        ),
    ),
    "IN": (
        (
            300,
            _subscription("Amazon", "IN", "INR", "Amazon Prime", "Annual", "yearly"),
            _item("AMAZON PRIME ANNUAL MEMBERSHIP", "Subscriptions", "1499", None, "18"),
        ),
    ),
}

# One-off purchases: (days before today, shop, items with quantity).
_ONE_OFF = tuple[int, Shop, tuple[tuple[Item, str], ...]]
DURABLES: dict[str, tuple[_ONE_OFF, ...]] = {
    "AE": (
        (
            320,
            Shop("Sharaf DG", "AE", "AED", "retail", "invoice"),
            (
                (_item("MACBOOK AIR 13 M3 16GB", "Electronics/Laptop", "4299", None, AE_VAT), "1"),
                (_item("USB-C HUB 7-IN-1", "Electronics/Accessories", "149", None, AE_VAT), "1"),
            ),
        ),
        (
            240,
            Shop("Jumbo Electronics", "AE", "AED", "retail", "invoice"),
            ((_item('SAMSUNG 55" QLED TV', "Electronics/TV", "2499", None, AE_VAT), "1"),),
        ),
        (
            150,
            Shop("IKEA", "AE", "AED", "retail", "invoice"),
            (
                (_item("SOFA 3-SEAT", "Home", "2195", None, AE_VAT), "1"),
                (_item("CUSHION COVER", "Home", "25", None, AE_VAT), "4"),
            ),
        ),
        (
            90,
            Shop("Amazon.ae", "AE", "AED", "ecommerce", "invoice", "Amazon"),
            (
                (_item("IPHONE 16 128GB", "Electronics/Phone", "3399", None, AE_VAT), "1"),
                (_item("20W USB-C CHARGER", "Electronics/Accessories", "79", None, AE_VAT), "1"),
            ),
        ),
        (
            45,
            Shop("Sharaf DG", "AE", "AED", "retail", "invoice"),
            ((_item("WASHING MACHINE 8KG", "Appliances", "1899", None, AE_VAT), "1"),),
        ),
        (
            20,
            Shop("Nike Dubai Mall", "AE", "AED", "retail", "receipt"),
            ((_item("RUNNING SHOES", "Fashion", "449", None, AE_VAT), "1"),),
        ),
        # Orders on Amazon India, sent to family: the same platform in two countries (S-23.1).
        (
            200,
            Shop("Amazon.in", "IN", "INR", "ecommerce", "invoice", "Amazon"),
            ((_item("PRESSURE COOKER 5L", "Home", "2499", None, "18"), "1"),),
        ),
        (
            60,
            Shop("Amazon.in", "IN", "INR", "ecommerce", "invoice", "Amazon"),
            ((_item("USB-C CABLE 1M", "Electronics/Accessories", "349", None, "18"), "3"),),
        ),
    ),
    "IN": (
        (
            300,
            Shop("Croma", "IN", "INR", "retail", "invoice"),
            ((_item("LG 1.5 TON SPLIT AC", "Appliances", "42990", None, "18"), "1"),),
        ),
        (
            210,
            Shop("Reliance Digital", "IN", "INR", "retail", "invoice"),
            ((_item("SAMSUNG GALAXY S24 256GB", "Electronics/Phone", "74999", None, "18"), "1"),),
        ),
        (
            130,
            Shop("Amazon.in", "IN", "INR", "ecommerce", "invoice", "Amazon"),
            (
                (_item("BOAT AIRDOPES 141", "Electronics/Accessories", "1299", None, "18"), "1"),
                (_item("USB-C CABLE 1M", "Electronics/Accessories", "349", None, "18"), "2"),
            ),
        ),
        (
            75,
            Shop("Croma", "IN", "INR", "retail", "invoice"),
            ((_item("LENOVO THINKPAD E14", "Electronics/Laptop", "89990", None, "18"), "1"),),
        ),
        (
            30,
            Shop("Myntra", "IN", "INR", "ecommerce", "invoice", "Myntra"),
            ((_item("COTTON KURTA SET", "Fashion", "1999", None, "5"), "2"),),
        ),
    ),
}


@dataclass(frozen=True)
class TripSpec:
    """A trip away (S-22.3): its flight (with the route its ticket prints), meals at the trip's
    places, and optionally a hotel and rides. It starts `before` days before today, or on a fixed
    day of the year (`on`, month and day) when that is fully past and inside the year."""

    before: int
    length: int  # days, first and last included
    airline: Shop
    flight: Item
    route: tuple[str, str]  # airport codes: home, destination
    flight_numbers: tuple[str, str]
    dining: str  # key of SHOPS and DINING_ITEMS
    on: tuple[int, int] | None = None
    hotel: tuple[Shop, Item, str] | None = None  # shop, the stay (one line), city
    rides: tuple[Shop, Item] | None = None


def _airline(name: str, country: str, currency: str) -> Shop:
    return Shop(name, country, currency, "travel", "flight_ticket", name)


TRIPS: dict[str, tuple[TripSpec, ...]] = {
    "AE": (
        TripSpec(
            200,
            6,
            _airline("Emirates", "AE", "AED"),
            _item("RETURN FLIGHT DXB-CDG", "Travel", "3150", None, AE_VAT),
            ("DXB", "CDG"),
            ("EK 073", "EK 074"),
            "dining_fr",
        ),
        # Acceptance (S-22.3): "Mumbai, 14-17 Jan" with the flight, the hotel and local spend.
        TripSpec(
            110,
            4,
            _airline("flydubai", "AE", "AED"),
            _item("RETURN FLIGHT DXB-BOM", "Travel", "1290", None, AE_VAT),
            ("DXB", "BOM"),
            ("FZ 445", "FZ 446"),
            "dining_in",
            on=(1, 14),
            hotel=(
                Shop("Trident Nariman Point", "IN", "INR", "travel", "hotel_booking"),
                _item("DELUXE ROOM, 3 NIGHTS", "Travel", "27000", None, "18"),
                "Mumbai",
            ),
            rides=(
                Shop("Uber", "IN", "INR", "services", "receipt", "Uber"),
                replace(
                    _item("UBER RIDE", "Fuel and transport", "180", "650"),
                    nature=PurchaseNature.SERVICE,
                ),
            ),
        ),
    ),
    "IN": (
        TripSpec(
            160,
            5,
            _airline("IndiGo", "IN", "INR"),
            _item("RETURN FLIGHT BOM-DXB", "Travel", "24500", None, "5"),
            ("BOM", "DXB"),
            ("6E 1451", "6E 1452"),
            "dining_ae",
        ),
    ),
}
# How often groceries are bought: a steady rhythm keeps the monthly figure stable (S-21.1).
GROCERY_EVERY = dt.timedelta(days=3)
# Trips placed this close to another are moved a month earlier.
TRIP_GAP_DAYS = 3


def trip_days(trips: tuple[TripSpec, ...], today: dt.date) -> list[tuple[TripSpec, dt.date]]:
    """Each trip with its first day: trips on a fixed day first, then the others, each moved a month
    earlier while it comes too close to one already placed. Trips that start before the year are
    left out."""
    start = today - dt.timedelta(days=DAYS - 1)
    placed: list[tuple[TripSpec, dt.date]] = []
    for spec in sorted(trips, key=lambda t: t.on is None):
        first = today - dt.timedelta(days=spec.before)
        if spec.on is not None:
            month, day = spec.on
            fixed = dt.date(today.year, month, day)
            if fixed + dt.timedelta(days=spec.length - 1) >= today:
                fixed = fixed.replace(year=today.year - 1)
            if fixed >= start:
                first = fixed

        def clashes(day: dt.date, spec: TripSpec = spec) -> bool:
            gap = dt.timedelta(days=TRIP_GAP_DAYS)
            last = day + dt.timedelta(days=spec.length - 1)
            return any(
                day <= other + dt.timedelta(days=o.length - 1) + gap and other <= last + gap
                for o, other in placed
            )

        while clashes(first):
            first -= dt.timedelta(days=30)
        if first >= start:
            placed.append((spec, first))
    return sorted(placed, key=lambda p: p[1])


def _ref(*parts: object) -> str:
    """A made-up booking reference, the same for the same parts."""
    return hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:6].upper()


def _flight_fields(spec: TripSpec, first: dt.date) -> dict[str, Any]:
    home, away = spec.route
    last = first + dt.timedelta(days=spec.length - 1)
    out, back = spec.flight_numbers

    def leg(origin: str, destination: str, day: dt.date, number: str) -> dict[str, Any]:
        return {
            "origin": origin,
            "destination": destination,
            "departure_date": day.isoformat(),
            "arrival_date": day.isoformat(),
            "flight_number": number,
            "cabin": "Economy",
        }

    return {
        "booking_type": "flight",
        "booking_reference": _ref(spec.airline.name, first),
        "segments": [leg(home, away, first, out), leg(away, home, last, back)],
    }


def _hotel_fields(hotel: tuple[Shop, Item, str], first: dt.date, length: int) -> dict[str, Any]:
    shop, _, city = hotel
    last = first + dt.timedelta(days=length - 1)
    return {
        "booking_type": "hotel",
        "booking_reference": _ref(shop.name, first),
        "hotel_name": shop.name,
        "hotel_city": city,
        "check_in": first.isoformat(),
        "check_out": last.isoformat(),
        "nights": length - 1,
        "rooms": 1,
    }


DINING_ITEMS = {"dining_ae": DINING_AE, "dining_in": DINING_IN, "dining_fr": DINING_FR}


def _price(rng: random.Random, item: Item, level: Decimal = Decimal(1)) -> Decimal:
    if item.low == item.high and level == 1:
        return item.low
    drawn = rng.randint(int(item.low * 100), int(item.high * 100))
    cents = int((drawn * level).to_integral_value(ROUND_HALF_UP))
    if item.high >= 100:  # whole amounts for larger prices
        cents -= cents % 100
    return Decimal(cents) / 100


def _qty(rng: random.Random, item: Item) -> Decimal:
    if item.qty_range is None:
        return Decimal(rng.choice((1, 1, 1, 2)))
    low, high = item.qty_range
    grams = rng.randint(int(low * 1000), int(high * 1000))
    return Decimal(grams) / 1000


def _payment(rng: random.Random, home: str) -> str:
    choices = ("card", "card", "card", "cash") if home == "AE" else ("upi", "upi", "card", "cash")
    return rng.choice(choices)


def _pick_lines(
    rng: random.Random, items: tuple[Item, ...], low: int, high: int
) -> list[tuple[Item, Decimal, Decimal]]:
    chosen = rng.sample(items, k=min(len(items), rng.randint(low, high)))
    return [(item, _qty(rng, item), _price(rng, item)) for item in chosen]


def _pick_groceries(
    rng: random.Random,
    items: tuple[Item, ...],
    low: int,
    high: int,
    level: Decimal,
    stock_up: bool = False,
) -> list[tuple[Item, Decimal, Decimal]]:
    """The staples, then more lines up to `low` to `high` in all, at a store's price `level`. The
    bulk items come once, on a stock-up trip."""
    staples = tuple(item for item in items if item.description in STAPLES)
    stock = tuple(item for item in items if item.description in MONTHLY_STOCK)
    others = tuple(item for item in items if item.description not in STAPLES | MONTHLY_STOCK)
    chosen = [*staples, *rng.sample(others, k=max(0, rng.randint(low, high) - len(staples)))]
    lines = [(item, _qty(rng, item), _price(rng, item, level)) for item in chosen]
    if stock_up:
        lines += [(item, Decimal(1), _price(rng, item, level)) for item in stock]
    return lines


def _days(start: dt.date, end: dt.date) -> Iterator[dt.date]:
    day = start
    while day <= end:
        yield day
        day += dt.timedelta(days=1)


def build_plan(user: DemoUser, today: dt.date) -> Plan:
    """Every purchase for `user` in the `DAYS` up to `today`, by date. Same input, same plan."""
    rng = random.Random(f"{user.seed}:{today.isoformat()}")  # noqa: S311 - demo data, not secrets
    # Trips draw from their own stream, so a trip's purchases never change everyday spending.
    trip_rng = random.Random(f"{user.seed}:{today.isoformat()}:trips")  # noqa: S311 - as above
    start = today - dt.timedelta(days=DAYS - 1)
    home = user.home.lower()
    away = trip_days(TRIPS[user.home], today)
    away_days: dict[dt.date, TripSpec] = {}
    for spec, first in away:
        for offset in range(spec.length):
            away_days[first + dt.timedelta(days=offset)] = spec
    plan = Plan()
    add = plan.purchases.append

    def one_off(when: dt.date, shop: Shop, lines: tuple[tuple[Item, str], ...]) -> None:
        priced = [(item, Decimal(qty), _price(rng, item)) for item, qty in lines]
        add(Purchase(when, shop, priced, "card"))

    # Groceries every 3 days (a steady figure, S-21.1), dining every 3-6, fuel (or pharmacy) on
    # their own rhythm; abroad, meals (and rides) at the trip's places instead.
    next_grocery, next_dining, next_fuel, next_pharmacy = (
        start + dt.timedelta(days=rng.randint(0, 3)),
        start + dt.timedelta(days=rng.randint(0, 5)),
        start + dt.timedelta(days=rng.randint(0, 9)),
        start + dt.timedelta(days=rng.randint(10, 30)),
    )
    stocked: tuple[int, int] | None = None  # the month bulk items were last bought
    for day in _days(start, today):
        # Monthly bills come wherever the user is.
        for shop, item, day_of_month, summer in MONTHLY[user.home]:
            if day.day != day_of_month:
                continue
            price = _price(rng, item)
            if summer and day.month in (6, 7, 8, 9):
                price = (price * Decimal("1.8")).quantize(Decimal(1))
            add(Purchase(day, shop, [(item, Decimal(1), price)], "card"))
        trip = away_days.get(day)
        if trip is not None:
            for _ in range(trip_rng.randint(1, 2)):
                add(
                    Purchase(
                        day,
                        trip_rng.choice(SHOPS[trip.dining]),
                        _pick_lines(trip_rng, DINING_ITEMS[trip.dining], 1, 3),
                        "card",
                    )
                )
            if trip.rides is not None:
                ride_shop, ride = trip.rides
                for _ in range(trip_rng.randint(1, 2)):
                    price = _price(trip_rng, ride)
                    add(Purchase(day, ride_shop, [(ride, Decimal(1), price)], "card"))
            continue
        if day >= next_grocery:
            items = GROCERY_AE if user.home == "AE" else GROCERY_IN
            shop = rng.choice(SHOPS[f"grocery_{home}"])
            stock_up = (day.year, day.month) != stocked
            basket = _pick_groceries(rng, items, 5, 7, shop.price_level, stock_up)
            stocked = (day.year, day.month)
            add(Purchase(day, shop, basket, _payment(rng, user.home)))
            next_grocery = day + GROCERY_EVERY
        if day >= next_dining:
            items = DINING_AE if user.home == "AE" else DINING_IN
            shop = rng.choice(SHOPS[f"dining_{home}"])
            add(Purchase(day, shop, _pick_lines(rng, items, 1, 4), _payment(rng, user.home)))
            next_dining = day + dt.timedelta(days=rng.randint(3, 6))
        if day >= next_fuel:
            fuel = FUEL_AE if user.home == "AE" else FUEL_IN
            shop = rng.choice(SHOPS[f"fuel_{home}"])
            add(Purchase(day, shop, [(fuel, _qty(rng, fuel), _price(rng, fuel))], "card"))
            next_fuel = day + dt.timedelta(days=rng.randint(7, 12))
        if day >= next_pharmacy:
            items = PHARMACY_AE if user.home == "AE" else PHARMACY_IN
            shop = rng.choice(SHOPS[f"pharmacy_{home}"])
            add(Purchase(day, shop, _pick_lines(rng, items, 1, 3), _payment(rng, user.home)))
            next_pharmacy = day + dt.timedelta(days=rng.randint(20, 40))

    for before, shop, item in YEARLY[user.home]:
        if before < DAYS:
            one_off(today - dt.timedelta(days=before), shop, ((item, "1"),))
    for before, shop, lines in DURABLES[user.home]:
        if before < DAYS:
            one_off(today - dt.timedelta(days=before), shop, lines)
    for spec, first in away:
        booked = max(first - dt.timedelta(days=21), start)  # three weeks ahead, if inside the year
        flight = [(spec.flight, Decimal(1), _price(trip_rng, spec.flight))]
        add(Purchase(booked, spec.airline, flight, "card", fields=_flight_fields(spec, first)))
        if spec.hotel is not None:
            hotel_shop, stay, _ = spec.hotel
            hotel_booked = max(first - dt.timedelta(days=14), start)
            stay_lines = [(stay, Decimal(1), _price(trip_rng, stay))]
            fields = _hotel_fields(spec.hotel, first, spec.length)
            add(Purchase(hotel_booked, hotel_shop, stay_lines, "card", fields=fields))

    plan.purchases.sort(key=lambda p: (p.date, p.shop.name))
    for index, purchase in enumerate(plan.purchases):
        purchase.wrong_total = index % WRONG_TOTAL_EVERY == WRONG_TOTAL_EVERY - 1
    return plan


def _money(value: Decimal) -> Decimal:
    return value.quantize(FILS, rounding=ROUND_HALF_UP)


def _category_ids(db: Session) -> dict[str, uuid.UUID]:
    """Category id by path ("Groceries/Dairy"), names case-folded."""
    rows = db.execute(select(Category.id, Category.parent_id, Category.name)).all()
    names = {row.id: row.name for row in rows}
    parents = {row.id: row.parent_id for row in rows}
    paths: dict[str, uuid.UUID] = {}
    for row in rows:
        parent = parents[row.id]
        path = row.name if parent is None else f"{names.get(parent, '')}/{row.name}"
        paths[path.casefold()] = row.id
    return paths


def _extras(shop: Shop, day: dt.date, printed: dict[str, Any] | None = None) -> dict[str, Any]:
    """The invoice's category and printed category fields. A subscription bill prints the period it
    pays for and when it renews: one period on from `day`."""
    extras: dict[str, Any] = {"category": shop.kind}
    fields: dict[str, Any] = {**dict(shop.category_fields), **(printed or {})}
    period = Period(fields["period"]) if "period" in fields else None
    if shop.kind == SUBSCRIPTION and period is not None:
        renews = shift(day, period)
        fields["period_start"] = day.isoformat()
        fields["period_end"] = (renews - dt.timedelta(days=1)).isoformat()
        fields["renewal_date"] = renews.isoformat()
    if fields:
        extras["category_fields"] = fields
    return extras


def _gst_parts(shop: Shop, tax_total: Decimal) -> dict[str, str] | None:
    """The GST parts an Indian tax invoice prints (S-23.2): IGST for an online order shipped from
    another state, else CGST and SGST, half each. A receipt prints only the total."""
    if shop.country != "IN" or shop.doc_kind != "invoice" or not tax_total:
        return None
    if shop.platform == "Amazon" and shop.kind != SUBSCRIPTION:
        return {"igst": f"{tax_total:.2f}"}
    cgst = _money(tax_total / 2)
    return {"cgst": f"{cgst:.2f}", "sgst": f"{tax_total - cgst:.2f}"}


def _merchant(db: Session, shop: Shop, cache: dict[tuple[str, str], uuid.UUID]) -> uuid.UUID:
    """The merchant for `shop`, created (marked demo) if new. An existing one is reused as is."""
    normalised = normalise_merchant_name(shop.name)
    key = (normalised, shop.country)
    if key in cache:
        return cache[key]
    merchant_id = db.scalar(
        select(Merchant.id).where(
            Merchant.normalised_name == normalised, Merchant.country == shop.country
        )
    )
    if merchant_id is None:
        merchant = Merchant(
            name=shop.name,
            normalised_name=normalised,
            country=shop.country,
            platform=shop.platform,
            is_demo=True,
        )
        db.add(merchant)
        db.flush()
        merchant_id = merchant.id
    cache[key] = merchant_id
    return merchant_id


@dataclass
class Seeded:
    users: int = 0
    invoices: int = 0
    line_items: int = 0
    needs_review: int = 0
    recurring: int = 0  # recurring products found, over both users
    warranties: int = 0  # default warranties of durable items, over both users
    trips: int = 0  # over both users
    transactions: int = 0  # demo card and bank statement rows, over both users (S-28.1, S-29.2)
    payment_links: int = 0  # invoices linked to their card charge, over both users


@dataclass
class _Context:
    categories: dict[str, uuid.UUID]
    natures: dict[uuid.UUID, CategoryNature]
    threshold: Decimal
    storage: Storage
    merchants: dict[tuple[str, str], uuid.UUID] = field(default_factory=dict)


def _aed_rate(db: Session, currency: str, on: dt.date) -> Decimal:
    found = to_aed(db, Decimal(1), currency, on).fx_rate
    return found if found is not None else FALLBACK_AED[currency].quantize(RATE_PLACES)


def _money_text(amount: Decimal | None) -> str:
    return "" if amount is None else f"{amount:,.2f}"


def demo_pdf(invoice: Invoice, shop: Shop, lines: list[LineItem]) -> bytes:
    """A one-page PDF of a demo invoice, marked as demo data."""
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)  # A4 in points
        y = 60.0

        def write(text: str, x: float = 50, size: float = 10, bold: bool = False) -> None:
            page.insert_text((x, y), text, fontsize=size, fontname="hebo" if bold else "helv")

        write("DEMO DATA - not a real invoice", size=9)
        y += 30
        write(shop.name, size=16, bold=True)
        y += 22
        write(f"{(shop.doc_kind or 'invoice').capitalize()} {invoice.invoice_no}")
        y += 14
        write(f"Date: {invoice.date:%d/%m/%Y}" if invoice.date else "Date:")
        y += 30
        write("Item", bold=True)
        write("Qty", x=360, bold=True)
        write(f"Amount ({invoice.currency})", x=440, bold=True)
        for line in lines:
            y += 16
            if y > 760:
                break
            write(line.description_raw[:60])
            write(f"{line.qty.normalize():f}" if line.qty is not None else "", x=360)
            write(_money_text(line.line_total), x=440)
        y += 28
        if invoice.tax_total:
            write("Tax", x=360)
            write(_money_text(invoice.tax_total), x=440)
            y += 16
        fields = (invoice.extras or {}).get("category_fields") or {}
        for label, name in (("Service charge", "service_charge"), ("Tip", "tip")):
            if fields.get(name):
                write(label, x=360)
                write(_money_text(Decimal(fields[name])), x=440)
                y += 16
        write("Total", x=360, bold=True)
        write(_money_text(invoice.grand_total), x=440, bold=True)
        out = io.BytesIO()
        pdf.save(out, garbage=3, deflate=True)
        return out.getvalue()


def _restaurant_charges(shop: Shop, number: int, subtotal: Decimal) -> dict[str, Decimal]:
    """A meal's printed service charge (the restaurant's rate) and, now and then, a tip of about
    `TIP_PERCENT`, rounded up to a whole unit. Both are added to the total."""
    if shop.kind != RESTAURANT:
        return {}
    charges: dict[str, Decimal] = {}
    if shop.service_charge:
        charges["service_charge"] = _money(subtotal * shop.service_charge / 100)
    if number % TIP_EVERY == 0:
        charges["tip"] = (subtotal * TIP_PERCENT / 100).to_integral_value(rounding=ROUND_CEILING)
    return charges


def _save_purchase(
    db: Session,
    user_id: uuid.UUID,
    batch_id: uuid.UUID,
    number: int,
    purchase: Purchase,
    ctx: _Context,
    seeded: Seeded,
) -> CardPurchase | None:
    """Save one purchase. Returns it with the amount really paid when a card paid it (S-28.1)."""
    shop = purchase.shop
    uploaded = dt.datetime.combine(purchase.date, dt.time(12), tzinfo=dt.UTC)
    document = Document(
        user_id=user_id,
        batch_id=batch_id,
        source_channel="upload",
        original_filename=DEMO_FILENAME,
        mime="application/pdf",
        size_bytes=0,
        sha256=hashlib.sha256(f"demo:{user_id}:{number}".encode()).hexdigest(),
        status=DocumentStatus.PROCESSED,
        doc_kind=shop.doc_kind,
        created_at=uploaded,
    )
    db.add(document)
    db.flush()

    rate = _aed_rate(db, shop.currency, purchase.date)
    lines: list[LineItem] = []
    for line_no, (item, qty, unit_price) in enumerate(purchase.lines, start=1):
        line_total = _money(qty * unit_price)
        tax = _money(line_total * item.tax_rate / 100) if item.tax_rate else None
        category_id = ctx.categories.get(item.category.casefold())
        nature = item.nature or purchase_nature(
            ctx.natures.get(category_id) if category_id else None,
            line_total * rate,
            ctx.threshold,
        )
        lines.append(
            LineItem(
                user_id=user_id,
                line_no=line_no,
                description_raw=item.description,
                qty=qty,
                unit=item.unit,
                unit_price=unit_price,
                line_total=line_total,
                tax_rate=item.tax_rate,
                tax_amount=tax,
                category_id=category_id,
                category_source=CategorySource.RULE.value if category_id else None,
                purchase_nature=nature.value if nature else None,
            )
        )
    subtotal = sum((line.line_total or Decimal(0) for line in lines), Decimal(0))
    tax_total = sum((line.tax_amount or Decimal(0) for line in lines), Decimal(0))
    charges = _restaurant_charges(shop, number, subtotal)
    grand_total = subtotal + tax_total + sum(charges.values(), Decimal(0))
    printed = {**(purchase.fields or {}), **{k: f"{v:.2f}" for k, v in charges.items()}}
    charged = grand_total
    if purchase.wrong_total:
        grand_total += Decimal(10) if shop.currency != "INR" else Decimal(100)
    extras = _extras(shop, purchase.date, printed or None)
    if gst := _gst_parts(shop, tax_total):
        extras["type_fields"] = gst
    invoice = Invoice(
        user_id=user_id,
        document_id=document.id,
        merchant_id=_merchant(db, shop, ctx.merchants),
        doc_kind=shop.doc_kind,
        invoice_no=f"DEMO-{number:05d}",
        date=purchase.date,
        country=shop.country,
        currency=shop.currency,
        subtotal=subtotal,
        tax_total=tax_total if tax_total else None,
        grand_total=grand_total,
        fx_rate=rate,
        grand_total_aed=_money(grand_total * rate),
        payment_method=purchase.payment,
        card_last4="4242" if purchase.payment == "card" else None,
        extras=extras,
        provisional=False,
        created_at=uploaded,
    )
    db.add(invoice)
    db.flush()
    for line in lines:
        line.invoice_id = invoice.id
    db.add_all(lines)
    invoice.validation = validate_invoice(invoice, lines, Context(received_on=purchase.date))
    if not invoice.validation["passed"]:
        document.status = DocumentStatus.NEEDS_REVIEW
        seeded.needs_review += 1
    pdf = demo_pdf(invoice, shop, lines)
    key = original_key(user_id, document.id, "pdf")
    stored = ctx.storage.save(key, io.BytesIO(pdf))
    document.original_key = key
    document.size_bytes = stored.size
    seeded.invoices += 1
    seeded.line_items += len(lines)
    if purchase.payment != "card":
        return None
    return CardPurchase(invoice, shop.name, shop.country, charged)


def clear_demo(db: Session, storage: Storage | None = None) -> int:
    """Delete every demo user (their data and files go with them) and every merchant still marked
    demo. Returns the number of users deleted."""
    storage = storage or get_storage()
    deleted = db.scalars(delete(User).where(User.is_demo.is_(True)).returning(User.id)).all()
    db.execute(delete(Merchant).where(Merchant.is_demo.is_(True)))
    db.commit()
    for user_id in deleted:
        storage.delete_prefix(str(user_id))
    return len(deleted)


def seed_demo(
    db: Session, password: str, today: dt.date | None = None, storage: Storage | None = None
) -> Seeded:
    """Replace the demo users and their data with a fresh year up to `today`."""
    storage = storage or get_storage()
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"{DEMO_PASSWORD_ENV} must be set and at least {MIN_PASSWORD_LENGTH} characters."
        )
    today = today or dt.date.today()
    taken = db.scalar(
        select(User.email).where(
            User.email.in_([u.email for u in DEMO_USERS]), User.is_demo.is_(False)
        )
    )
    if taken is not None:
        raise ValueError(f"{taken} is a real account; demo data won't replace it.")
    clear_demo(db, storage)

    seeded = Seeded()
    password_hash = hash_password(password)
    for spec in DEMO_USERS:
        user = User(
            email=spec.email,
            display_name=spec.name,
            password_hash=password_hash,
            role=UserRole.USER,
            status=UserStatus.ACTIVE,
            display_currency=spec.display_currency,
            home_country=spec.home,
            is_demo=True,
        )
        db.add(user)
        db.commit()
        seeded.users += 1
        with user_session(user.id) as scoped:
            ctx = _Context(
                categories=_category_ids(scoped),
                natures=load_natures(scoped),
                threshold=get_settings().durable_min_aed,
                storage=storage,
            )
            batch = Batch(user_id=user.id, source_channel="upload")
            scoped.add(batch)
            scoped.flush()
            card_paid: list[CardPurchase] = []
            for number, purchase in enumerate(build_plan(spec, today).purchases, start=1):
                paid = _save_purchase(scoped, user.id, batch.id, number, purchase, ctx, seeded)
                if paid is not None:
                    card_paid.append(paid)
            scoped.commit()
            # S-28.1: the last full month's card statement, and its charges linked to invoices.
            seeded.transactions += seed_card_statement(
                scoped,
                user.id,
                spec.home,
                spec.seed,
                today,
                card_paid,
                lambda currency, on: _aed_rate(scoped, currency, on),
                storage,
            )
            seeded.payment_links += refresh_links(scoped, user.id).linked
            scoped.commit()
            lines = scoped.scalars(select(LineItem).where(LineItem.user_id == user.id)).all()
            match_lines(scoped, user.id, lines, use_ai=False)
            seeded.recurring += detect_for_user(scoped, user.id, today).recurring
            durable = {
                line.invoice_id
                for line in lines
                if line.purchase_nature == PurchaseNature.DURABLE.value
            }
            for invoice_id in sorted(durable):  # S-20.1: default warranties of the laptop, TV…
                seeded.warranties += refresh_invoice_warranties(scoped, user.id, invoice_id)
            group_trips(scoped, user.id)
            seeded.trips += len(
                scoped.scalars(select(Trip.id).where(Trip.user_id == user.id)).all()
            )
            scoped.commit()
    return seeded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.demo")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "seed", help=f"Create the demo users and a year of data ({DEMO_PASSWORD_ENV})"
    )
    commands.add_parser("clear", help="Delete the demo users, their data and demo-only merchants")
    args = parser.parse_args(argv)

    with get_sessionmaker()() as db:
        if args.command == "clear":
            print(f"Deleted {clear_demo(db)} demo users and their data.")
            return 0
        try:
            seeded = seed_demo(db, os.environ.get(DEMO_PASSWORD_ENV, ""))
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    emails = ", ".join(u.email for u in DEMO_USERS)
    print(
        f"Seeded {seeded.users} demo users ({emails}): {seeded.invoices} invoices, "
        f"{seeded.line_items} line items, {seeded.needs_review} needing review, "
        f"{seeded.recurring} recurring products, {seeded.warranties} warranties, "
        f"{seeded.trips} trips, {seeded.transactions} statement rows, "
        f"{seeded.payment_links} invoices linked to their card charge."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
