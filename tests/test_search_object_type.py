"""Search object_type filter is applied before top_k truncation."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from onec_conf_doc.api.app import create_app
from onec_conf_doc.config import AppConfig
from onec_conf_doc.rag.search_ranking import object_type_matches

EXPORT = Path(__file__).parent / "fixtures" / "export_minimal"
FIRST = "ТестоваяКонфигурация"
SECOND = "ДругаяКонфигурация"
ENUM_NAME = "ВидыОпераций"
_MD_NS = "http://v8.1c.ru/8.3/MDClasses"
_V8_NS = "http://v8.1c.ru/8.1/data/core"
CATALOG_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f'<MetaDataObject xmlns="{_MD_NS}" xmlns:v8="{_V8_NS}" version="2.20">\n'
    '\t<Catalog uuid="{uuid}">\n'
    "\t\t<Properties>\n"
    "\t\t\t<Name>{name}</Name>\n"
    "\t\t\t<Synonym>\n"
    "\t\t\t\t<v8:item>\n"
    "\t\t\t\t\t<v8:lang>ru</v8:lang>\n"
    "\t\t\t\t\t<v8:content>{name}</v8:content>\n"
    "\t\t\t\t</v8:item>\n"
    "\t\t\t</Synonym>\n"
    "\t\t</Properties>\n"
    "\t</Catalog>\n"
    "</MetaDataObject>\n"
)


class StubEmbeddings:
    """Rank Enum chunks last so a small FAISS window misses them."""

    dimension = 2

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            if ENUM_NAME in text or "Виды операций" in text:
                vectors.append([0.0, 1.0])
            else:
                vectors.append([1.0, 0.0])
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


def _write_extra_catalogs(export_root: Path, count: int) -> None:
    catalogs = export_root / "Catalogs"
    catalogs.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        name = f"ДопСправочник{index:02d}"
        uuid = f"aaaaaaaa-aaaa-aaaa-aaaa-{index:012d}"
        (catalogs / f"{name}.xml").write_text(
            CATALOG_XML.format(uuid=uuid, name=name),
            encoding="utf-8",
        )


def _client_with_ranked_index(
    tmp_path: Path,
    *,
    extra_catalogs: int = 0,
    default: str | None = FIRST,
) -> TestClient:
    source = tmp_path / "export"
    shutil.copytree(EXPORT, source)
    if extra_catalogs:
        _write_extra_catalogs(source, extra_catalogs)
    config = AppConfig(source=source, output=tmp_path / "output", configuration=default)
    app = create_app(config)
    pipeline = app.state.pipeline
    pipeline._embedding_providers[FIRST] = StubEmbeddings()
    pipeline.index_export(source=source, show_progress=False)
    return TestClient(app)


def _search(client: TestClient, **payload: object) -> list[dict[str, object]]:
    body = {"query": "склад", "include_fields": False, **payload}
    response = client.post("/search", json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert isinstance(data, list)
    return data


def test_object_type_matches_is_case_insensitive() -> None:
    assert object_type_matches("Document", "document")
    assert object_type_matches("Enum", "ENUM")
    assert not object_type_matches("Catalog", "Document")


def test_small_top_k_returns_requested_type_when_others_rank_higher(tmp_path: Path) -> None:
    client = _client_with_ranked_index(tmp_path)

    unfiltered = _search(client, top_k=5, configuration=FIRST)
    assert unfiltered
    assert all(hit["object_type"] != "Enum" for hit in unfiltered)

    filtered = _search(client, top_k=1, object_type="Enum", configuration=FIRST)
    assert len(filtered) == 1
    assert filtered[0]["object_type"] == "Enum"
    assert filtered[0]["name"] == ENUM_NAME


def test_object_type_filter_is_case_insensitive_and_keeps_canonical_name(tmp_path: Path) -> None:
    client = _client_with_ranked_index(tmp_path)
    filtered = _search(client, top_k=1, object_type="enum", configuration=FIRST)
    assert len(filtered) == 1
    assert filtered[0]["object_type"] == "Enum"
    assert filtered[0]["name"] == ENUM_NAME


def test_search_expands_faiss_window_until_requested_type_is_found(tmp_path: Path) -> None:
    # 12 extra catalogs plus fixture objects produce more than top_k*8 high-ranked chunks.
    client = _client_with_ranked_index(tmp_path, extra_catalogs=12)
    filtered = _search(client, top_k=1, object_type="Enum", configuration=FIRST)
    assert len(filtered) == 1
    assert filtered[0]["object_type"] == "Enum"
    assert filtered[0]["name"] == ENUM_NAME


def test_lexical_exact_name_hits_respect_object_type(tmp_path: Path) -> None:
    client = _client_with_ranked_index(tmp_path)

    catalog_only = _search(
        client,
        query="Номенклатура",
        top_k=1,
        object_type="Catalog",
        configuration=FIRST,
    )
    assert len(catalog_only) == 1
    assert catalog_only[0]["object_type"] == "Catalog"
    assert catalog_only[0]["name"] == "Номенклатура"

    enum_hits = _search(
        client,
        query="Номенклатура",
        top_k=1,
        object_type="Enum",
        configuration=FIRST,
    )
    assert len(enum_hits) == 1
    assert enum_hits[0]["object_type"] == "Enum"
    assert enum_hits[0]["name"] == ENUM_NAME
    assert all(hit["name"] != "Номенклатура" for hit in enum_hits)


def test_object_type_search_keeps_request_configuration_isolation(tmp_path: Path) -> None:
    source = tmp_path / "export"
    shutil.copytree(EXPORT, source)
    config = AppConfig(source=source, output=tmp_path / "output", configuration=FIRST)
    app = create_app(config)
    pipeline = app.state.pipeline
    pipeline._embedding_providers.update({FIRST: StubEmbeddings(), SECOND: StubEmbeddings()})
    pipeline.index_export(source=source, show_progress=False)

    other = tmp_path / "other"
    shutil.copytree(EXPORT, other)
    xml = other / "Configuration.xml"
    xml.write_text(xml.read_text(encoding="utf-8").replace(FIRST, SECOND), encoding="utf-8")
    pipeline.index_export(source=other, show_progress=False)

    client = TestClient(app)
    second = _search(client, top_k=1, object_type="enum", configuration=SECOND)
    assert len(second) == 1
    assert second[0]["configuration_name"] == SECOND
    assert second[0]["object_type"] == "Enum"

    first = _search(client, top_k=1, object_type="Catalog", configuration=FIRST)
    assert len(first) == 1
    assert first[0]["configuration_name"] == FIRST
    assert first[0]["object_type"] == "Catalog"

    default_hits = _search(client, top_k=3)
    assert default_hits
    assert {hit["configuration_name"] for hit in default_hits} == {FIRST}
    assert app.state.pipeline is pipeline
    assert pipeline.config.configuration == FIRST
