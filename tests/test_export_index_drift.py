"""Issue #19: export, SQLite index, and FAISS vectors can diverge."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from onec_conf_doc.api.app import create_app
from onec_conf_doc.config import AppConfig
from onec_conf_doc.metadata.forms import BOUND_EXPORT_REQUIRED

FIXTURES = Path(__file__).parent / "fixtures" / "export_minimal"
CONFIG = "ТестоваяКонфигурация"


class StubEmbeddings:
    dimension = 2

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


def _copy_export(tmp_path: Path) -> Path:
    export = tmp_path / "export"
    shutil.copytree(FIXTURES, export)
    return export


def _client_for_export(tmp_path: Path, export: Path, *, embed: bool) -> TestClient:
    cfg = AppConfig(source=export, output=tmp_path / "output")
    api_app = create_app(cfg)
    api_app.state.pipeline._embedding_providers[CONFIG] = StubEmbeddings()
    client = TestClient(api_app)
    response = client.post("/reindex", json={"skip_embeddings": not embed})
    assert response.status_code == 200
    return client


def _touch_newer(path: Path) -> None:
    future = time.time() + 30
    os.utime(path, (future, future))


def test_renamed_export_folder_list_forms_returns_409(tmp_path: Path) -> None:
    export = _copy_export(tmp_path)
    client = _client_for_export(tmp_path, export, embed=False)
    params = {"configuration": CONFIG}

    listed_before = client.get("/objects/Catalog/Номенклатура/forms", params=params)
    assert listed_before.status_code == 200
    assert any(item["name"] == "ФормаЭлемента" for item in listed_before.json()["forms"])

    export.rename(tmp_path / "export-renamed")

    listed = client.get("/objects/Catalog/Номенклатура/forms", params=params)
    assert listed.status_code == 409
    assert listed.json()["detail"] == BOUND_EXPORT_REQUIRED
    assert listed.json().get("forms") != []

    card = client.get("/objects/Catalog/Номенклатура", params=params)
    assert card.status_code == 200
    card_body = card.json()
    assert card_body["attributes_count"] >= 1
    assert any(a["name"] == "Артикул" for a in card_body["attributes"])
    assert card_body["chunks"]
    assert "forms" not in card_body
    assert card_body["forms_unavailable"] is True

    overview = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента",
        params=params,
    )
    assert overview.status_code == 409
    assert overview.json()["detail"] == BOUND_EXPORT_REQUIRED


def test_edited_export_without_reindex_marks_fields_and_forms(tmp_path: Path) -> None:
    export = _copy_export(tmp_path)
    client = _client_for_export(tmp_path, export, embed=False)
    params = {"configuration": CONFIG}

    fields_before = client.get("/objects/Catalog/Номенклатура/fields", params=params)
    assert fields_before.status_code == 200
    assert fields_before.json()["export_newer_than_index"] is False
    assert any(row["name"] == "Артикул" for row in fields_before.json()["attributes"])

    catalog_xml = export / "Catalogs" / "Номенклатура.xml"
    form_xml = export / "Catalogs" / "Номенклатура" / "Forms" / "ФормаЭлемента" / "Ext" / "Form.xml"
    catalog_xml.write_text(
        catalog_xml.read_text(encoding="utf-8").replace("Артикул", "Причина"),
        encoding="utf-8",
    )
    form_xml.write_text(
        form_xml.read_text(encoding="utf-8").replace("Артикул", "Причина"),
        encoding="utf-8",
    )
    _touch_newer(catalog_xml)
    _touch_newer(form_xml)

    fields = client.get("/objects/Catalog/Номенклатура/fields", params=params)
    assert fields.status_code == 200
    fields_body = fields.json()
    assert any(row["name"] == "Артикул" for row in fields_body["attributes"])
    assert not any(row["name"] == "Причина" for row in fields_body["attributes"])
    assert fields_body["export_newer_than_index"] is True

    card = client.get("/objects/Catalog/Номенклатура", params=params)
    assert card.status_code == 200
    assert card.json()["export_newer_than_index"] is True

    elements = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента/elements",
        params=params,
    )
    assert elements.status_code == 200
    element_names = {row["name"] for row in elements.json()["elements"]}
    assert "Причина" in element_names
    assert elements.json()["export_newer_than_index"] is True

    overview = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента",
        params=params,
    )
    assert overview.status_code == 200
    assert overview.json()["export_newer_than_index"] is True


def test_skip_embeddings_after_metadata_change_marks_status_stale(tmp_path: Path) -> None:
    export = _copy_export(tmp_path)
    client = _client_for_export(tmp_path, export, embed=True)
    params = {"configuration": CONFIG}

    configs = client.get("/configurations").json()
    assert configs[0]["embedding_status"] == "ok"
    assert configs[0]["chunks_missing_vectors"] == 0

    catalog_xml = export / "Catalogs" / "Номенклатура.xml"
    catalog_xml.write_text(
        catalog_xml.read_text(encoding="utf-8").replace(
            "Справочник товаров",
            "Справочник товаров (обновлено)",
        ),
        encoding="utf-8",
    )
    reindex = client.post("/reindex", json={"skip_embeddings": True})
    assert reindex.status_code == 200

    configs_after = client.get("/configurations").json()
    assert configs_after[0]["embedding_status"] == "stale"
    assert configs_after[0]["chunks_missing_vectors"] > 0

    detail = client.get("/objects/Catalog/Номенклатура", params=params)
    assert detail.status_code == 200
    assert detail.json()["chunks"]
    assert all(chunk["vector_id"] is None for chunk in detail.json()["chunks"])


def test_role_chunks_without_vectors_keep_embedding_status_ok(tmp_path: Path) -> None:
    export = _copy_export(tmp_path)
    cfg = AppConfig(source=export, output=tmp_path / "output")
    api_app = create_app(cfg)
    api_app.state.pipeline._embedding_providers[CONFIG] = StubEmbeddings()
    client = TestClient(api_app)
    assert client.post("/reindex", json={"skip_embeddings": False}).status_code == 200

    pipeline = api_app.state.pipeline
    config_id = pipeline.active_configuration.id
    with pipeline.indexer.connect() as conn:
        role_vector_ids = conn.execute(
            """
            SELECT c.vector_id
            FROM chunks c
            JOIN metadata_objects o ON o.id = c.object_id
            WHERE o.config_id = ? AND o.object_type = 'Role'
            """,
            (config_id,),
        ).fetchall()
    assert role_vector_ids
    assert all(row[0] is None for row in role_vector_ids)

    configs = client.get("/configurations").json()
    assert configs[0]["embedding_status"] == "ok"
    assert configs[0]["chunks_missing_vectors"] == 0
