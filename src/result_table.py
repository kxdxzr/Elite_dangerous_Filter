"""Shared result tree and CSV rendering. Callers own headers and row semantics."""
import csv
from tkinter import filedialog, messagebox

from export_metadata import write_csv_provenance


def replace_rows(tree, records):
    tree.render_rows(records, first_id=0)


def export_csv(parent, language, table, *, protect_formulas=False, **provenance):
    path = filedialog.asksaveasfilename(parent=parent, defaultextension='.csv', filetypes=[('CSV', '*.csv')])
    if not path:
        return
    try:
        headers, records = table()
        with open(path, 'w', newline='', encoding='utf-8-sig') as file:
            writer = csv.writer(file)
            write_csv_provenance(writer, len(headers), language, **provenance)
            writer.writerow(headers)
            for values in records:
                if protect_formulas:
                    values = ["'" + value if isinstance(value, str) and value != '-' and
                              value.lstrip().startswith(('=', '+', '-', '@')) else value for value in values]
                writer.writerow(values)
    except OSError as exc:
        messagebox.showerror('导出失败', str(exc), parent=parent)
