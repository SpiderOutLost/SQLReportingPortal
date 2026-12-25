"""Загрузка SQL-шаблонов и пакетов запросов.

Шаблон - это .sql-файл. В начале файла идёт заголовок из строк вида
    -- ключ: значение
затем сам запрос с плейсхолдерами {{hub_ids}}, {{date_from}}, {{date_to}}.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import sqlparse

PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
HEADER_RE = re.compile(r"^--\s*(\w+)\s*:\s*(.*?)\s*$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

HEADER_KEYS = frozenset({"name", "description", "cache_mode", "date_column", "hub_column"})
REQUIRED_KEYS = ("name", "description", "cache_mode")
CACHE_MODES = frozenset({"incremental", "full"})

# Единственные значения, которые пользователь может подставить в запрос.
ALLOWED_PLACEHOLDERS = frozenset({"hub_ids", "date_from", "date_to"})
# Для incremental-шаблона нужны все три: иначе нельзя ограничить выборку и догрузить дыру.
INCREMENTAL_PLACEHOLDERS = frozenset({"hub_ids", "date_from", "date_to"})

DEFAULT_TEMPLATES_DIR = Path(__file__).with_name("templates")


class TemplateError(ValueError):
    """Ошибка в шаблоне, пакете или параметрах подстановки."""


@dataclass(frozen=True)
class QueryTemplate:
    name: str
    description: str
    cache_mode: str            # "incremental" | "full"
    sql: str                   # тело запроса с {{плейсхолдерами}}
    date_column: Optional[str] = None  # колонка даты в РЕЗУЛЬТАТЕ запроса
    hub_column: Optional[str] = None   # колонка хаба в РЕЗУЛЬТАТЕ запроса

    @property
    def placeholders(self) -> frozenset[str]:
        # комментарии не считаются: плейсхолдер в комментарии не участвует в запросе
        body = sqlparse.format(self.sql, strip_comments=True)
        return frozenset(PLACEHOLDER_RE.findall(body))


@dataclass(frozen=True)
class QueryPackage:
    name: str
    description: str
    templates: tuple[str, ...]


def parse_template(text: str, source: str = "<string>") -> QueryTemplate:
    lines = text.splitlines()

    # 1. Заголовок: ведущие пустые строки и комментарии
    header: dict[str, str] = {}
    body_start = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("--"):
            body_start = i
            break
        m = HEADER_RE.match(stripped)
        if m and m.group(1) in HEADER_KEYS:
            key, value = m.group(1), m.group(2)
            if key in header:
                raise TemplateError(f"{source}: ключ '{key}' указан дважды")
            header[key] = value
        # прочие комментарии в заголовке игнорируются

    # 2. Обязательные поля
    for key in REQUIRED_KEYS:
        if not header.get(key):
            raise TemplateError(f"{source}: в заголовке нет обязательного поля '{key}'")

    name = header["name"]
    if not NAME_RE.match(name):
        raise TemplateError(f"{source}: имя '{name}' должно быть вида [a-z][a-z0-9_]*")
    cache_mode = header["cache_mode"]
    if cache_mode not in CACHE_MODES:
        raise TemplateError(f"{source}: cache_mode должен быть один из {sorted(CACHE_MODES)}")

    sql = "\n".join(lines[body_start:]).strip()
    if not sql:
        raise TemplateError(f"{source}: пустое тело запроса")

    template = QueryTemplate(
        name=name,
        description=header["description"],
        cache_mode=cache_mode,
        sql=sql,
        date_column=header.get("date_column") or None,
        hub_column=header.get("hub_column") or None,
    )

    # 3. Плейсхолдеры
    unknown = template.placeholders - ALLOWED_PLACEHOLDERS
    if unknown:
        raise TemplateError(f"{source}: неизвестные плейсхолдеры {sorted(unknown)}")

    # 4. Инкрементальный кэш требует ключей строки и полной параметризации
    if cache_mode == "incremental":
        if not template.date_column or not template.hub_column:
            raise TemplateError(
                f"{source}: для incremental нужны date_column и hub_column"
            )
        missing = INCREMENTAL_PLACEHOLDERS - template.placeholders
        if missing:
            raise TemplateError(
                f"{source}: в incremental-шаблоне не хватает плейсхолдеров {sorted(missing)}"
            )
    return template


def load_templates(directory: Path | str = DEFAULT_TEMPLATES_DIR) -> dict[str, QueryTemplate]:
    directory = Path(directory)
    files = sorted(directory.glob("*.sql"))
    if not files:
        raise TemplateError(f"В {directory} нет .sql-шаблонов")
    templates: dict[str, QueryTemplate] = {}
    for path in files:
        template = parse_template(path.read_text(encoding="utf-8"), source=path.name)
        if template.name != path.stem:
            raise TemplateError(
                f"{path.name}: имя в заголовке ('{template.name}') не совпадает с именем файла"
            )
        templates[template.name] = template
    return templates


def load_packages(
    path: Path | str, templates: dict[str, QueryTemplate]
) -> dict[str, QueryPackage]:
    """Читает packages.json и проверяет, что все упомянутые шаблоны существуют."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    packages: dict[str, QueryPackage] = {}
    for item in data.get("packages", []):
        pkg = QueryPackage(
            name=item["name"],
            description=item.get("description", ""),
            templates=tuple(item["templates"]),
        )
        unknown = [t for t in pkg.templates if t not in templates]
        if unknown:
            raise TemplateError(f"Пакет '{pkg.name}': нет шаблонов {unknown}")
        if not pkg.templates:
            raise TemplateError(f"Пакет '{pkg.name}' пуст")
        if pkg.name in packages:
            raise TemplateError(f"Пакет '{pkg.name}' объявлен дважды")
        packages[pkg.name] = pkg
    if not packages:
        raise TemplateError("В packages.json нет ни одного пакета")
    return packages
