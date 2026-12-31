"""Helpers for object field drill-down API responses."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lxml import etree

from onec_conf_doc.parser.xml_parser import NS, _find_object_element, _parse_forms

FieldKind = str

_KIND_MAP: dict[str, FieldKind] = {
    "attributes": "attribute",
    "dimensions": "dimension",
    "resources": "resource",
}


class FormNamesUnavailable(Exception):
    """Object metadata XML is missing or unreadable, so form names cannot be listed."""


def parse_form_names_from_source_xml(source_xml: str) -> list[dict[str, str]]:
    """Read form name list from object metadata XML (not Form.xml).

    Raises:
        FormNamesUnavailable: source XML is missing or cannot be parsed.
    """
    if not source_xml.strip():
        raise FormNamesUnavailable(source_xml)
    path = Path(source_xml)
    if not path.is_file():
        raise FormNamesUnavailable(source_xml)
    try:
        tree = etree.parse(str(path))
        root = tree.getroot()
        found = _find_object_element(root)
        if found is None:
            raise FormNamesUnavailable(source_xml)
        _, obj_elem = found
        child_objects = obj_elem.find("md:ChildObjects", NS)
        return [{"name": form.name} for form in _parse_forms(child_objects)]
    except (OSError, etree.XMLSyntaxError) as exc:
        raise FormNamesUnavailable(source_xml) from exc


def name_list_from_fields(fields: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Strip field payloads down to ``{"name": ...}`` lists for object overview."""
    return {
        "attributes": [{"name": str(a["name"])} for a in fields.get("attributes", [])],
        "dimensions": [{"name": str(d["name"])} for d in fields.get("dimensions", [])],
        "resources": [{"name": str(r["name"])} for r in fields.get("resources", [])],
    }


def object_fields_payload(
    object_type: str,
    name: str,
    fields: dict[str, Any],
) -> dict[str, Any]:
    return {
        "object_type": object_type,
        "name": name,
        "attributes": fields["attributes"],
        "dimensions": fields["dimensions"],
        "resources": fields["resources"],
        "tabular_sections": fields["tabular_sections"],
    }


def find_object_field(fields: dict[str, Any], field_name: str) -> dict[str, Any] | None:
    """Locate a field by exact name among attributes, dimensions, resources, tabular sections."""
    for collection, kind in _KIND_MAP.items():
        for row in fields.get(collection, []):
            if str(row["name"]) == field_name:
                return {
                    "name": row["name"],
                    "synonym": row["synonym"],
                    "type_repr": row["type_repr"],
                    "comment": row["comment"],
                    "is_required": row["is_required"],
                    "kind": kind,
                }

    for section in fields.get("tabular_sections", []):
        if str(section["name"]) == field_name:
            return {
                "name": section["name"],
                "synonym": section["synonym"],
                "type_repr": "",
                "comment": section["comment"],
                "is_required": False,
                "kind": "tabular_section",
                "attributes": section["attributes"],
            }
    return None


def tabular_section_payload(fields: dict[str, Any], section_name: str) -> dict[str, Any] | None:
    for section in fields.get("tabular_sections", []):
        if str(section["name"]) == section_name:
            return {
                "name": section["name"],
                "synonym": section["synonym"],
                "comment": section["comment"],
                "attributes": section["attributes"],
            }
    return None
