"""Parse 1C managed form XML (Form.xml) into a queryable index."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from onec_conf_doc.parser.type_registry import TYPE_TO_FOLDER

# Form.xml uses logform (often empty or "d" prefix) and v8 for types/titles.
_SERVICE_NODES = frozenset(
    {
        "ExtendedTooltip",
        "ContextMenu",
        "SearchStringAddition",
        "ViewStatusAddition",
        "SearchControlAddition",
    }
)
# AutoCommandBar / CommandBar are siblings of ChildItems on Form and Table.
# Index controls inside the bar; the bar itself is not listed as a form element.
_COMMAND_BAR_KINDS = frozenset({"AutoCommandBar", "CommandBar"})
_UNSAFE_NAME_TOKENS = ("..", "/", "\\")
_COLUMN_GROUP_KINDS = frozenset({"ColumnGroup"})
# Command-bar controls may be parented to a table; they are not table columns.
_NON_COLUMN_KINDS = frozenset({"Button", "ButtonGroup", "Popup"})


class FormParseError(Exception):
    """Form.xml exists but cannot be parsed."""


def _local_name(elem: etree._Element) -> str:
    return str(etree.QName(elem).localname)


def _text(node: etree._Element | None) -> str:
    if node is None:
        return ""
    return (node.text or "").strip()


def _find_child(parent: etree._Element, local_name: str) -> etree._Element | None:
    for child in parent:
        if _local_name(child) == local_name:
            return child
    return None


def _child_text(parent: etree._Element, local_name: str) -> str:
    return _text(_find_child(parent, local_name))


def _parse_bool(parent: etree._Element, local_name: str, *, default: bool) -> bool:
    text = _child_text(parent, local_name)
    if not text:
        return default
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return default


def _multilang_text(node: etree._Element | None) -> str:
    if node is None:
        return ""
    items: list[tuple[str, str]] = []
    for child in node:
        if _local_name(child) != "item":
            continue
        lang = ""
        content = ""
        for part in child:
            part_name = _local_name(part)
            if part_name == "lang":
                lang = _text(part)
            elif part_name == "content":
                content = _text(part)
        if content:
            items.append((lang, content))
    for lang, content in items:
        if lang == "ru":
            return content
    if items:
        return items[0][1]
    return _text(node)


def _title(elem: etree._Element) -> str:
    return _multilang_text(_find_child(elem, "Title"))


def _type_repr(type_node: etree._Element | None) -> str:
    if type_node is None:
        return ""
    parts: list[str] = []
    for child in type_node:
        tag = _local_name(child)
        if tag in {"Type", "TypeSet"}:
            text = _text(child)
            if text:
                parts.append(text)
    if not parts:
        text = _text(type_node)
        if text:
            parts.append(text)
    return " | ".join(parts)


def _assert_safe_name(value: str, label: str) -> None:
    if not value or any(token in value for token in _UNSAFE_NAME_TOKENS):
        msg = f"Invalid {label}: {value!r}"
        raise ValueError(msg)


def _ensure_inside_root(path: Path, export_root: Path) -> Path:
    resolved_root = export_root.resolve()
    resolved_path = path.resolve()
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as exc:
        msg = "Form path escapes export root"
        raise ValueError(msg) from exc
    return resolved_path


def resolve_form_xml_path(
    export_root: Path,
    object_type: str,
    object_name: str,
    form_name: str,
) -> Path:
    """Return Form.xml path for an object form or a common form."""
    _assert_safe_name(object_name, "object_name")
    _assert_safe_name(form_name, "form_name")
    _assert_safe_name(object_type, "object_type")

    if object_type == "CommonForm":
        relative = Path("CommonForms") / object_name / "Ext" / "Form.xml"
    else:
        folder = TYPE_TO_FOLDER.get(object_type)
        if folder is None:
            msg = f"Unknown object type: {object_type}"
            raise ValueError(msg)
        relative = Path(folder) / object_name / "Forms" / form_name / "Ext" / "Form.xml"

    resolved = _ensure_inside_root(export_root / relative, export_root)
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return resolved


def _parse_events(elem: etree._Element) -> list[dict[str, str]]:
    events_node = _find_child(elem, "Events")
    if events_node is None:
        return []
    events: list[dict[str, str]] = []
    for child in events_node:
        if _local_name(child) != "Event":
            continue
        name = str(child.get("name") or "").strip()
        handler = _text(child)
        if name:
            events.append({"name": name, "handler": handler})
    return events


def _table_command_bar(table_elem: etree._Element) -> str | None:
    """Return a nonstandard table command bar name, if the table defines one."""
    for child in table_elem:
        local = _local_name(child)
        name = str(child.get("name") or "").strip()
        if local == "CommandBar" and name:
            return name
        if local != "AutoCommandBar":
            continue
        autofill = (_child_text(child, "Autofill") or _child_text(child, "AutoFill")).lower()
        has_items = _find_child(child, "ChildItems") is not None
        if name and (autofill == "false" or has_items):
            return name
    return None


def _column_from_elem(child: etree._Element, *, table: str = "") -> dict[str, str] | None:
    if _local_name(child) != "Column":
        return None
    name = str(child.get("name") or "").strip()
    if not name:
        return None
    column = {
        "name": name,
        "type": _type_repr(_find_child(child, "Type")),
        "title": _title(child),
    }
    if table:
        column["table"] = table
    return column


def _columns_from_container(
    container: etree._Element,
    *,
    table: str = "",
) -> list[dict[str, str]]:
    columns: list[dict[str, str]] = []
    for child in container:
        local = _local_name(child)
        if local == "Column":
            column = _column_from_elem(child, table=table)
            if column is not None:
                columns.append(column)
            continue
        # AdditionalColumns may wrap Column entries in a nested Columns node.
        if local == "Columns":
            columns.extend(_columns_from_container(child, table=table))
    return columns


def _attribute_columns(attr_elem: etree._Element) -> list[dict[str, str]]:
    columns: list[dict[str, str]] = []
    for child in attr_elem:
        local = _local_name(child)
        if local == "Columns":
            columns.extend(_columns_from_container(child))
            continue
        if local == "AdditionalColumns":
            table = str(child.get("table") or "").strip()
            columns.extend(_columns_from_container(child, table=table))
    return columns


@dataclass
class _FormElement:
    name: str
    kind: str
    title: str
    visible: bool
    enabled: bool
    read_only: bool
    data_path: str
    parent: str
    events: list[dict[str, str]] = field(default_factory=list)
    children: list[str] = field(default_factory=list)
    columns: list[dict[str, object]] = field(default_factory=list)
    command_bar: str | None = None


class FormIndex:
    """Indexed managed form: elements, tables, attributes, and commands."""

    def __init__(
        self,
        elements: list[_FormElement],
        attributes: list[dict[str, object]],
        commands: list[dict[str, str]],
    ) -> None:
        self._elements = elements
        self._by_name = {item.name: item for item in elements}
        self._attributes = attributes
        self._attributes_by_name = {str(item["name"]): item for item in attributes}
        self._commands = commands

    def overview(self) -> dict[str, object]:
        tables: list[dict[str, object]] = []
        hidden: list[dict[str, str]] = []
        for item in self._elements:
            if item.kind == "Table":
                tables.append(
                    {
                        "name": item.name,
                        "visible": item.visible,
                        "data_path": item.data_path,
                        "column_count": len(item.columns),
                    }
                )
            if not item.visible:
                hidden.append({"name": item.name, "kind": item.kind})
        return {
            "element_count": len(self._elements),
            "tables": tables,
            "hidden_elements": hidden,
            "attributes": [
                {"name": item["name"], "type": item["type"]} for item in self._attributes
            ],
            "commands": [{"name": item["name"]} for item in self._commands],
        }

    def list_elements(
        self,
        *,
        kind: str | None = None,
        visible: bool | None = None,
        q: str | None = None,
        parent: str | None = None,
    ) -> list[dict[str, object]]:
        kind_filter = kind.strip() if kind and kind.strip() else None
        parent_filter = parent.strip() if parent and parent.strip() else None
        query = q.strip().casefold() if q and q.strip() else None
        result: list[dict[str, object]] = []
        for item in self._elements:
            if kind_filter is not None and item.kind != kind_filter:
                continue
            if visible is not None and item.visible != visible:
                continue
            if parent_filter is not None and item.parent != parent_filter:
                continue
            if query is not None:
                haystack = " ".join((item.name, item.title, item.data_path)).casefold()
                if query not in haystack:
                    continue
            result.append(
                {
                    "name": item.name,
                    "kind": item.kind,
                    "visible": item.visible,
                    "data_path": item.data_path,
                    "parent": item.parent,
                }
            )
        return result

    def get_element(self, name: str) -> dict[str, object] | None:
        item = self._by_name.get(name)
        if item is None:
            return None
        card: dict[str, object] = {
            "name": item.name,
            "kind": item.kind,
            "title": item.title,
            "visible": item.visible,
            "enabled": item.enabled,
            "read_only": item.read_only,
            "data_path": item.data_path,
            "parent": item.parent,
            "events": list(item.events),
            "children": list(item.children),
        }
        if item.kind == "Table":
            card["columns"] = list(item.columns)
        return card

    def get_table(self, name: str) -> dict[str, object] | None:
        item = self._by_name.get(name)
        if item is None or item.kind != "Table":
            return None
        return {
            "name": item.name,
            "visible": item.visible,
            "data_path": item.data_path,
            "columns": list(item.columns),
            "command_bar": item.command_bar,
        }

    def get_attribute(self, name: str) -> dict[str, object] | None:
        item = self._attributes_by_name.get(name)
        if item is None:
            return None
        columns = item["columns"]
        column_list = list(columns) if isinstance(columns, list) else []
        return {
            "name": item["name"],
            "type": item["type"],
            "columns": column_list,
        }


def _column_card(item: _FormElement) -> dict[str, object]:
    return {
        "name": item.name,
        "data_path": item.data_path,
        "visible": item.visible,
        "title": item.title,
    }


def _index_command_bar_items(
    bar: etree._Element,
    parent_name: str,
    elements: list[_FormElement],
    by_name: dict[str, _FormElement],
) -> list[str]:
    """Index buttons and other controls inside a command bar ChildItems node."""
    names: list[str] = []
    child_items = _find_child(bar, "ChildItems")
    if child_items is None:
        return names
    for child in child_items:
        names.extend(_index_child(child, parent_name, elements, by_name))
    return names


def _index_sibling_command_bars(
    container: etree._Element,
    parent_name: str,
    elements: list[_FormElement],
    by_name: dict[str, _FormElement],
) -> list[str]:
    """Walk AutoCommandBar / CommandBar siblings of ChildItems."""
    names: list[str] = []
    for child in container:
        if _local_name(child) not in _COMMAND_BAR_KINDS:
            continue
        names.extend(_index_command_bar_items(child, parent_name, elements, by_name))
    return names


def _index_child(
    elem: etree._Element,
    parent_name: str,
    elements: list[_FormElement],
    by_name: dict[str, _FormElement],
) -> list[str]:
    kind = _local_name(elem)
    if kind in _COMMAND_BAR_KINDS:
        return _index_command_bar_items(elem, parent_name, elements, by_name)
    nested = _index_item(elem, parent_name, elements, by_name)
    if nested is None:
        return []
    return [nested.name]


def _index_item(
    elem: etree._Element,
    parent_name: str,
    elements: list[_FormElement],
    by_name: dict[str, _FormElement],
) -> _FormElement | None:
    kind = _local_name(elem)
    if kind in _SERVICE_NODES:
        return None
    if kind in _COMMAND_BAR_KINDS:
        _index_command_bar_items(elem, parent_name, elements, by_name)
        return None
    name = str(elem.get("name") or "").strip()
    if not name:
        return None

    item = _FormElement(
        name=name,
        kind=kind,
        title=_title(elem),
        visible=_parse_bool(elem, "Visible", default=True),
        enabled=_parse_bool(elem, "Enabled", default=True),
        read_only=_parse_bool(elem, "ReadOnly", default=False),
        data_path=_child_text(elem, "DataPath"),
        parent=parent_name,
        events=_parse_events(elem),
        command_bar=_table_command_bar(elem) if kind == "Table" else None,
    )
    elements.append(item)
    by_name[name] = item

    child_items = _find_child(elem, "ChildItems")
    if child_items is not None:
        for child in child_items:
            item.children.extend(_index_child(child, name, elements, by_name))
    # Table command bars sit beside ChildItems; parent bar buttons to the table name.
    item.children.extend(_index_sibling_command_bars(elem, name, elements, by_name))
    return item


def _index_child_items(
    container: etree._Element,
    elements: list[_FormElement],
    by_name: dict[str, _FormElement],
) -> None:
    child_items = _find_child(container, "ChildItems")
    if child_items is None:
        return
    for child in child_items:
        _index_child(child, "", elements, by_name)


def _parse_attributes(root: etree._Element) -> list[dict[str, object]]:
    attributes_node = _find_child(root, "Attributes")
    if attributes_node is None:
        return []
    attributes: list[dict[str, object]] = []
    for child in attributes_node:
        if _local_name(child) != "Attribute":
            continue
        name = str(child.get("name") or "").strip()
        if not name:
            continue
        attributes.append(
            {
                "name": name,
                "type": _type_repr(_find_child(child, "Type")),
                "columns": _attribute_columns(child),
            }
        )
    return attributes


def _parse_commands(root: etree._Element) -> list[dict[str, str]]:
    commands_node = _find_child(root, "Commands")
    if commands_node is None:
        return []
    commands: list[dict[str, str]] = []
    for child in commands_node:
        if _local_name(child) != "Command":
            continue
        name = str(child.get("name") or "").strip()
        if name:
            commands.append({"name": name})
    return commands


def _collect_table_columns(
    item: _FormElement,
    by_name: dict[str, _FormElement],
) -> list[dict[str, object]]:
    """Flatten table columns, including fields nested in ColumnGroup."""
    columns: list[dict[str, object]] = []
    for child_name in item.children:
        child = by_name.get(child_name)
        if child is None:
            continue
        if child.kind in _COLUMN_GROUP_KINDS:
            columns.extend(_collect_table_columns(child, by_name))
            continue
        if child.kind in _NON_COLUMN_KINDS:
            continue
        columns.append(_column_card(child))
    return columns


def parse_form(path: Path) -> FormIndex:
    """Parse Form.xml and return a FormIndex."""
    if not path.is_file():
        raise FileNotFoundError(path)
    try:
        tree = etree.parse(str(path))
    except etree.XMLSyntaxError as exc:
        msg = f"Invalid Form.xml: {path.name}"
        raise FormParseError(msg) from exc
    root = tree.getroot()
    elements: list[_FormElement] = []
    by_name: dict[str, _FormElement] = {}
    # Form-level AutoCommandBar / CommandBar are siblings of ChildItems.
    # Buttons get parent "" (the bar is not indexed as an element).
    _index_sibling_command_bars(root, "", elements, by_name)
    _index_child_items(root, elements, by_name)
    for item in elements:
        if item.kind == "Table":
            item.columns = _collect_table_columns(item, by_name)
    return FormIndex(
        elements=elements,
        attributes=_parse_attributes(root),
        commands=_parse_commands(root),
    )
