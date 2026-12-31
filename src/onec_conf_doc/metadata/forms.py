"""Helpers for managed-form drill-down: export root and form listing."""

from __future__ import annotations

from pathlib import Path

from onec_conf_doc.metadata.object_fields import (
    FormNamesUnavailable,
    parse_form_names_from_source_xml,
)
from onec_conf_doc.parser.form_parser import FormIndex, parse_form, resolve_form_xml_path

BOUND_EXPORT_REQUIRED = (
    "A bound XML export is required to read managed forms. "
    "Reindex the configuration from an XML export directory."
)


class BoundExportRequired(Exception):
    """Active configuration has no usable XML export directory."""


def resolve_form_export_root(
    export_path: str,
    *,
    fallback_source: Path | None = None,
) -> Path:
    """Return the XML export directory used to read Form.xml files.

    Prefer ``StoredConfiguration.export_path``. If it is empty, fall back to
    ``fallback_source`` only when that path is an existing directory.
    """
    stored = export_path.strip()
    if stored:
        path = Path(stored)
        if path.is_dir():
            return path
        raise BoundExportRequired(BOUND_EXPORT_REQUIRED)
    if fallback_source is not None:
        source = fallback_source.expanduser()
        if source.is_dir():
            return source
    raise BoundExportRequired(BOUND_EXPORT_REQUIRED)


def object_form_names(
    object_type: str,
    name: str,
    source_xml: str,
) -> list[dict[str, str]]:
    """Return form names for an object; a common form is the object itself.

    Raises:
        BoundExportRequired: object metadata XML cannot be read.
    """
    if object_type == "CommonForm":
        return [{"name": name}]
    try:
        return parse_form_names_from_source_xml(source_xml)
    except FormNamesUnavailable as exc:
        raise BoundExportRequired(BOUND_EXPORT_REQUIRED) from exc


def load_managed_form(
    export_root: Path,
    object_type: str,
    object_name: str,
    form_name: str,
) -> FormIndex:
    """Resolve Form.xml and parse it into a FormIndex."""
    if object_type == "CommonForm" and form_name != object_name:
        raise FileNotFoundError(form_name)
    resolved_form_name = object_name if object_type == "CommonForm" else form_name
    path = resolve_form_xml_path(export_root, object_type, object_name, resolved_form_name)
    return parse_form(path)
