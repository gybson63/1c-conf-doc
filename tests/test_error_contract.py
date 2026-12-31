"""HTTP error contract: configuration, embeddings, missing objects, corrupt DB."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from onec_conf_doc.api.app import create_app
from onec_conf_doc.cli import app
from onec_conf_doc.config import AppConfig, save_config
from onec_conf_doc.rag.pipeline import Pipeline
from onec_conf_doc.storage.sqlite import MetadataDatabaseError

FIXTURES = Path(__file__).parent / "fixtures" / "export_minimal"
CONFIG = "ТестоваяКонфигурация"
OTHER = "ДругаяКонфигурация"
runner = CliRunner()


def _indexed_client(tmp_path: Path) -> tuple[TestClient, Pipeline]:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    api_app = create_app(cfg)
    client = TestClient(api_app)
    assert client.post("/reindex", json={"skip_embeddings": True}).status_code == 200
    return client, api_app.state.pipeline


def test_empty_database_returns_400(tmp_path: Path) -> None:
    cfg = AppConfig(source=tmp_path / "export", output=tmp_path / "output")
    client = TestClient(create_app(cfg))

    listed = client.get("/objects")
    assert listed.status_code == 400
    assert listed.json()["detail"] == "No configurations indexed. Run conf-doc index first."

    searched = client.post("/search", json={"query": "Номенклатура"})
    assert searched.status_code == 400
    assert searched.json()["detail"] == "No configurations indexed. Run conf-doc index first."


def test_unknown_configuration_returns_400(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)

    listed = client.get("/objects", params={"configuration": "НетТакой"})
    assert listed.status_code == 400
    detail = listed.json()["detail"]
    assert "Configuration 'НетТакой' not found in database." in detail
    assert CONFIG in detail

    searched = client.post(
        "/search",
        json={"query": "Номенклатура", "configuration": "НетТакой"},
    )
    assert searched.status_code == 400
    assert "НетТакой" in searched.json()["detail"]


def test_missing_object_returns_404(tmp_path: Path) -> None:
    client, _pipeline = _indexed_client(tmp_path)
    response = client.get(
        "/objects/Catalog/НетТакого",
        params={"configuration": CONFIG},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == f"Object not found: {CONFIG} / Catalog.НетТакого"


def test_embedding_failure_returns_503_or_lexical_exact_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, pipeline = _indexed_client(tmp_path)

    def boom(_configuration_name: str) -> None:
        raise RuntimeError("model files missing")

    monkeypatch.setattr(pipeline, "embedding_provider_for", boom)

    unavailable = client.post(
        "/search",
        json={
            "query": "как оформить продажу товаров",
            "configuration": CONFIG,
            "include_fields": False,
        },
    )
    assert unavailable.status_code == 503
    detail = unavailable.json()["detail"]
    assert "Embedding model is unavailable" in detail
    assert "model files missing" in detail

    exact = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "configuration": CONFIG,
            "object_type": "Catalog",
            "include_fields": False,
        },
    )
    assert exact.status_code == 200
    hits = exact.json()
    assert len(hits) == 1
    assert hits[0]["name"] == "Номенклатура"
    assert hits[0]["object_type"] == "Catalog"
    assert hits[0]["configuration_name"] == CONFIG

    wrong_type = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "configuration": CONFIG,
            "object_type": "Document",
            "include_fields": False,
        },
    )
    assert wrong_type.status_code == 503


def test_lexical_fallback_keeps_request_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "export"
    shutil.copytree(FIXTURES, source)
    cfg = AppConfig(source=source, output=tmp_path / "output", configuration=CONFIG)
    api_app = create_app(cfg)
    pipeline = api_app.state.pipeline
    pipeline.index_export(source=source, skip_embeddings=True, show_progress=False)

    other = tmp_path / "other"
    shutil.copytree(FIXTURES, other)
    xml = other / "Configuration.xml"
    xml.write_text(xml.read_text(encoding="utf-8").replace(CONFIG, OTHER), encoding="utf-8")
    pipeline.index_export(source=other, skip_embeddings=True, show_progress=False)

    def boom(_configuration_name: str) -> None:
        raise RuntimeError("embeddings offline")

    monkeypatch.setattr(pipeline, "embedding_provider_for", boom)
    client = TestClient(api_app)

    second = client.post(
        "/search",
        json={
            "query": "Номенклатура",
            "configuration": OTHER,
            "object_type": "catalog",
            "include_fields": False,
        },
    )
    assert second.status_code == 200
    hits = second.json()
    assert hits
    assert {hit["configuration_name"] for hit in hits} == {OTHER}
    assert hits[0]["object_type"] == "Catalog"


def test_corrupt_database_fails_startup_with_path(tmp_path: Path) -> None:
    output = tmp_path / "output"
    db_path = output / "db" / "metadata.db"
    db_path.parent.mkdir(parents=True)
    db_path.write_bytes(b"this is not a sqlite database")
    cfg = AppConfig(source=tmp_path / "export", output=output)

    with pytest.raises(MetadataDatabaseError, match="metadata.db") as exc_info:
        create_app(cfg)
    assert str(db_path) in str(exc_info.value)

    config_path = tmp_path / "config.yaml"
    save_config(cfg, config_path)
    result = runner.invoke(app, ["serve", "--config", str(config_path)])
    assert result.exit_code != 0
    combined = f"{result.stdout}\n{result.stderr}\n{result.output}"
    assert "metadata.db" in combined
    assert "Не удалось открыть файл базы данных" in combined
