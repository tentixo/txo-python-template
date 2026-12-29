"""OData sidecar — for a repo that talks to an OData API (Business Central, Dynamics 365, SharePoint, SAP).

HOW TO USE
    1. Copy this file to `src/<your_app>/odata.py`. From then on it is your repo's code: change it freely.
    2. Use it with the client you already have:

        from <your_app>.odata import fetch_metadata, entity_sets, iter_odata, odata_filter

        for vendor in iter_odata(client, "vendors", params={"$filter": odata_filter({"blocked": False})}):
            ...

WHY IT IS NOT IN txo-core
    The core knows no protocol's special rules. OData has several that are easy to get wrong, so they are
    written down once, here, with tests — and a repo that never meets OData never sees them.

WHAT IS IN IT
    odata_filter     a $filter from a dict, with every value quoted the way OData wants it
    odata_literal    one value as OData writes it (a quote in a text is doubled, not escaped)
    odata_query      the query string, encoded the way OData servers read it (a space is %20, never +)
    iter_odata       every item of a collection, following @odata.nextLink page by page
    fetch_metadata   the $metadata document (XML) — what the service has
    entity_sets      the names of the collections in that document

It needs nothing but txo-core and the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from uuid import UUID
from xml.etree import ElementTree

from txo_core.errors import ApiServerError, ConfigError
from txo_core.http import ApiClient

_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(/[A-Za-z_][A-Za-z0-9_]*)*")  # a property, or a path: address/city
_COMPARE = ("eq", "ne", "gt", "ge", "lt", "le")
_TEXT_FUNCTIONS = ("contains", "startswith", "endswith")
_QUERY_SAFE = "$'(),/:"  # left as written in a query value; everything else is percent-encoded, a space as %20


def odata_literal(value: Any) -> str:
    """One value as OData writes it in a URL.

    The messy part is text: it goes in single quotes, and a quote inside it is doubled — `O'Brien` becomes
    `'O''Brien'`. A value pasted into a filter without this breaks the filter, or changes what it asks.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):  # before int: True is also an int
        return "true" if value else "false"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, UUID):
        return str(value)  # a GUID is written bare, without quotes
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ConfigError(f"OData needs a date-time with its time zone; got {value!r}",
                              fix="Give the time zone, e.g. datetime.now(UTC).")
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise ConfigError(f"No OData form for a value of type {type(value).__name__}: {value!r}",
                      fix="Convert it to text, a number, a bool, a date, a datetime or a UUID first.")


def odata_filter(conditions: Mapping[str, Any]) -> str:
    """A `$filter` in which every condition must hold.

        odata_filter({"name": "O'Brien", "blocked": False})         name eq 'O''Brien' and blocked eq false
        odata_filter({"amount": ("gt", 100)})                       amount gt 100
        odata_filter({"name": ("startswith", "Ab")})                startswith(name,'Ab')

    A plain value means "equals". A pair is (operator, value): eq ne gt ge lt le, or contains startswith
    endswith for text. Anything this cannot say — `or`, brackets — write by hand, with `odata_literal` for
    the values.
    """
    if not conditions:
        raise ConfigError("An OData filter needs at least one condition",
                          fix="To fetch everything, leave $filter out instead of passing an empty one.")
    parts = []
    for field, condition in conditions.items():
        if not _FIELD.fullmatch(field):
            raise ConfigError(f"Not an OData property name: {field!r}",
                              fix="Use the property's name as $metadata spells it; a path uses / (address/city).")
        operator, value = condition if isinstance(condition, tuple) and len(condition) == 2 else ("eq", condition)
        if operator in _COMPARE:
            parts.append(f"{field} {operator} {odata_literal(value)}")
        elif operator in _TEXT_FUNCTIONS:
            if not isinstance(value, str):
                raise ConfigError(f"{operator} compares text; {field} was given {value!r}",
                                  fix="Pass the text to look for.")
            parts.append(f"{operator}({field},{odata_literal(value)})")
        else:
            raise ConfigError(f"Unknown OData operator {operator!r} for {field}",
                              fix=f"Use one of: {', '.join(_COMPARE + _TEXT_FUNCTIONS)}.")
    return " and ".join(parts)


def odata_query(params: Mapping[str, Any]) -> str:
    """The query string for OData options: `$filter=blocked%20eq%20false&$top=10`.

    Written by hand on purpose. A general HTTP library encodes a space as `+` and the `$` of an option's name
    as `%24`; both are legal in a web form, and not every OData server reads them back. Here a space is `%20`
    and `$`, quotes, brackets and commas stay as they are.
    """
    return "&".join(f"{quote(str(key), safe='$')}={quote(str(value), safe=_QUERY_SAFE)}"
                    for key, value in params.items())


def iter_odata(client: ApiClient, url: str, *, params: Mapping[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    """Yield every item of a collection, following `@odata.nextLink` until there is none.

    A server hands out a page at a time and a link to the next. The link is a full URL that already holds the
    query, so `params` go with the first request only. The client refuses a link to another host.

    `params` are the OData system options — `$filter`, `$select`, `$top`, `$orderby`, `$expand` — written into
    the URL by `odata_query`.
    """
    page = client.get_json(f"{url}?{odata_query(params)}" if params else url)
    while True:
        if not isinstance(page, dict) or not isinstance(page.get("value"), list):
            raise ApiServerError("reply is not an OData collection (no 'value' list)", method="GET", url=url,
                                 fix="Check that the URL names a collection (an entity set), not a single record.")
        yield from page["value"]
        next_link = page.get("@odata.nextLink")  # absent on the last page — that is the protocol
        if not next_link:
            return
        page = client.get_json(next_link)


def fetch_metadata(client: ApiClient) -> str:
    """The service's `$metadata` document, as XML text: every collection, its properties and their types.

    Read it once when you start with an API — it answers "what is this field called" without guessing. The
    client's base URL must be the service root (for Business Central: …/api/v2.0/ or the OData root).
    """
    return client.request("GET", "$metadata", headers={"Accept": "application/xml"}).text


def entity_sets(metadata_xml: str) -> list[str]:
    """The names of the collections (entity sets) a `$metadata` document declares, sorted."""
    try:
        root = ElementTree.fromstring(metadata_xml)
    except ElementTree.ParseError as e:
        raise ApiServerError(f"$metadata is not XML: {e}", method="GET", url="$metadata") from None
    return sorted(element.attrib["Name"] for element in root.iter()
                  if element.tag.endswith("}EntitySet") and "Name" in element.attrib)
