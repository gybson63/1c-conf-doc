"""Request isolation for API clients sharing one pipeline."""

import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from onec_conf_doc.api.app import create_app
from onec_conf_doc.api.jobs import JobStatus, JobType, run_embed_job
from onec_conf_doc.config import AppConfig
from onec_conf_doc.rag.faiss_index import FaissIndex

EXPORT = Path(__file__).parent / "fixtures" / "export_minimal"
FIRST = "ТестоваяКонфигурация"
SECOND = "ДругаяКонфигурация"


class StubEmbeddings:
    dimension = 2

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


def _app_with_two_configs(tmp_path: Path, *, default: str | None = None) -> FastAPI:
    config = AppConfig(source=EXPORT, output=tmp_path / "output", configuration=default)
    app = create_app(config)
    pipeline = app.state.pipeline
    pipeline._embedding_providers.update({FIRST: StubEmbeddings(), SECOND: StubEmbeddings()})
    pipeline.index_export(show_progress=False)
    other = shutil.copytree(EXPORT, tmp_path / "other")
    xml = other / "Configuration.xml"
    xml.write_text(xml.read_text(encoding="utf-8").replace(FIRST, SECOND), encoding="utf-8")
    pipeline.index_export(source=other, show_progress=False)
    return app


def test_bad_name_does_not_change_single_configuration(tmp_path: Path) -> None:
    config = AppConfig(source=EXPORT, output=tmp_path / "output")
    client = TestClient(create_app(config))
    assert client.post("/reindex", json={"skip_embeddings": True}).status_code == 200
    assert client.get("/objects").json()[0]["configuration_name"] == FIRST

    bad = client.get("/objects", params={"configuration": "missing"})
    assert bad.status_code == 400
    assert "missing" in bad.json()["detail"]
    assert client.get("/objects").json()[0]["configuration_name"] == FIRST


def test_explicit_selection_preserves_server_default(tmp_path: Path) -> None:
    client = TestClient(_app_with_two_configs(tmp_path, default=FIRST))
    for name in (SECOND, FIRST, SECOND):
        response = client.get("/objects", params={"configuration": name})
        assert {obj["configuration_name"] for obj in response.json()} == {name}
        assert client.get("/objects").json()[0]["configuration_name"] == FIRST


def test_embed_job_preserves_server_default(tmp_path: Path) -> None:
    app = _app_with_two_configs(tmp_path, default=FIRST)
    store = app.state.jobs
    job = store.create(JobType.EMBED, configuration_name=SECOND, force=True)
    run_embed_job(store, job, app.state.pipeline, SECOND)
    assert job.status == JobStatus.COMPLETED
    assert TestClient(app).get("/objects").json()[0]["configuration_name"] == FIRST


def test_multiple_configurations_require_a_name_on_each_request(tmp_path: Path) -> None:
    client = TestClient(_app_with_two_configs(tmp_path))
    assert client.get("/objects").status_code == 400
    for name in (FIRST, SECOND):
        assert client.get("/objects", params={"configuration": name}).status_code == 200
        response = client.post("/search", json={"query": "example"})
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "Multiple configurations" in detail
        assert FIRST in detail and SECOND in detail


def test_parallel_searches_use_their_own_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(_app_with_two_configs(tmp_path))
    loaded = Barrier(2, timeout=10)
    load = FaissIndex.load

    def load_together(index: FaissIndex) -> bool:
        result = load(index)
        # Both indexes must be loaded before either request can search.
        loaded.wait()
        return result

    monkeypatch.setattr(FaissIndex, "load", load_together)

    def search(name: str) -> set[str]:
        response = client.post("/search", json={"query": "example", "configuration": name})
        assert response.status_code == 200
        return {hit["configuration_name"] for hit in response.json()}

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(search, (FIRST, SECOND))) == [{FIRST}, {SECOND}]
