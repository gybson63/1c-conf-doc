from pathlib import Path

from fastapi.testclient import TestClient

from onec_conf_doc.api.app import create_app
from onec_conf_doc.config import AppConfig
from onec_conf_doc.metadata.forms import BOUND_EXPORT_REQUIRED

FIXTURES = Path(__file__).parent / "fixtures" / "export_minimal"
CONFIG = "ТестоваяКонфигурация"
CATALOG_TABULAR_SECTION = "ДополнительныеРеквизиты"


def _api_client(tmp_path: Path) -> TestClient:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    client = TestClient(create_app(cfg))
    client.post("/reindex", json={"skip_embeddings": True})
    return client


def test_api_health_and_objects(tmp_path) -> None:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    app = create_app(cfg)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    health_body = health.json()
    assert health_body["status"] == "ok"
    assert "version" in health_body
    assert health_body["database"] == "ok"
    assert health_body["configurations_count"] == 0

    reindex = client.post("/reindex", json={"skip_embeddings": True})
    assert reindex.status_code == 200

    reindex_force = client.post("/reindex", json={"skip_embeddings": True, "force": True})
    assert reindex_force.status_code == 200
    assert reindex_force.json()["chunks_rebuilt"] == 15
    assert reindex.json()["configuration_name"] == "ТестоваяКонфигурация"
    assert reindex.json()["objects_total"] == 15

    objects = client.get(
        "/objects",
        params={"object_type": "Catalog", "configuration": "ТестоваяКонфигурация"},
    )
    assert objects.status_code == 200
    data = objects.json()
    assert len(data) == 1
    assert data[0]["name"] == "Номенклатура"

    detail = client.get(
        "/objects/Catalog/Номенклатура",
        params={"configuration": "ТестоваяКонфигурация"},
    )
    assert detail.status_code == 200
    body = detail.json()
    assert body["object"]["name"] == "Номенклатура"
    assert body["attributes_count"] >= 1
    assert len(body["chunks"]) >= 1

    chunk = client.get(
        "/objects/Catalog/Номенклатура/chunks/0",
        params={"configuration": "ТестоваяКонфигурация"},
    )
    assert chunk.status_code == 200
    assert "text" in chunk.json()
    assert chunk.json()["chunk_index"] == 0

    search = client.post(
        "/search",
        json={
            "query": "номенклатура",
            "configuration": "ТестоваяКонфигурация",
            "top_k": 3,
        },
    )
    assert search.status_code == 200
    results = search.json()
    assert len(results) >= 1
    top = results[0]
    assert top["name"] == "Номенклатура"
    assert "odata_fields" in top
    assert top["odata_fields"]["entity_type"] == "Catalog_Номенклатура"
    assert any(f["name"] == "Артикул" for f in top["odata_fields"]["fields"])
    assert len(top["odata_fields"]["tabular_sections"]) == 1
    if len(results) >= 2:
        assert "odata_fields" not in results[1]

    search_no_fields = client.post(
        "/search",
        json={
            "query": "номенклатура",
            "configuration": "ТестоваяКонфигурация",
            "top_k": 3,
            "include_fields": False,
        },
    )
    assert search_no_fields.status_code == 200
    assert "odata_fields" not in search_no_fields.json()[0]

    reindex_source = client.post(
        "/reindex",
        json={"source": str(FIXTURES), "skip_embeddings": True},
    )
    assert reindex_source.status_code == 200
    assert reindex_source.json()["configuration_name"] == "ТестоваяКонфигурация"


def test_delete_configuration_rejects_path_traversal(tmp_path) -> None:
    output = tmp_path / "output"
    (output / "db").mkdir(parents=True)
    (output / "docs").mkdir()
    sentinel = output / "keep-me.txt"
    sentinel.write_text("keep", encoding="utf-8")
    docs_page = output / "docs" / "page.md"
    docs_page.write_text("docs", encoding="utf-8")
    cfg = AppConfig(source=FIXTURES, output=output)
    client = TestClient(create_app(cfg))

    parent = client.delete("/configurations/%2e%2e")
    current = client.delete("/configurations/%2e")
    assert parent.status_code == 400
    assert current.status_code == 400
    assert sentinel.is_file()
    assert (output / "db").is_dir()
    assert docs_page.is_file()


