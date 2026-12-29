"""The OData sidecar, proven against the current txo-core."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from odata import entity_sets, fetch_metadata, iter_odata, odata_filter, odata_literal, odata_query
from txo_core.auth import ApiKeyAuth
from txo_core.errors import ApiServerError, ConfigError, SecurityError
from txo_core.http import ApiClient, HttpPolicy

POLICY = HttpPolicy.from_config({
    "timeout-seconds": 5, "max-retries": 0, "backoff-seconds": 1, "backoff-max-seconds": 30,
    "jitter-min-factor": 1, "jitter-max-factor": 1, "requests-per-second": 1000, "burst": 1000})

METADATA = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx">
  <edmx:DataServices>
    <Schema Namespace="Microsoft.NAV" xmlns="http://docs.oasis-open.org/odata/ns/edm">
      <EntityType Name="vendor"><Key><PropertyRef Name="id"/></Key></EntityType>
      <EntityContainer Name="NAV">
        <EntitySet Name="vendors" EntityType="Microsoft.NAV.vendor"/>
        <EntitySet Name="companies" EntityType="Microsoft.NAV.company"/>
      </EntityContainer>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>"""


def client(handler) -> ApiClient:
    return ApiClient("https://api.example/v2.0/", target="bc", policy=POLICY, auth=ApiKeyAuth("X-Api-Key", "K"),
                     transport=httpx.MockTransport(handler), sleep=lambda s: None, rng=random.Random(0))


@pytest.mark.parametrize(("value", "written"), [
    ("O'Brien", "'O''Brien'"), ("", "''"), ("a' or 1 eq 1 or 'x", "'a'' or 1 eq 1 or ''x'"),
    (True, "true"), (False, "false"), (None, "null"), (7, "7"), (2.5, "2.5"), (Decimal("10.20"), "10.20"),
    (UUID("12345678-1234-5678-1234-567812345678"), "12345678-1234-5678-1234-567812345678"),
    (date(2026, 12, 29), "2026-12-29"), (datetime(2026, 12, 29, 14, 30, tzinfo=UTC), "2026-12-29T14:30:00Z"),
])
def test_a_value_is_written_the_way_odata_wants_it(value, written):
    assert odata_literal(value) == written


def test_a_datetime_without_its_zone_and_an_unknown_type_are_refused():
    with pytest.raises(ConfigError, match="time zone"):
        odata_literal(datetime(2026, 12, 29, 14, 30))
    with pytest.raises(ConfigError, match="No OData form"):
        odata_literal(["a", "b"])


def test_a_filter_from_conditions():
    assert odata_filter({"name": "O'Brien", "blocked": False}) == "name eq 'O''Brien' and blocked eq false"
    assert odata_filter({"amount": ("gt", 100), "address/city": ("ne", "Lund")}) == \
        "amount gt 100 and address/city ne 'Lund'"
    assert odata_filter({"name": ("startswith", "Ab")}) == "startswith(name,'Ab')"


@pytest.mark.parametrize("conditions", [
    {}, {"name eq 'x' or 1": "y"}, {"name": ("like", "x")}, {"name": ("contains", 5)}, {"1name": "x"},
])
def test_a_filter_it_cannot_say_safely_is_refused(conditions):
    with pytest.raises(ConfigError):
        odata_filter(conditions)


def test_paging_follows_the_next_link_and_sends_the_filter_once():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "skiptoken" in str(request.url):
            return httpx.Response(200, json={"value": [{"id": 3}]})
        return httpx.Response(200, json={"value": [{"id": 1}, {"id": 2}],
                                         "@odata.nextLink": "https://api.example/v2.0/vendors?$skiptoken=2"})

    items = list(iter_odata(client(handler), "vendors", params={"$filter": odata_filter({"blocked": False})}))
    assert [item["id"] for item in items] == [1, 2, 3]
    assert seen[0] == "https://api.example/v2.0/vendors?$filter=blocked%20eq%20false"
    assert seen[1].endswith("vendors?$skiptoken=2")


def test_the_query_is_encoded_the_way_odata_servers_read_it():
    query = odata_query({"$filter": odata_filter({"name": "O'Brien & Co", "city": ("contains", "ö")}), "$top": 10})
    assert query == "$filter=name%20eq%20'O''Brien%20%26%20Co'%20and%20contains(city,'%C3%B6')&$top=10"
    assert "+" not in query and "%24" not in query


def test_a_next_link_to_another_host_is_refused_and_never_called():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host != "api.example":  # reached only if the client's check is gone
            return httpx.Response(200, json={"value": []})
        return httpx.Response(200, json={"value": [1], "@odata.nextLink": "https://evil.example/steal"})

    with pytest.raises(SecurityError, match="evil.example"):
        list(iter_odata(client(handler), "vendors"))
    assert seen == ["api.example"]


def test_a_reply_that_is_not_a_collection_is_an_api_error_with_a_fix():
    with pytest.raises(ApiServerError, match="not an OData collection") as info:
        list(iter_odata(client(lambda request: httpx.Response(200, json={"id": 1})), "vendors(1)"))
    assert "entity set" in info.value.fix


def test_metadata_is_fetched_as_xml_and_its_collections_listed():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=METADATA)

    xml = fetch_metadata(client(handler))
    assert seen[0].url.path == "/v2.0/$metadata" and seen[0].headers["Accept"] == "application/xml"
    assert entity_sets(xml) == ["companies", "vendors"]
    with pytest.raises(ApiServerError, match="not XML"):
        entity_sets("<html>maintenance")
