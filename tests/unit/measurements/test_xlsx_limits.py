from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest

from oilfield_energy.modules.measurements.adapters.xlsx import XlsxLimits, read_xlsx

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "audit" / "short-circuit-synthetic.xlsx"


@pytest.mark.parametrize(
    "field, reason",
    [("compressed_bytes", "compressed"), ("expanded_bytes", "expanded"),
     ("part_bytes", "part exceeds"), ("parts", "part count")],
)
def test_workbook_size_limits_reject_before_parsing(field, reason):
    with pytest.raises(ValueError, match=reason):
        read_xlsx(FIXTURE, limits=replace(XlsxLimits(), **{field: 1}))


def test_workbook_parser_rejects_document_type_declarations(tmp_path):
    source = tmp_path / "declared-doctype.xlsx"
    with ZipFile(FIXTURE) as original, ZipFile(source, "w") as archive:
        for part in original.namelist():
            content = original.read(part)
            if part == "xl/workbook.xml":
                content = b"<!DOCTYPE workbook>" + content.removeprefix(content.split(b"?>", 1)[0] + b"?>")
            archive.writestr(part, content)
    with pytest.raises(ValueError, match="document type declarations"):
        read_xlsx(source)
