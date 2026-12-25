import io
import zipfile

import openpyxl
import pandas as pd

from app.export.exporters import to_csv_bytes, to_excel_bytes, to_zip_bytes


def test_csv_has_bom():
    data = to_csv_bytes(pd.DataFrame({"a": [1, 2]}))
    assert data.startswith(b"\xef\xbb\xbf")
    assert "a" in data.decode("utf-8-sig")


def test_zip_contains_csv_for_each_table():
    tables = {"one": pd.DataFrame({"a": [1]}), "two": pd.DataFrame({"b": [2]})}
    with zipfile.ZipFile(io.BytesIO(to_zip_bytes(tables))) as zf:
        assert sorted(zf.namelist()) == ["one.csv", "two.csv"]


def test_excel_sheet_names_are_valid_and_unique():
    long_name = "a" * 40
    tables = {long_name: pd.DataFrame({"x": [1]}), long_name + "b": pd.DataFrame({"x": [2]}),
              "bad/name:[]": pd.DataFrame({"x": [3]})}
    data = to_excel_bytes(tables)
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert len(wb.sheetnames) == 3
    assert len(set(wb.sheetnames)) == 3
    assert all(len(n) <= 31 for n in wb.sheetnames)
    assert all(not any(ch in n for ch in "[]:*?/\\") for n in wb.sheetnames)
