"""Mapping between 1C export folders and metadata object types."""

from __future__ import annotations

FOLDER_TO_TYPE: dict[str, str] = {
    "Catalogs": "Catalog",
    "Documents": "Document",
    "Enums": "Enum",
    "InformationRegisters": "InformationRegister",
    "AccumulationRegisters": "AccumulationRegister",
    "AccountingRegisters": "AccountingRegister",
    "CalculationRegisters": "CalculationRegister",
    "Reports": "Report",
    "DataProcessors": "DataProcessor",
    "CommonModules": "CommonModule",
    "ChartsOfAccounts": "ChartOfAccounts",
    "ChartsOfCharacteristicTypes": "ChartOfCharacteristicTypes",
    "ChartsOfCalculationTypes": "ChartOfCalculationTypes",
    "BusinessProcesses": "BusinessProcess",
    "Tasks": "Task",
    "ExchangePlans": "ExchangePlan",
    "DocumentJournals": "DocumentJournal",
    "Sequences": "Sequence",
    "Constants": "Constant",
    "DefinedTypes": "DefinedType",
    "Roles": "Role",
    "Subsystems": "Subsystem",
    "CommonForms": "CommonForm",
    "CommonCommands": "CommonCommand",
    "CommonAttributes": "CommonAttribute",
    "FunctionalOptions": "FunctionalOption",
    "ScheduledJobs": "ScheduledJob",
    "WebServices": "WebService",
    "HTTPServices": "HTTPService",
}

TYPE_TO_FOLDER: dict[str, str] = {v: k for k, v in FOLDER_TO_TYPE.items()}

SUPPORTED_OBJECT_TYPES: frozenset[str] = frozenset(FOLDER_TO_TYPE.values())

# Real 1C metadata types that this indexer currently does not read.
UNSUPPORTED_OBJECT_TYPES: frozenset[str] = frozenset(
    {
        "Bot",
        "CommandGroup",
        "CommonPicture",
        "CommonTemplate",
        "DocumentNumerator",
        "EventSubscription",
        "FilterCriterion",
        "FunctionalOptionsParameter",
        "IntegrationService",
        "Language",
        "PaletteColor",
        "SessionParameter",
        "SettingsStorage",
        "Style",
        "StyleItem",
        "WebSocketClient",
        "WSReference",
        "XDTOPackage",
    }
)

_SUPPORTED_BY_CASEFOLD: dict[str, str] = {name.casefold(): name for name in SUPPORTED_OBJECT_TYPES}
_UNSUPPORTED_BY_CASEFOLD: dict[str, str] = {
    name.casefold(): name for name in UNSUPPORTED_OBJECT_TYPES
}


class ObjectTypeFilterError(ValueError):
    """Raised when an object_type filter is unknown or not indexed."""


def blank_to_none(value: str | None) -> str | None:
    """Treat None and blank strings as an omitted filter."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def supported_object_types_text() -> str:
    return ", ".join(sorted(SUPPORTED_OBJECT_TYPES))


def resolve_object_type(value: str) -> str:
    """Return the canonical supported type name, or raise ObjectTypeFilterError."""
    requested = value.strip()
    folded = requested.casefold()
    canonical = _SUPPORTED_BY_CASEFOLD.get(folded)
    if canonical is not None:
        return canonical
    supported = supported_object_types_text()
    unsupported = _UNSUPPORTED_BY_CASEFOLD.get(folded)
    if unsupported is not None:
        msg = (
            f"Object type '{unsupported}' is not supported. "
            f"This indexer does not read {unsupported} objects. "
            f"Supported types: {supported}"
        )
        raise ObjectTypeFilterError(msg)
    msg = f"Unknown object type: '{requested}'. Supported types: {supported}"
    raise ObjectTypeFilterError(msg)


def resolve_optional_object_type(value: str | None) -> str | None:
    """Canonicalize an optional type filter; blank values mean no filter."""
    normalized = blank_to_none(value)
    if normalized is None:
        return None
    return resolve_object_type(normalized)


REGISTER_TYPES: frozenset[str] = frozenset(
    {
        "InformationRegister",
        "AccumulationRegister",
        "AccountingRegister",
        "CalculationRegister",
    }
)

TYPE_LABELS_RU: dict[str, str] = {
    "Catalog": "Справочник",
    "Document": "Документ",
    "Enum": "Перечисление",
    "InformationRegister": "Регистр сведений",
    "AccumulationRegister": "Регистр накопления",
    "AccountingRegister": "Регистр бухгалтерии",
    "CalculationRegister": "Регистр расчёта",
    "Report": "Отчёт",
    "DataProcessor": "Обработка",
    "CommonModule": "Общий модуль",
    "ChartOfAccounts": "План счетов",
    "ChartOfCharacteristicTypes": "План видов характеристик",
    "ChartOfCalculationTypes": "План видов расчёта",
    "BusinessProcess": "Бизнес-процесс",
    "Task": "Задача",
    "ExchangePlan": "План обмена",
    "DocumentJournal": "Журнал документов",
    "Sequence": "Последовательность",
    "Constant": "Константа",
    "DefinedType": "Определяемый тип",
    "Role": "Роль",
    "Subsystem": "Подсистема",
    "CommonForm": "Общая форма",
    "CommonCommand": "Общая команда",
    "CommonAttribute": "Общий реквизит",
    "FunctionalOption": "Функциональная опция",
    "ScheduledJob": "Регламентное задание",
    "WebService": "Web-сервис",
    "HTTPService": "HTTP-сервис",
    "Configuration": "Конфигурация",
}
