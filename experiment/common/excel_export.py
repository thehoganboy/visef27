"""Xuất dữ liệu đo và bảng so sánh sang Excel."""

from pathlib import Path

import pandas as pd
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

MAX_ROWS = 1_048_575


def write_workbook(path, sheets, charts=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp.xlsx")
    try:
        with pd.ExcelWriter(temp, engine="openpyxl") as writer:
            for name, records in sheets.items():
                data = records if isinstance(records, pd.DataFrame) else pd.DataFrame(records)
                for start in range(0, max(1, len(data)), MAX_ROWS):
                    sheet_name = name if start == 0 else f"{name} {start // MAX_ROWS + 1}"
                    data.iloc[start:start + MAX_ROWS].to_excel(writer, sheet_name=sheet_name, index=False)
                    sheet = writer.sheets[sheet_name]
                    sheet.freeze_panes = "A2"
                    sheet.auto_filter.ref = sheet.dimensions
                    for index, cell in enumerate(sheet[1], 1):
                        cell.font = Font(name="Calibri", color="FFFFFF", bold=True)
                        cell.fill = PatternFill("solid", fgColor="23465F")
                        cell.alignment = Alignment(wrap_text=True, vertical="center")
                        sheet.column_dimensions[get_column_letter(index)].width = min(50, max(16, len(str(cell.value)) + 3))
                    sheet.row_dimensions[1].height = 29
                    # Tên video và nội dung chú thích luôn được ghi dưới dạng văn bản.
                    for row in sheet.iter_rows(min_row=2):
                        for cell in row:
                            if cell.data_type == "f":
                                cell.data_type = "s"
            summary = writer.sheets.get("Summary")
            if summary is not None and summary.max_row > 1:
                headers = [cell.value for cell in summary[1]]
                for index, (field, title) in enumerate(charts):
                    if field not in headers or not any(row[headers.index(field)] is not None
                                                       for row in summary.iter_rows(min_row=2, values_only=True)):
                        continue
                    col = headers.index(field) + 1
                    chart = BarChart()
                    chart.title = title
                    chart.add_data(Reference(summary, min_col=col, min_row=1, max_row=summary.max_row), titles_from_data=True)
                    chart.set_categories(Reference(summary, min_col=1, min_row=2, max_row=summary.max_row))
                    chart.legend = None
                    summary.add_chart(chart, f"A{summary.max_row + 4 + index * 16}")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