def test_api_rejects_untrusted_host_and_foreign_origin(tmp_path) -> None:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    client = TestClient(create_app(cfg))

    bad_host = client.get("/health", headers={"host": "evil.example"})
    assert bad_host.status_code == 400

    foreign_origin = client.post(
        "/reindex",
        json={"skip_embeddings": True},
        headers={"Origin": "http://evil.example"},
    )
    assert foreign_origin.status_code == 403

    same_origin = client.post(
        "/reindex",
        json={"skip_embeddings": True},
        headers={"Origin": "http://testserver"},
    )
    assert same_origin.status_code == 200

    import_foreign = client.post(
        f"/configurations/{CONFIG}/import",
        files={"file": ("export.zip", b"not-a-zip", "application/zip")},
        headers={"Origin": "http://evil.example"},
    )
    assert import_foreign.status_code == 403


def test_delete_configuration(tmp_path) -> None:
    output = tmp_path / "output"
    cfg = AppConfig(source=FIXTURES, output=output)
    app = create_app(cfg)
    client = TestClient(app)

    client.post("/reindex", json={"skip_embeddings": True})
    config_name = "ТестоваяКонфигурация"
    configs_before = client.get("/configurations").json()
    assert len(configs_before) == 1
    objects_count = configs_before[0]["objects_count"]
    assert (output / "docs" / config_name).is_dir()

    deleted = client.delete(f"/configurations/{config_name}")
    assert deleted.status_code == 200
    body = deleted.json()
    assert body["name"] == config_name
    assert body["objects_count"] == objects_count
    assert body["docs_removed"] is True
    assert client.get("/configurations").json() == []
    assert not (output / "docs" / config_name).exists()

    logs = client.get("/logs", params={"tail": 50}).json()
    messages = " ".join(r["message"] for r in logs["records"])
    assert config_name in messages
    assert "удалена" in messages.lower()

    missing = client.delete(f"/configurations/{config_name}")
    assert missing.status_code == 404


