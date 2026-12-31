"""MCP stdio server exposing conf-doc HTTP API as tools."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from onec_conf_doc.mcp.client import ConfDocApiClient, ConfDocApiError

JsonText = str


def _dump(data: Any) -> JsonText:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _error_message(exc: Exception) -> JsonText:
    if isinstance(exc, ConfDocApiError):
        payload: dict[str, Any] = {"error": str(exc)}
        if exc.status_code is not None:
            payload["status_code"] = exc.status_code
        return _dump(payload)
    return _dump({"error": str(exc)})


def create_mcp_server(client: ConfDocApiClient | None = None) -> Any:
    """Build FastMCP server with conf-doc tools."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(
        "1c-conf-doc",
        instructions=(
            "Семантический поиск и детали метаданных конфигурации 1С через conf-doc API. "
            "Workflow: list_configurations → search → get_object → list_forms → "
            "get_form → get_form_table / get_form_element. "
            "Для реквизитов, измерений и ресурсов регистров: get_object_fields. "
            "Полный текст чанка: get_object_chunk. "
            "Для ролей и прав: search_roles_by_object (точный поиск по объекту), "
            "не векторный search. "
            "По умолчанию search обрезает text до 800 символов; "
            "используй full=true для полного текста. "
            "Top-1 результата search содержит odata_fields с реквизитами объекта."
        ),
    )

    @contextmanager
    def _client() -> Iterator[ConfDocApiClient]:
        owned = client is None
        api = client or ConfDocApiClient()
        try:
            yield api
        finally:
            if owned:
                api.close()

    @mcp.tool()
    def conf_doc_health() -> JsonText:
        """Проверить доступность conf-doc API."""
        try:
            with _client() as api:
                return _dump(api.health())
        except Exception as exc:  # noqa: BLE001 — return error text to the agent
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_list_configurations() -> JsonText:
        """Список проиндексированных конфигураций 1С на сервере."""
        try:
            with _client() as api:
                return _dump(api.list_configurations())
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_search(
        query: str,
        top_k: int = 5,
        full: bool = False,
        include_fields: bool = True,
        object_type: str | None = None,
        configuration: str | None = None,
    ) -> JsonText:
        """Семантический поиск по документации конфигурации 1С (FAISS + ранжирование).

        Args:
            query: Поисковый запрос на естественном языке.
            top_k: Число результатов (1–50).
            full: True — полный текст чанка; False — превью до 800 символов.
            include_fields: True — для top-1 добавить odata_fields (JSON реквизитов из SQLite).
            object_type: Фильтр типа метаданных (Document, Catalog, Enum, …).
                Сравнение без учёта регистра. Отбор выполняется до обрезки по top_k.
            configuration: Имя конфигурации для этого запроса. По умолчанию используется
                CONF_DOC_CONFIGURATION, затем настройка сервера или единственная конфигурация
                в БД. Если их несколько и нет значения по умолчанию, укажите имя из
                conf_doc_list_configurations.
        """
        try:
            with _client() as api:
                return _dump(
                    api.search(
                        query,
                        top_k=top_k,
                        full=full,
                        include_fields=include_fields,
                        object_type=object_type,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_list_objects(
        q: str | None = None,
        object_type: str | None = None,
        configuration: str | None = None,
        limit: int = 50,
    ) -> JsonText:
        """Поиск объектов метаданных по имени в SQLite (точное/подстрочное совпадение).

        Args:
            q: Подстрока имени или синонима объекта.
            object_type: Тип метаданных (Document, Catalog, …).
            configuration: Имя конфигурации.
            limit: Максимум записей (1–500).
        """
        try:
            with _client() as api:
                return _dump(
                    api.list_objects(
                        q=q,
                        object_type=object_type,
                        configuration=configuration,
                        limit=limit,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_object(
        object_type: str,
        name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Карточка объекта метаданных: реквизиты, счётчики, список чанков, help_pages.

        Args:
            object_type: Тип метаданных (Document, Catalog, Enum, …).
            name: Имя объекта (например «Отпуск»).
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(api.get_object(object_type, name, configuration=configuration))
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_object_fields(
        object_type: str,
        name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Реквизиты, измерения, ресурсы и табличные части объекта (типы, синонимы).

        Args:
            object_type: Тип метаданных (Document, Catalog, InformationRegister, …).
            name: Имя объекта.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(api.get_object_fields(object_type, name, configuration=configuration))
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_object_field(
        object_type: str,
        name: str,
        field_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Один реквизит/измерение/ресурс или табличная часть по имени.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            field_name: Имя поля или табличной части.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_object_field(
                        object_type,
                        name,
                        field_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_tabular_section(
        object_type: str,
        name: str,
        section_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Табличная часть объекта с реквизитами строки.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            section_name: Имя табличной части.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_tabular_section(
                        object_type,
                        name,
                        section_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_list_forms(
        object_type: str,
        name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Список управляемых форм объекта метаданных.

        Args:
            object_type: Тип метаданных (Document, Catalog, CommonForm, …).
            name: Имя объекта; для CommonForm совпадает с именем формы.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(api.list_forms(object_type, name, configuration=configuration))
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_form(
        object_type: str,
        name: str,
        form_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Обзор управляемой формы: таблицы, скрытые элементы, реквизиты, команды.

        Без полного дерева элементов. Дальше: list_form_elements, get_form_table,
        get_form_element, get_form_attribute.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы; для CommonForm совпадает с name.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_form(
                        object_type,
                        name,
                        form_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_list_form_elements(
        object_type: str,
        name: str,
        form_name: str,
        kind: str | None = None,
        visible: bool | None = None,
        q: str | None = None,
        parent: str | None = None,
        configuration: str | None = None,
    ) -> JsonText:
        """Список элементов формы с фильтрами kind, visible, q, parent.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            kind: Тип элемента (Table, InputField, …).
            visible: Фильтр видимости; не задан — все элементы.
            q: Подстрока имени, заголовка или DataPath.
            parent: Имя родительского элемента.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.list_form_elements(
                        object_type,
                        name,
                        form_name,
                        kind=kind,
                        visible=visible,
                        q=q,
                        parent=parent,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_form_element(
        object_type: str,
        name: str,
        form_name: str,
        element_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Карточка элемента формы: видимость, DataPath, события, дочерние элементы.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            element_name: Имя элемента формы.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_form_element(
                        object_type,
                        name,
                        form_name,
                        element_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_form_table(
        object_type: str,
        name: str,
        form_name: str,
        table_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Таблица формы: колонки, DataPath, видимость, командная панель.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            table_name: Имя таблицы на форме.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_form_table(
                        object_type,
                        name,
                        form_name,
                        table_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_form_attribute(
        object_type: str,
        name: str,
        form_name: str,
        attribute_name: str,
        configuration: str | None = None,
    ) -> JsonText:
        """Реквизит формы: тип и колонки (для таблиц значений).

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            attribute_name: Имя реквизита формы.
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_form_attribute(
                        object_type,
                        name,
                        form_name,
                        attribute_name,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_search_roles_by_object(
        object_name: str,
        rights: str | None = None,
        metadata_type: str | None = None,
        configuration: str | None = None,
        limit: int = 100,
    ) -> JsonText:
        """Роли с правами на указанный объект метаданных (точный поиск по таблицам прав).

        Args:
            object_name: Имя объекта, например «Номенклатура» или «Catalog.Номенклатура».
            rights: Фильтр прав через запятую (Read, View, …); роль должна выдавать все.
            metadata_type: Ограничить секцией прав (Catalog, Document, …).
            configuration: Имя конфигурации.
            limit: Максимум результатов (1–500).
        """
        try:
            with _client() as api:
                return _dump(
                    api.search_roles_by_object(
                        object_name,
                        rights=rights,
                        metadata_type=metadata_type,
                        configuration=configuration,
                        limit=limit,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_get_object_chunk(
        object_type: str,
        name: str,
        chunk_index: int,
        configuration: str | None = None,
    ) -> JsonText:
        """Полный текст фрагмента документации объекта (реквизиты, справка, формы).

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            chunk_index: Индекс чанка из get_object (0 — overview/справка, далее реквизиты и ТЧ).
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(
                    api.get_object_chunk(
                        object_type,
                        name,
                        chunk_index,
                        configuration=configuration,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    @mcp.tool()
    def conf_doc_query(
        question: str,
        top_k: int = 5,
        configuration: str | None = None,
    ) -> JsonText:
        """RAG-ответ LLM по документации конфигурации (требует llm.provider на сервере).

        Args:
            question: Вопрос на естественном языке.
            top_k: Число фрагментов контекста (1–20).
            configuration: Имя конфигурации.
        """
        try:
            with _client() as api:
                return _dump(api.query_rag(question, top_k=top_k, configuration=configuration))
        except Exception as exc:  # noqa: BLE001
            return _error_message(exc)

    return mcp


def run_stdio_server() -> None:
    """Run MCP server over stdio (for Cursor and other MCP clients)."""
    create_mcp_server().run(transport="stdio")
