"""Tests for conf-doc MCP HTTP client."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from onec_conf_doc.api.app import create_app
from onec_conf_doc.config import AppConfig
from onec_conf_doc.mcp.client import ConfDocApiClient, ConfDocApiError

FIXTURES = Path(__file__).parent / "fixtures" / "export_minimal"


def _testclient_to_httpx(test_client: TestClient, request: httpx.Request) -> httpx.Response:
    parsed = urlparse(str(request.url))
    path = parsed.path
    if parsed.query:
        path = f"{path}?{parsed.query}"

    content = request.content
    json_body: Any | None = None
    if content:
        json_body = httpx.Response(200, content=content).json()

    response = test_client.request(
        request.method,
        path,
        json=json_body,
    )
    return httpx.Response(
        status_code=response.status_code,
        headers=response.headers,
        content=response.content,
        request=request,
    )


@pytest.fixture
def api_client(tmp_path: Path) -> ConfDocApiClient:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    test_client = TestClient(create_app(cfg))
    test_client.post("/reindex", json={"skip_embeddings": True})

    transport = httpx.MockTransport(lambda req: _testclient_to_httpx(test_client, req))
    http = httpx.Client(transport=transport, base_url="http://testserver")
    client = ConfDocApiClient("http://testserver", default_configuration="ТестоваяКонфигурация")
    client._client = http
    yield client
    http.close()


def test_client_requires_base_url() -> None:
    with pytest.raises(ValueError, match="CONF_DOC_API_URL"):
        ConfDocApiClient("")


def test_client_connection_refused_mentions_api_url() -> None:
    url = "http://127.0.0.1:1"
    client = ConfDocApiClient(url, timeout=2.0)
    try:
        with pytest.raises(ConfDocApiError) as exc_info:
            client.health()
    finally:
        client.close()
    message = str(exc_info.value)
    assert url in message
    assert "CONF_DOC_API_URL" in message
    assert "conf-doc serve" in message
    assert message.strip() not in {"[Errno 111] Connection refused", "[WinError 10061]"}


def test_client_health_and_search(api_client: ConfDocApiClient) -> None:
    health = api_client.health()
    assert health["status"] == "ok"
    assert health["database"] == "ok"
    assert "version" in health

    results = api_client.search("номенклатура", top_k=3)
    assert len(results) >= 1
    assert results[0]["name"] == "Номенклатура"


def test_client_get_object_and_chunk(api_client: ConfDocApiClient) -> None:
    detail = api_client.get_object("Catalog", "Номенклатура")
    assert detail["object"]["name"] == "Номенклатура"
    assert detail["attributes_count"] >= 1

    chunk = api_client.get_object_chunk("Catalog", "Номенклатура", 0)
    assert chunk["chunk_index"] == 0
    assert "text" in chunk


def test_client_search_roles_by_object(api_client: ConfDocApiClient) -> None:
    results = api_client.search_roles_by_object("Catalog.Номенклатура", rights="Read")
    assert len(results) == 1
    assert results[0]["role"] == "ТестоваяРоль"


def test_client_not_found(api_client: ConfDocApiClient) -> None:
    with pytest.raises(ConfDocApiError) as exc_info:
        api_client.get_object("Catalog", "НетТакого")
    assert exc_info.value.status_code == 404


def test_client_passes_configuration_query() -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        captured.update(parse_qs(parsed.query))
        return httpx.Response(200, json={"object": {"name": "X"}}, request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = ConfDocApiClient("http://testserver", default_configuration="DefaultCfg")
    client._client = http
    client.get_object("Catalog", "Test")
    http.close()

    assert captured["configuration"] == ["DefaultCfg"]


def test_mcp_tools_registered() -> None:
    pytest.importorskip("mcp")
    from onec_conf_doc.mcp.server import create_mcp_server

    server = create_mcp_server(client=ConfDocApiClient("http://example.test"))
    tool_names = {tool.name for tool in server._tool_manager.list_tools()}  # noqa: SLF001
    expected = {
        "conf_doc_health",
        "conf_doc_list_configurations",
        "conf_doc_search",
        "conf_doc_search_roles_by_object",
        "conf_doc_list_objects",
        "conf_doc_get_object",
        "conf_doc_get_object_chunk",
        "conf_doc_query",
        "conf_doc_get_object_fields",
        "conf_doc_get_object_field",
        "conf_doc_get_tabular_section",
        "conf_doc_list_forms",
        "conf_doc_get_form",
        "conf_doc_list_form_elements",
        "conf_doc_get_form_element",
        "conf_doc_get_form_table",
        "conf_doc_get_form_attribute",
    }
    assert expected <= tool_names
    assert "conf_doc_delete_configuration" not in tool_names


def test_client_quotes_object_name_in_path() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.raw_path.decode("ascii"))
        return httpx.Response(404, json={"detail": "not found"}, request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = ConfDocApiClient("http://testserver")
    client._client = http
    with pytest.raises(ConfDocApiError):
        client.get_object("Document", "../../logs")
    with pytest.raises(ConfDocApiError):
        client.get_object_chunk("Document", "../../settings/embeddings", 0)
    http.close()

    assert captured[0].startswith("/objects/Document/..%2F..%2Flogs")
    assert captured[1].startswith("/objects/Document/..%2F..%2Fsettings%2Fembeddings/chunks/0")
    assert not captured[0].startswith("/logs")
    assert not captured[1].startswith("/settings/")


def test_client_object_fields_and_tabular_section(api_client: ConfDocApiClient) -> None:
    fields = api_client.get_object_fields("Catalog", "Номенклатура")
    assert any(a["name"] == "Артикул" for a in fields["attributes"])
    assert any(s["name"] == "ДополнительныеРеквизиты" for s in fields["tabular_sections"])

    reg = api_client.get_object_fields(
        "InformationRegister",
        "КадроваяИсторияСотрудников",
    )
    assert any(r["name"] == "КоличествоСтавок" for r in reg["resources"])
    assert len(reg["dimensions"]) >= 5

    resource = api_client.get_object_field(
        "InformationRegister",
        "КадроваяИсторияСотрудников",
        "КоличествоСтавок",
    )
    assert resource["kind"] == "resource"

    section = api_client.get_tabular_section(
        "Catalog",
        "Номенклатура",
        "ДополнительныеРеквизиты",
    )
    assert any(a["name"] == "Значение" for a in section["attributes"])


def test_client_forms_drilldown(api_client: ConfDocApiClient) -> None:
    forms = api_client.list_forms("Catalog", "Номенклатура")
    assert any(f["name"] == "ФормаЭлемента" for f in forms["forms"])

    overview = api_client.get_form("Catalog", "Номенклатура", "ФормаЭлемента")
    assert overview["form_name"] == "ФормаЭлемента"
    table = next(t for t in overview["tables"] if t["name"] == "ОстаткиТоваров")
    assert table["visible"] is False

    hidden = api_client.list_form_elements(
        "Catalog",
        "Номенклатура",
        "ФормаЭлемента",
        visible=False,
    )
    assert any(e["name"] == "ОстаткиТоваров" for e in hidden["elements"])

    element = api_client.get_form_element(
        "Catalog",
        "Номенклатура",
        "ФормаЭлемента",
        "Артикул",
    )
    assert element["name"] == "Артикул"
    assert element["kind"] == "InputField"

    table_payload = api_client.get_form_table(
        "Catalog",
        "Номенклатура",
        "ФормаЭлемента",
        "ОстаткиТоваров",
    )
    assert table_payload["name"] == "ОстаткиТоваров"
    assert len(table_payload["columns"]) >= 2

    attribute = api_client.get_form_attribute(
        "Catalog",
        "Номенклатура",
        "ФормаЭлемента",
        "ОстаткиТоваров",
    )
    assert attribute["name"] == "ОстаткиТоваров"
    col_names = {c["name"] for c in attribute["columns"]}
    assert "Склад" in col_names


def test_mcp_tool_error_sets_is_error(api_client: ConfDocApiClient) -> None:
    pytest.importorskip("mcp")
    from mcp.server.fastmcp.exceptions import ToolError
    from mcp.types import CallToolRequest, CallToolRequestParams

    from onec_conf_doc.mcp.server import create_mcp_server

    server = create_mcp_server(client=api_client)
    arguments = {"object_type": "Catalog", "name": "НетТакого"}
    with pytest.raises((ToolError, ConfDocApiError)):
        asyncio.run(server.call_tool("conf_doc_get_object", arguments))

    handler = server._mcp_server.request_handlers[CallToolRequest]  # noqa: SLF001
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name="conf_doc_get_object", arguments=arguments),
    )
    result = asyncio.run(handler(request))
    payload = result.root
    assert payload.isError is True
    text = payload.content[0].text
    assert "Object not found" in text
    assert '"error"' not in text


def test_mcp_connection_error_mentions_api_url() -> None:
    pytest.importorskip("mcp")
    from mcp.types import CallToolRequest, CallToolRequestParams

    from onec_conf_doc.mcp.server import create_mcp_server

    url = "http://127.0.0.1:1"
    client = ConfDocApiClient(url, timeout=2.0)
    try:
        server = create_mcp_server(client=client)
        handler = server._mcp_server.request_handlers[CallToolRequest]  # noqa: SLF001
        request = CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(name="conf_doc_health", arguments={}),
        )
        result = asyncio.run(handler(request))
    finally:
        client.close()
    payload = result.root
    assert payload.isError is True
    text = payload.content[0].text
    assert url in text
    assert "CONF_DOC_API_URL" in text
    assert "conf-doc serve" in text


def test_client_form_element_not_found(api_client: ConfDocApiClient) -> None:
    with pytest.raises(ConfDocApiError) as exc_info:
        api_client.get_form_element(
            "Catalog",
            "Номенклатура",
            "ФормаЭлемента",
            "НетТакогоЭлемента",
        )
    assert exc_info.value.status_code == 404
