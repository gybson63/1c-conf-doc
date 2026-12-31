"""Issue #22: empty/truncated answers and ignored unknown parameters."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tests.test_mcp import _testclient_to_httpx

from onec_conf_doc.api.app import create_app
from onec_conf_doc.config import AppConfig
from onec_conf_doc.parser.form_parser import parse_form
from onec_conf_doc.parser.type_registry import (
    SUPPORTED_OBJECT_TYPES,
    ObjectTypeFilterError,
    resolve_object_type,
)

FIXTURES = Path(__file__).parent / "fixtures" / "export_minimal"
FORM_XML = FIXTURES / "Catalogs" / "Номенклатура" / "Forms" / "ФормаЭлемента" / "Ext" / "Form.xml"
CONFIG = "ТестоваяКонфигурация"


class StubEmbeddings:
    dimension = 2

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


def _indexed_client(tmp_path: Path) -> tuple[TestClient, object]:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    api_app = create_app(cfg)
    api_app.state.pipeline._embedding_providers[CONFIG] = StubEmbeddings()
    client = TestClient(api_app)
    assert client.post("/reindex", json={"skip_embeddings": True}).status_code == 200
    return client, api_app.state.pipeline


def test_resolve_object_type_is_case_insensitive() -> None:
    assert resolve_object_type("document") == "Document"
    assert resolve_object_type("ENUM") == "Enum"


def test_unknown_and_unsupported_object_types_are_rejected() -> None:
    with pytest.raises(ObjectTypeFilterError, match="Unknown object type") as unknown:
        resolve_object_type("НетТакогоВида")
    assert "Catalog" in str(unknown.value)
    assert "Document" in str(unknown.value)

    with pytest.raises(ObjectTypeFilterError, match="not supported") as unsupported:
        resolve_object_type("EventSubscription")
    assert "EventSubscription" in str(unsupported.value)
    assert "does not read" in str(unsupported.value)


def test_list_objects_unknown_type_returns_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects",
        params={"object_type": "НетТакогоВида", "configuration": CONFIG},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Unknown object type" in detail
    assert "НетТакогоВида" in detail
    for name in sorted(SUPPORTED_OBJECT_TYPES):
        assert name in detail


def test_list_objects_unsupported_type_returns_400_not_empty_list(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects",
        params={"object_type": "EventSubscription", "configuration": CONFIG},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "not supported" in detail
    assert "EventSubscription" in detail
    assert response.json() != []


def test_list_objects_type_filter_is_case_insensitive(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects",
        params={"object_type": "catalog", "configuration": CONFIG},
    )
    assert response.status_code == 200
    data = response.json()
    assert data
    assert all(item["object_type"] == "Catalog" for item in data)


def test_search_unknown_and_unsupported_object_type_return_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    unknown = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "object_type": "НетТакогоВида",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert unknown.status_code == 400
    assert "Unknown object type" in unknown.json()["detail"]

    unsupported = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "object_type": "eventsubscription",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert unsupported.status_code == 400
    assert "not supported" in unsupported.json()["detail"]


def test_path_unknown_object_type_returns_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects/НетТакогоВида/Номенклатура",
        params={"configuration": CONFIG},
    )
    assert response.status_code == 400
    assert "Unknown object type" in response.json()["detail"]


def test_empty_string_filters_are_ignored(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    unfiltered = client.get("/objects", params={"configuration": CONFIG, "limit": 500})
    empty_filters = client.get(
        "/objects",
        params={"configuration": CONFIG, "object_type": "", "q": "", "limit": 500},
    )
    assert unfiltered.status_code == 200
    assert empty_filters.status_code == 200
    assert empty_filters.json() == unfiltered.json()

    omitted = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента/elements",
        params={"configuration": CONFIG},
    )
    empty_kind = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента/elements",
        params={"configuration": CONFIG, "kind": "", "q": "", "parent": ""},
    )
    assert omitted.status_code == 200
    assert empty_kind.status_code == 200
    assert empty_kind.json()["elements"]
    assert empty_kind.json()["elements"] == omitted.json()["elements"]

    search_empty_type = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "object_type": "",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert search_empty_type.status_code == 200
    assert search_empty_type.json()


def test_form_parser_empty_kind_is_not_a_filter() -> None:
    index = parse_form(FORM_XML)
    all_elements = index.list_elements()
    empty_kind = index.list_elements(kind="", q="", parent="")
    assert empty_kind == all_elements
    assert empty_kind


def test_unknown_query_parameter_returns_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects",
        params={"object_typ": "Document", "configuration": CONFIG},
    )
    assert response.status_code == 400
    assert "object_typ" in response.json()["detail"]
    assert "Unknown query parameter" in response.json()["detail"]


def test_unknown_json_body_field_returns_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "object_typ": "Document",
            "configuration": CONFIG,
        },
    )
    assert response.status_code == 400
    assert "object_typ" in response.json()["detail"]
    assert "Unknown parameter" in response.json()["detail"]


def test_roles_missing_object_returns_404(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    missing = client.get(
        "/roles/by-object",
        params={"object": "НетТакого", "configuration": CONFIG},
    )
    assert missing.status_code == 404
    assert "НетТакого" in missing.json()["detail"]

    no_rights = client.get(
        "/roles/by-object",
        params={"object": "Номенклатура", "rights": "Insert", "configuration": CONFIG},
    )
    assert no_rights.status_code == 200
    assert no_rights.json() == []


def test_search_without_vectors_explains_missing_index(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    missing = client.post(
        "/search",
        json={
            "query": "как оформить продажу товаров",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert missing.status_code == 503
    detail = missing.json()["detail"]
    assert "vectors are missing" in detail
    assert "conf-doc index without --skip-embeddings" in detail
    assert "embed" in detail

    exact = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert exact.status_code == 200
    hits = exact.json()
    assert hits
    assert hits[0]["name"] == "Номенклатура"


def test_truncated_lists_keep_array_body_and_set_headers(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    listed = client.get("/objects", params={"configuration": CONFIG, "limit": 1})
    assert listed.status_code == 200
    body = listed.json()
    assert isinstance(body, list)
    assert len(body) == 1
    assert listed.headers["X-Result-Limit"] == "1"
    assert listed.headers["X-Result-Truncated"] == "true"

    full = client.get("/objects", params={"configuration": CONFIG, "limit": 500})
    assert full.status_code == 200
    assert isinstance(full.json(), list)
    assert len(full.json()) > 1
    assert full.headers["X-Result-Limit"] == "500"
    assert full.headers["X-Result-Truncated"] == "false"

    default_list = client.get("/objects", params={"configuration": CONFIG})
    assert default_list.headers["X-Result-Limit"] == "50"

    roles = client.get(
        "/roles/by-object",
        params={"object": "Номенклатура", "configuration": CONFIG, "limit": 1},
    )
    assert roles.status_code == 200
    assert isinstance(roles.json(), list)
    assert roles.headers["X-Result-Limit"] == "1"


def test_mcp_schemas_forbid_extra_args_and_describe_parameters() -> None:
    pytest.importorskip("mcp")
    from onec_conf_doc.mcp.client import ConfDocApiClient
    from onec_conf_doc.mcp.server import create_mcp_server

    server = create_mcp_server(client=ConfDocApiClient("http://example.test"))
    tools = {tool.name: tool for tool in server._tool_manager.list_tools()}  # noqa: SLF001
    listed = tools["conf_doc_list_objects"].parameters
    assert listed.get("additionalProperties") is False
    assert "description" in listed["properties"]["limit"]
    assert "50" in listed["properties"]["limit"]["description"]
    assert "description" in listed["properties"]["object_type"]

    search = tools["conf_doc_search"].parameters
    assert search.get("additionalProperties") is False
    assert "description" in search["properties"]["query"]

    elements = tools["conf_doc_list_form_elements"].parameters
    assert elements.get("additionalProperties") is False
    assert "Пустая строка" in elements["properties"]["kind"]["description"]


def test_mcp_unknown_tool_argument_sets_is_error() -> None:
    pytest.importorskip("mcp")
    from mcp.types import CallToolRequest, CallToolRequestParams

    from onec_conf_doc.mcp.client import ConfDocApiClient
    from onec_conf_doc.mcp.server import create_mcp_server

    server = create_mcp_server(client=ConfDocApiClient("http://example.test"))
    handler = server._mcp_server.request_handlers[CallToolRequest]  # noqa: SLF001
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(
            name="conf_doc_list_objects",
            arguments={"object_typ": "Document"},
        ),
    )
    result = asyncio.run(handler(request))
    payload = result.root
    assert payload.isError is True
    text = payload.content[0].text
    assert "object_typ" in text


def test_mcp_list_objects_unknown_type_is_error(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from mcp.types import CallToolRequest, CallToolRequestParams

    from onec_conf_doc.mcp.client import ConfDocApiClient
    from onec_conf_doc.mcp.server import create_mcp_server

    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    api_app = create_app(cfg)
    test_client = TestClient(api_app)
    test_client.post("/reindex", json={"skip_embeddings": True})
    transport = httpx.MockTransport(lambda req: _testclient_to_httpx(test_client, req))
    http = httpx.Client(transport=transport, base_url="http://testserver")
    client = ConfDocApiClient("http://testserver", default_configuration=CONFIG)
    client._client = http
    try:
        server = create_mcp_server(client=client)
        handler = server._mcp_server.request_handlers[CallToolRequest]  # noqa: SLF001
        request = CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(
                name="conf_doc_list_objects",
                arguments={"object_type": "EventSubscription"},
            ),
        )
        result = asyncio.run(handler(request))
    finally:
        http.close()
    payload = result.root
    assert payload.isError is True
    text = payload.content[0].text
    assert "not supported" in text
    assert "EventSubscription" in text
