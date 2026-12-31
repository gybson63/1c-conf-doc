"""MCP stdio server exposing conf-doc HTTP API as tools."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from pydantic import ConfigDict, Field

from onec_conf_doc.mcp.client import ConfDocApiClient

JsonText = str

_CONFIGURATION_DESCRIPTION = (
    "Имя конфигурации для этого запроса. По умолчанию используется "
    "CONF_DOC_CONFIGURATION, затем настройка сервера или единственная конфигурация "
    "в БД. Если их несколько и нет значения по умолчанию, укажите имя из "
    "conf_doc_list_configurations."
)
_OBJECT_TYPE_DESCRIPTION = (
    "Тип метаданных (Document, Catalog, Enum, …). Сравнение без учёта регистра. "
    "Неизвестный или неподдерживаемый тип (например EventSubscription) — ошибка "
    "со списком допустимых типов."
)


def _dump(data: Any) -> JsonText:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _forbid_extra_tool_arguments(mcp: Any) -> None:
    """Reject unknown MCP tool arguments and publish additionalProperties: false."""
    for tool in mcp._tool_manager.list_tools():
        model = tool.fn_metadata.arg_model
        model.model_config = ConfigDict(**{**dict(model.model_config), "extra": "forbid"})
        model.model_rebuild(force=True)
        schema = model.model_json_schema(by_alias=True)
        schema["additionalProperties"] = False
        tool.parameters = schema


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
        with _client() as api:
            return _dump(api.health())

    @mcp.tool()
    def conf_doc_list_configurations() -> JsonText:
        """Список проиндексированных конфигураций 1С на сервере."""
        with _client() as api:
            return _dump(api.list_configurations())

    @mcp.tool()
    def conf_doc_search(
        query: Annotated[str, Field(description="Поисковый запрос на естественном языке.")],
        top_k: Annotated[
            int,
            Field(description="Число результатов (1–50). Ответ — JSON-массив без total/has_more."),
        ] = 5,
        full: Annotated[
            bool,
            Field(description="True — полный текст чанка; False — превью до 800 символов."),
        ] = False,
        include_fields: Annotated[
            bool,
            Field(
                description=("True — для top-1 добавить odata_fields (JSON реквизитов из SQLite).")
            ),
        ] = True,
        object_type: Annotated[
            str | None,
            Field(
                description=(
                    f"{_OBJECT_TYPE_DESCRIPTION} Отбор выполняется до обрезки по top_k. "
                    "Пустая строка не фильтрует."
                )
            ),
        ] = None,
        configuration: Annotated[str | None, Field(description=_CONFIGURATION_DESCRIPTION)] = None,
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

    @mcp.tool()
    def conf_doc_list_objects(
        q: Annotated[
            str | None,
            Field(
                description=(
                    "Подстрока имени, синонима или комментария объекта. Пустая строка не фильтрует."
                )
            ),
        ] = None,
        object_type: Annotated[str | None, Field(description=_OBJECT_TYPE_DESCRIPTION)] = None,
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
        limit: Annotated[
            int,
            Field(
                description=(
                    "Максимум записей (1–500). По умолчанию 50: список обрезается, "
                    "JSON остаётся массивом без total/has_more. Если вернулось ровно "
                    "limit объектов, выборка может быть неполной."
                )
            ),
        ] = 50,
    ) -> JsonText:
        """Поиск объектов метаданных по имени в SQLite (точное/подстрочное совпадение).

        Args:
            q: Подстрока имени или синонима объекта.
            object_type: Тип метаданных (Document, Catalog, …).
            configuration: Имя конфигурации.
            limit: Максимум записей (1–500).
        """
        with _client() as api:
            return _dump(
                api.list_objects(
                    q=q,
                    object_type=object_type,
                    configuration=configuration,
                    limit=limit,
                )
            )

    @mcp.tool()
    def conf_doc_get_object(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта (например «Отпуск»).")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Карточка объекта метаданных: реквизиты, счётчики, список чанков, help_pages.

        Args:
            object_type: Тип метаданных (Document, Catalog, Enum, …).
            name: Имя объекта (например «Отпуск»).
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(api.get_object(object_type, name, configuration=configuration))

    @mcp.tool()
    def conf_doc_get_object_fields(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Реквизиты, измерения, ресурсы и табличные части объекта (типы, синонимы).

        Args:
            object_type: Тип метаданных (Document, Catalog, InformationRegister, …).
            name: Имя объекта.
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(api.get_object_fields(object_type, name, configuration=configuration))

    @mcp.tool()
    def conf_doc_get_object_field(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        field_name: Annotated[str, Field(description="Имя поля или табличной части.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Один реквизит/измерение/ресурс или табличная часть по имени.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            field_name: Имя поля или табличной части.
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(
                api.get_object_field(
                    object_type,
                    name,
                    field_name,
                    configuration=configuration,
                )
            )

    @mcp.tool()
    def conf_doc_get_tabular_section(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        section_name: Annotated[str, Field(description="Имя табличной части.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Табличная часть объекта с реквизитами строки.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            section_name: Имя табличной части.
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(
                api.get_tabular_section(
                    object_type,
                    name,
                    section_name,
                    configuration=configuration,
                )
            )

    @mcp.tool()
    def conf_doc_list_forms(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[
            str,
            Field(description="Имя объекта; для CommonForm совпадает с именем формы."),
        ],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Список управляемых форм объекта метаданных.

        Args:
            object_type: Тип метаданных (Document, Catalog, CommonForm, …).
            name: Имя объекта; для CommonForm совпадает с именем формы.
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(api.list_forms(object_type, name, configuration=configuration))

    @mcp.tool()
    def conf_doc_get_form(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        form_name: Annotated[
            str,
            Field(description="Имя формы; для CommonForm совпадает с name."),
        ],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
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
        with _client() as api:
            return _dump(
                api.get_form(
                    object_type,
                    name,
                    form_name,
                    configuration=configuration,
                )
            )

    @mcp.tool()
    def conf_doc_list_form_elements(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        form_name: Annotated[str, Field(description="Имя формы.")],
        kind: Annotated[
            str | None,
            Field(description="Тип элемента (Table, InputField, …). Пустая строка не фильтрует."),
        ] = None,
        visible: Annotated[
            bool | None,
            Field(description="Фильтр видимости; не задан — все элементы."),
        ] = None,
        q: Annotated[
            str | None,
            Field(
                description="Подстрока имени, заголовка или DataPath. Пустая строка не фильтрует."
            ),
        ] = None,
        parent: Annotated[
            str | None,
            Field(description="Имя родительского элемента. Пустая строка не фильтрует."),
        ] = None,
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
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

    @mcp.tool()
    def conf_doc_get_form_element(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        form_name: Annotated[str, Field(description="Имя формы.")],
        element_name: Annotated[str, Field(description="Имя элемента формы.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Карточка элемента формы: видимость, DataPath, события, дочерние элементы.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            element_name: Имя элемента формы.
            configuration: Имя конфигурации.
        """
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

    @mcp.tool()
    def conf_doc_get_form_table(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        form_name: Annotated[str, Field(description="Имя формы.")],
        table_name: Annotated[str, Field(description="Имя таблицы на форме.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Таблица формы: колонки, DataPath, видимость, командная панель.

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            table_name: Имя таблицы на форме.
            configuration: Имя конфигурации.
        """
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

    @mcp.tool()
    def conf_doc_get_form_attribute(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        form_name: Annotated[str, Field(description="Имя формы.")],
        attribute_name: Annotated[str, Field(description="Имя реквизита формы.")],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Реквизит формы: тип и колонки (для таблиц значений).

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            form_name: Имя формы.
            attribute_name: Имя реквизита формы.
            configuration: Имя конфигурации.
        """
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

    @mcp.tool()
    def conf_doc_search_roles_by_object(
        object_name: Annotated[
            str,
            Field(description="Имя объекта, например «Номенклатура» или «Catalog.Номенклатура»."),
        ],
        rights: Annotated[
            str | None,
            Field(
                description="Фильтр прав через запятую (Read, View, …); роль должна выдавать все."
            ),
        ] = None,
        metadata_type: Annotated[
            str | None,
            Field(description="Ограничить секцией прав (Catalog, Document, …)."),
        ] = None,
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
        limit: Annotated[
            int,
            Field(
                description=(
                    "Максимум результатов (1–500). По умолчанию 100: список обрезается, "
                    "JSON остаётся массивом без total/has_more. Если вернулось ровно "
                    "limit ролей, выборка может быть неполной."
                )
            ),
        ] = 100,
    ) -> JsonText:
        """Роли с правами на указанный объект метаданных (точный поиск по таблицам прав).

        Args:
            object_name: Имя объекта, например «Номенклатура» или «Catalog.Номенклатура».
            rights: Фильтр прав через запятую (Read, View, …); роль должна выдавать все.
            metadata_type: Ограничить секцией прав (Catalog, Document, …).
            configuration: Имя конфигурации.
            limit: Максимум результатов (1–500).
        """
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

    @mcp.tool()
    def conf_doc_get_object_chunk(
        object_type: Annotated[str, Field(description=_OBJECT_TYPE_DESCRIPTION)],
        name: Annotated[str, Field(description="Имя объекта.")],
        chunk_index: Annotated[
            int,
            Field(
                description=(
                    "Индекс чанка из get_object (0 — overview/справка, далее реквизиты и ТЧ)."
                )
            ),
        ],
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """Полный текст фрагмента документации объекта (реквизиты, справка, формы).

        Args:
            object_type: Тип метаданных.
            name: Имя объекта.
            chunk_index: Индекс чанка из get_object (0 — overview/справка, далее реквизиты и ТЧ).
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(
                api.get_object_chunk(
                    object_type,
                    name,
                    chunk_index,
                    configuration=configuration,
                )
            )

    @mcp.tool()
    def conf_doc_query(
        question: Annotated[str, Field(description="Вопрос на естественном языке.")],
        top_k: Annotated[int, Field(description="Число фрагментов контекста (1–20).")] = 5,
        configuration: Annotated[
            str | None, Field(description="Имя конфигурации для этого запроса.")
        ] = None,
    ) -> JsonText:
        """RAG-ответ LLM по документации конфигурации (требует llm.provider на сервере).

        Args:
            question: Вопрос на естественном языке.
            top_k: Число фрагментов контекста (1–20).
            configuration: Имя конфигурации.
        """
        with _client() as api:
            return _dump(api.query_rag(question, top_k=top_k, configuration=configuration))

    _forbid_extra_tool_arguments(mcp)
    return mcp


def run_stdio_server() -> None:
    """Run MCP server over stdio (for Cursor and other MCP clients)."""
    create_mcp_server().run(transport="stdio")
