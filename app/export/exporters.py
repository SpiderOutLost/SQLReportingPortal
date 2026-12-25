"""Выгрузка результатов в CSV, XLSX и ZIP (в памяти)."""
import io
import re
import zipfile

import pandas as pd

EXCEL_MAX_ROWS = 1_048_575
_SHEET_BAD_CHARS = re.compile(r"[\[\]:*?/\\]")


def _sheet_names(names: list[str]):
    """Уникальные допустимые имена листов Excel (<= 31 символа)."""
    used: set[str] = set()
    for name in names:
        base = _SHEET_BAD_CHARS.sub("_", name).strip("'")[:31] or "Sheet"
        candidate, i = base, 2
        while candidate.casefold() in used:
            suffix = f"_{i}"
            candidate = base[:31 - len(suffix)] + suffix
            i += 1
        used.add(candidate.casefold())
        yield name, candidate


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8-sig")  # BOM: Excel читает кириллицу


def to_excel_bytes(tables: dict[str, pd.DataFrame]) -> bytes:
    big = [n for n, df in tables.items() if len(df) > EXCEL_MAX_ROWS]
    if big:
        raise ValueError(f"Слишком много строк для Excel: {big}. Выберите ZIP.")
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for name, sheet_name in _sheet_names(list(tables)):
            tables[name].to_excel(writer, sheet_name=sheet_name, index=False)
    return buf.getvalue()


def to_zip_bytes(tables: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in tables:
            zf.writestr(f"{name}.csv", to_csv_bytes(tables[name]))
    return buf.getvalue()
