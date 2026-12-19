"""Download and read the ECB euro foreign exchange reference rates (S-12.1, architecture §6.2).

The ECB publishes, each business day around 16:00 CET, how many units of ~30 currencies one euro
buys. Two zipped CSV files are used:

- `eurofxref.zip`: the latest day. Header `Date, USD, JPY, …,` and a date like `18 December 2026`.
- `eurofxref-hist.zip`: every day since 1999. Header `Date,USD,JPY,…,` and ISO dates; currencies
  not quoted that day (or no longer quoted) are `N/A`.

Both end each line with a comma. `parse_csv` reads either into `{date: {currency: units per EUR}}`.
The source is fixed and public; the download is still capped in size, and so is the unzipped file.
"""

import csv
import datetime as dt
import io
import re
import urllib.request
import zipfile
from decimal import Decimal, InvalidOperation

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
MAX_CSV_BYTES = 50 * 1024 * 1024
TIMEOUT_SECONDS = 60
USER_AGENT = "invoice360-fx/1.0"

_CURRENCY = re.compile(r"^[A-Z]{3}$")

EcbRates = dict[dt.date, dict[str, Decimal]]


class EcbError(ValueError):
    """The ECB file could not be read."""


def download(url: str) -> bytes:
    """GET `url` and return its body. Network errors are `OSError` (`urllib.error.URLError`), so
    the caller can retry them."""
    if not url.startswith("https://"):
        raise EcbError("The ECB address must use https.")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        body: bytes = response.read(MAX_DOWNLOAD_BYTES + 1)
    if len(body) > MAX_DOWNLOAD_BYTES:
        raise EcbError("The ECB file is larger than expected.")
    return body


def unzip_csv(data: bytes) -> str:
    """The text of the single CSV file in an ECB zip."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [m for m in archive.infolist() if m.filename.lower().endswith(".csv")]
            if len(members) != 1:
                raise EcbError("Expected one CSV file in the ECB zip.")
            if members[0].file_size > MAX_CSV_BYTES:
                raise EcbError("The ECB CSV file is larger than expected.")
            return archive.read(members[0]).decode("utf-8-sig")
    except zipfile.BadZipFile as exc:
        raise EcbError("The ECB file is not a zip file.") from exc


def _parse_date(value: str) -> dt.date:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d %B %Y"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise EcbError(f"Unexpected date in the ECB file: {value!r}")


def _parse_rate(value: str) -> Decimal | None:
    value = value.strip()
    if not value or value.upper() == "N/A":
        return None
    try:
        rate = Decimal(value)
    except InvalidOperation as exc:
        raise EcbError(f"Unexpected rate in the ECB file: {value!r}") from exc
    if not rate.is_finite() or rate <= 0:
        raise EcbError(f"Unexpected rate in the ECB file: {value!r}")
    return rate


def parse_csv(text: str) -> EcbRates:
    """`{date: {currency: units of currency per 1 EUR}}` from an ECB CSV file (daily or history)."""
    rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
    if not rows:
        raise EcbError("The ECB file is empty.")
    header = [cell.strip() for cell in rows[0]]
    if not header or header[0] != "Date":
        raise EcbError("The ECB file doesn't start with a Date column.")
    columns = [(i, name) for i, name in enumerate(header) if i > 0 and _CURRENCY.match(name)]
    if not columns:
        raise EcbError("The ECB file has no currency columns.")
    rates: EcbRates = {}
    for row in rows[1:]:
        day = _parse_date(row[0])
        values: dict[str, Decimal] = {}
        for i, currency in columns:
            rate = _parse_rate(row[i]) if i < len(row) else None
            if rate is not None:
                values[currency] = rate
        if values:
            rates[day] = values
    return rates


def fetch(url: str) -> EcbRates:
    return parse_csv(unzip_csv(download(url)))
