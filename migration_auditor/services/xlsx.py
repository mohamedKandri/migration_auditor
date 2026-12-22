"""XLSX export of an audit run: summary, models and every finding."""
import io

import xlsxwriter


def build_workbook(run):
    output = io.BytesIO()
    # Values come from the audited databases: never let a string such as
    # "=HYPERLINK(...)" or "http://..." become a live formula or link
    book = xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                                        "strings_to_urls": False})
    bold = book.add_format({"bold": True})
    title = book.add_format({"bold": True, "font_size": 14})
    header = book.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "#FFFFFF",
                              "border": 1})
    pct = book.add_format({"num_format": "0.0\"%\""})
    sev_formats = {
        "error": book.add_format({"font_color": "#B42318", "bold": True}),
        "warning": book.add_format({"font_color": "#B54708", "bold": True}),
        "info": book.add_format({"font_color": "#475467"}),
    }
    area_labels = dict(run.env["migration.audit.result"]._fields["area"]
                       ._description_selection(run.env))
    data = run.get_dashboard_data(run.id)["run"]

    sheet = book.add_worksheet("Summary")
    sheet.set_column(0, 0, 26)
    sheet.set_column(1, 6, 14)
    sheet.write(0, 0, run.name, title)
    facts = [
        ("Old database", "%s (Odoo %s)" % (run.source_id.name, run.source_version or "?")),
        ("New database", "Odoo %s" % (run.target_version or "?")),
        ("Profile", run.profile_id.name),
        ("State", dict(run._fields["state"]._description_selection(run.env))[run.state]),
        ("Started", str(run.date_start or "")),
        ("Finished", str(run.date_end or "")),
        ("Overall score", data["score"] if data["score"] is not None else ""),
    ]
    for row, (label, value) in enumerate(facts, start=2):
        sheet.write(row, 0, label, bold)
        sheet.write(row, 1, value)
    row = len(facts) + 3
    for col, label in enumerate(["Area", "Score", "Checked", "Errors", "Warnings", "Info"]):
        sheet.write(row, col, label, header)
    for area in data["areas"]:
        row += 1
        sheet.write(row, 0, area["label"])
        sheet.write(row, 1, area["score"] if area["score"] is not None else "", pct)
        sheet.write_row(row, 2, [area["checked"], area["errors"], area["warnings"],
                                 area["infos"]])

    sheet = book.add_worksheet("Models")
    columns = ["Area", "Model", "State", "Checked", "Errors", "Warnings", "Info"]
    for col, label in enumerate(columns):
        sheet.write(0, col, label, header)
    sheet.set_column(0, 1, 24)
    for row, line in enumerate(run.line_ids.sorted("sequence"), start=1):
        sheet.write_row(row, 0, [area_labels.get(line.area, line.area), line.model_name,
                                 line.state, line.checked_count, line.error_count,
                                 line.warning_count, line.info_count])

    sheet = book.add_worksheet("Findings")
    columns = ["Severity", "Area", "Model", "Check", "Record", "Field", "Old value",
               "New value", "Message", "New record", "Old ID"]
    widths = [10, 14, 22, 22, 28, 18, 20, 20, 60, 26, 8]
    for col, (label, width) in enumerate(zip(columns, widths)):
        sheet.write(0, col, label, header)
        sheet.set_column(col, col, width)
    checks = dict(run.env["migration.audit.result"]._fields["check_type"]
                  ._description_selection(run.env))
    results = run.env["migration.audit.result"].search([("run_id", "=", run.id)])
    for row, result in enumerate(results, start=1):
        sheet.write(row, 0, result.severity, sev_formats[result.severity])
        sheet.write_row(row, 1, [
            area_labels.get(result.area, result.area or ""), result.model_name or "",
            checks.get(result.check_type, result.check_type), result.record_key or "",
            result.field_name or "", result.old_value or "", result.new_value or "",
            result.message,
            "%s,%s" % (result.res_model, result.res_id) if result.res_id else "",
            result.old_res_id or "",
        ])
    sheet.autofilter(0, 0, max(1, len(results)), len(columns) - 1)
    sheet.freeze_panes(1, 0)
    book.close()
    return output.getvalue()