def test_delete_configuration_async(tmp_path) -> None:
    output = tmp_path / "output"
    cfg = AppConfig(source=FIXTURES, output=output)
    app = create_app(cfg)
    client = TestClient(app)

    client.post("/reindex", json={"skip_embeddings": True})
    config_name = "ТестоваяКонфигурация"

    started = client.delete(f"/configurations/{config_name}?async_job=true")
    assert started.status_code == 200
    job_id = started.json()["job_id"]

    import time

    job = started.json()
    for _ in range(100):
        job = client.get(f"/configurations/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)

    assert job["status"] == "completed"
    assert job["configuration_name"] == config_name
    assert client.get("/configurations").json() == []
    assert any("SQLite" in line for line in job["logs"])


def test_configurations_jobs_route_not_configuration_slot(tmp_path) -> None:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    client = TestClient(create_app(cfg))

    jobs = client.get("/configurations/jobs?limit=10")
    assert jobs.status_code == 200
    assert jobs.json() == []

    ghost = client.get("/configurations/jobs")
    assert ghost.status_code == 200
    assert isinstance(ghost.json(), list)

    configs = client.get("/configurations").json()
    assert not any(c["name"] == "jobs" for c in configs)
    assert not (tmp_path / "output" / "exports" / "jobs").exists()


def test_api_object_structure_and_fields(tmp_path) -> None:
    client = _api_client(tmp_path)
    params = {"configuration": CONFIG}

    detail = client.get("/objects/Catalog/Номенклатура", params=params)
    assert detail.status_code == 200
    body = detail.json()
    assert any(a["name"] == "Артикул" for a in body["attributes"])
    assert body["dimensions"] == []
    assert body["resources"] == []
    assert any(f["name"] == "ФормаЭлемента" for f in body["forms"])

    fields = client.get("/objects/Catalog/Номенклатура/fields", params=params)
    assert fields.status_code == 200
    fields_body = fields.json()
    assert fields_body["object_type"] == "Catalog"
    assert fields_body["name"] == "Номенклатура"
    assert any(a["name"] == "Артикул" for a in fields_body["attributes"])
    section_names = [s["name"] for s in fields_body["tabular_sections"]]
    assert CATALOG_TABULAR_SECTION in section_names

    reg_fields = client.get(
        "/objects/InformationRegister/КадроваяИсторияСотрудников/fields",
        params=params,
    )
    assert reg_fields.status_code == 200
    reg_body = reg_fields.json()
    assert any(r["name"] == "КоличествоСтавок" for r in reg_body["resources"])
    dim_names = {d["name"] for d in reg_body["dimensions"]}
    assert "Сотрудник" in dim_names
    assert len(dim_names) >= 5

    resource = client.get(
        "/objects/InformationRegister/КадроваяИсторияСотрудников/fields/КоличествоСтавок",
        params=params,
    )
    assert resource.status_code == 200
    assert resource.json()["kind"] == "resource"
    assert resource.json()["name"] == "КоличествоСтавок"

    missing_field = client.get(
        "/objects/Catalog/Номенклатура/fields/НетТакого",
        params=params,
    )
    assert missing_field.status_code == 404

    section = client.get(
        f"/objects/Catalog/Номенклатура/tabular-sections/{CATALOG_TABULAR_SECTION}",
        params=params,
    )
    assert section.status_code == 200
    assert section.json()["name"] == CATALOG_TABULAR_SECTION
    assert any(a["name"] == "Значение" for a in section.json()["attributes"])

    unknown_section = client.get(
        "/objects/Catalog/Номенклатура/tabular-sections/НетТакойТЧ",
        params=params,
    )
    assert unknown_section.status_code == 404

    unknown_object = client.get("/objects/Catalog/НетТакого/fields", params=params)
    assert unknown_object.status_code == 404

    subsystems = client.get(
        "/objects",
        params={"object_type": "Subsystem", "configuration": CONFIG, "limit": 20},
    )
    assert subsystems.status_code == 200
    subsystem_names = {row["name"] for row in subsystems.json()}
    assert subsystem_names == {"Продажи", "Розница", "Продажи/Розница"}

    nested = client.get("/objects/Subsystem/Продажи/Розница", params=params)
    assert nested.status_code == 200
    assert nested.json()["object"]["name"] == "Продажи/Розница"
    nested_fields = client.get("/objects/Subsystem/Продажи/Розница/fields", params=params)
    assert nested_fields.status_code == 200
    nested_chunk = client.get("/objects/Subsystem/Продажи/Розница/chunks/0", params=params)
    assert nested_chunk.status_code == 200

    task_fields = client.get("/objects/Task/ЗадачаИсполнителя/fields", params=params)
    assert task_fields.status_code == 200
    task_attr_names = [row["name"] for row in task_fields.json()["attributes"]]
    assert task_attr_names == ["Важность", "Исполнитель"]

    journal_fields = client.get("/objects/DocumentJournal/ЖурналПродаж/fields", params=params)
    assert journal_fields.status_code == 200
    assert [row["name"] for row in journal_fields.json()["attributes"]] == ["Сумма"]

    constant_chunk = client.get(
        "/objects/Constant/ОсновнойСклад/chunks/0",
        params=params,
    )
    assert constant_chunk.status_code == 200
    assert "**Тип значения:** CatalogRef.Склады" in constant_chunk.json()["text"]


def test_api_forms_drilldown(tmp_path) -> None:
    client = _api_client(tmp_path)
    params = {"configuration": CONFIG}
    base = "/objects/Catalog/Номенклатура/forms"

    listed = client.get(base, params=params)
    assert listed.status_code == 200
    form_names = [f["name"] for f in listed.json()["forms"]]
    assert "ФормаЭлемента" in form_names

    overview = client.get(f"{base}/ФормаЭлемента", params=params)
    assert overview.status_code == 200
    ov = overview.json()
    assert ov["form_name"] == "ФормаЭлемента"
    table = next(t for t in ov["tables"] if t["name"] == "ОстаткиТоваров")
    assert table["visible"] is False
    assert table["column_count"] >= 2
    assert any(h["name"] == "ОстаткиТоваров" for h in ov["hidden_elements"])
    assert any(a["name"] == "ОстаткиТоваров" for a in ov["attributes"])
    assert any(c["name"] == "ПоказатьОстатки" for c in ov["commands"])
    assert "elements" not in ov
    for tbl in ov["tables"]:
        assert "children" not in tbl

    hidden = client.get(
        f"{base}/ФормаЭлемента/elements",
        params={**params, "visible": "false"},
    )
    assert hidden.status_code == 200
    hidden_names = {e["name"] for e in hidden.json()["elements"]}
    assert "ОстаткиТоваров" in hidden_names

    tables_only = client.get(
        f"{base}/ФормаЭлемента/elements",
        params={**params, "kind": "Table"},
    )
    assert tables_only.status_code == 200
    kinds = {e["kind"] for e in tables_only.json()["elements"]}
    assert kinds == {"Table"}

    element = client.get(f"{base}/ФормаЭлемента/elements/Артикул", params=params)
    assert element.status_code == 200
    card = element.json()
    assert card["name"] == "Артикул"
    assert card["kind"] == "InputField"
    assert card["data_path"] == "Объект.Артикул"
    assert card["visible"] is True

    missing_element = client.get(
        f"{base}/ФормаЭлемента/elements/НетТакогоЭлемента",
        params=params,
    )
    assert missing_element.status_code == 404

    form_table = client.get(
        f"{base}/ФормаЭлемента/tables/ОстаткиТоваров",
        params=params,
    )
    assert form_table.status_code == 200
    col_names = {c["name"] for c in form_table.json()["columns"]}
    assert "ОстаткиТоваровСклад" in col_names
    assert "ОстаткиТоваровКоличество" in col_names

    form_attr = client.get(
        f"{base}/ФормаЭлемента/attributes/ОстаткиТоваров",
        params=params,
    )
    assert form_attr.status_code == 200
    assert form_attr.json()["name"] == "ОстаткиТоваров"
    attr_cols = {c["name"] for c in form_attr.json()["columns"]}
    assert "Склад" in attr_cols
    assert "Количество" in attr_cols

    unknown_form = client.get(f"{base}/НетТакойФормы", params=params)
    assert unknown_form.status_code == 404

    unknown_obj_forms = client.get("/objects/Catalog/НетТакого/forms", params=params)
    assert unknown_obj_forms.status_code == 404

    missing_table = client.get(f"{base}/ФормаЭлемента/tables/НетТакойТаблицы", params=params)
    assert missing_table.status_code == 404

    missing_attr = client.get(
        f"{base}/ФормаЭлемента/attributes/НетТакогоРеквизита",
        params=params,
    )
    assert missing_attr.status_code == 404

    traversal = client.get(f"{base}/%2E%2E", params=params)
    assert traversal.status_code == 400


def test_api_form_export_missing_returns_409(tmp_path) -> None:
    cfg = AppConfig(source=FIXTURES, output=tmp_path / "output")
    app = create_app(cfg)
    client = TestClient(app)
    client.post("/reindex", json={"skip_embeddings": True})
    pipeline = app.state.pipeline
    stored = pipeline.active_configuration
    pipeline.indexer.update_export_path(stored.id, str(tmp_path / "missing-export"))

    listed = client.get(
        "/objects/Catalog/Номенклатура/forms",
        params={"configuration": CONFIG},
    )
    assert listed.status_code == 409
    assert listed.json()["detail"] == BOUND_EXPORT_REQUIRED
    assert listed.json().get("forms") != []

    card = client.get(
        "/objects/Catalog/Номенклатура",
        params={"configuration": CONFIG},
    )
    assert card.status_code == 200
    card_body = card.json()
    assert card_body["attributes_count"] >= 1
    assert any(a["name"] == "Артикул" for a in card_body["attributes"])
    assert "forms" not in card_body
    assert card_body["forms_unavailable"] is True

    overview = client.get(
        "/objects/Catalog/Номенклатура/forms/ФормаЭлемента",
        params={"configuration": CONFIG},
    )
    assert overview.status_code == 409
    assert overview.json()["detail"] == BOUND_EXPORT_REQUIRED
