"""Exercise the company importer and the Streamlit page using a temporary database."""

import csv
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, date, datetime
from io import StringIO
from pathlib import Path
from shutil import copyfile

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import company_analytics as analytics
import company_pipeline as importer


FIXTURE = Path(__file__).parent / "fixtures/company_dashboard.tsv"
PAGE = Path(__file__).resolve().parents[1] / "pages/Company_Sales.py"


@pytest.fixture
def company_db(tmp_path, monkeypatch):
    source = tmp_path / "input.tsv"
    copyfile(FIXTURE, source)
    output = tmp_path / "processed"
    database = output / "company_sales.db"
    monkeypatch.setattr(importer, "INPUT_FILE", source)
    monkeypatch.setattr(importer, "OUTPUT_DIR", output)
    monkeypatch.setattr(importer, "DATABASE_FILE", database)
    monkeypatch.setattr(analytics, "DATABASE_FILE", database)
    importer.run_pipeline()
    return database


def metrics(app):
    assert not app.exception
    return {widget.label: widget.value for widget in app.metric}


def test_company_command_accepts_selected_input(tmp_path):
    script = tmp_path / "company_pipeline.py"
    copyfile(importer.__file__, script)
    default_export = tmp_path / "data/private/company_sales.csv"
    default_export.parent.mkdir(parents=True)
    default_export.write_text("unused header\n", encoding="utf-8")
    exports = tmp_path / "exports"
    exports.mkdir()
    export = exports / "November sales.tsv"
    copyfile(FIXTURE, export)

    subprocess.run(
        [sys.executable, str(script), "--input", export.name],
        cwd=exports, check=True, timeout=30,
    )
    sales = analytics.read_sales(tmp_path / "data/processed/company/company_sales.db")
    assert sales.sale_id.tolist() == ["FIX-01", "FIX-02", "FIX-03"]
    assert sales.net_cents.sum() == 16_389
    assert default_export.read_text(encoding="utf-8") == "unused header\n"


def test_repeat_import_preserves_amounts_and_excludes_invalid_rows(company_db):
    importer.run_pipeline()
    sales = analytics.read_sales(company_db)
    assert sales.sale_id.tolist() == ["FIX-01", "FIX-02", "FIX-03"]
    assert sales.net_cents.sum() == 16_389
    assert sales.cost_cents.sum() == 10_219
    assert sales.profit_cents.sum() == 6_170
    assert sales.paid_cents.sum() == 6_500
    assert sales.outstanding_cents.sum() == 9_889
    assert sales.iloc[0].order_date.date() == date(2025, 2, 25)
    assert sales.iloc[0].city == sales.iloc[0].sales_rep == "Unknown"
    assert sales.iloc[1].city == "Klaipėda"
    assert sales.iloc[2].payment_status == "Pending"
    with (company_db.parent / "rejected_sales.csv").open(encoding="utf-8-sig", newline="") as f:
        rejected = list(csv.DictReader(f))
    assert len(rejected) == 1 and rejected[0]["Sale_ID"] == "FIX-04"


def test_all_invalid_reimport_keeps_dashboard_snapshot(company_db):
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    importer.INPUT_FILE.write_text("\n".join([lines[0], lines[-1]]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="No valid records"):
        importer.run_pipeline()
    assert analytics.read_sales(company_db).net_cents.sum() == 16_389


def test_last_successful_import_matches_snapshot(company_db):
    query = """
        SELECT imported_at_utc, input_rows, accepted_rows, duplicate_rows, rejected_rows, review_rows
        FROM company_last_import
    """
    header, *records = FIXTURE.read_text(encoding="utf-8").splitlines()
    with closing(sqlite3.connect(company_db)) as db:
        first, = db.execute(query)
        assert datetime.fromisoformat(first[0]).tzinfo == UTC
        assert first[1:] == (5, 3, 1, 1, 3)

        importer.INPUT_FILE.write_text(f"{header}\n{records[0]}\n", encoding="utf-8")
        started = datetime.now(UTC)
        importer.run_pipeline()
        latest, = db.execute(query)
        assert started <= datetime.fromisoformat(latest[0]) <= datetime.now(UTC)
        assert latest[1:] == (1, 1, 0, 0, 1)

        importer.INPUT_FILE.write_text(f"{header}\n{records[-1]}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="No valid records"):
            importer.run_pipeline()
        assert db.execute(query).fetchall() == [latest]
        assert db.execute("SELECT Sale_ID FROM company_sales").fetchall() == [("FIX-01",)]


def test_rejection_report_uses_original_record_numbers(company_db):
    rows = importer.read_sales(importer.INPUT_FILE)
    valid, invalid = rows[0], rows[-1]
    valid["Notes"] = "Valve inspection\nReturn visit"

    with importer.INPUT_FILE.open("w", encoding="utf-8", newline="") as export:
        writer = csv.DictWriter(export, fieldnames=importer.SOURCE_COLUMNS)
        writer.writeheader()
        writer.writerow(valid)
        export.write("\r\n")
        writer.writerows([valid, invalid, invalid])

    importer.run_pipeline()
    report_path = company_db.parent / "rejected_sales.csv"
    with report_path.open(encoding="utf-8-sig", newline="") as report:
        issues = list(csv.DictReader(report))
    assert issues == [
        {**invalid, "source_row": "4", "rejection_reason": "Quantity must be positive"}
    ]


def test_duplicate_sale_id_header_preserves_snapshot(company_db):
    previous_sales = analytics.read_sales(company_db)
    with FIXTURE.open(encoding="utf-8", newline="") as source:
        reader = csv.reader(source, delimiter="\t")
        header, sale = next(reader), next(reader)
    with importer.INPUT_FILE.open("w", encoding="utf-8", newline="") as export:
        writer = csv.writer(export)
        writer.writerow(header + ["Sale_ID"])
        writer.writerow(sale + ["SECOND-ID"])

    with pytest.raises(ValueError, match=r"Duplicate columns: \['Sale_ID'\]"):
        importer.run_pipeline()
    assert analytics.read_sales(company_db).equals(previous_sales)


def test_duplicate_headers_are_reported_after_trimming(tmp_path):
    export = tmp_path / "company.csv"
    export.write_text("Sale_ID,Notes, Sale_ID , Notes \n", encoding="utf-8-sig")
    with pytest.raises(ValueError, match=r"Duplicate columns: \['Notes', 'Sale_ID'\]"):
        importer.read_sales(export)


def test_reads_semicolon_delimited_company_export(tmp_path):
    with FIXTURE.open(encoding="utf-8", newline="") as source:
        sale = next(csv.DictReader(source, delimiter="\t"))
    sale["Notes"] = 'Inspect valve; use the "west" entrance, please.'

    export_path = tmp_path / "company_sales.csv"
    with export_path.open("w", encoding="utf-8-sig", newline="") as export:
        writer = csv.DictWriter(export, fieldnames=list(sale), delimiter=";")
        writer.writeheader()
        writer.writerow(sale)

    assert importer.read_sales(export_path) == [sale]


def test_monthly_totals_include_an_empty_month(company_db):
    sales = analytics.read_sales(company_db)
    totals = analytics.monthly_net_sales(sales, date(2025, 2, 25), date(2025, 5, 15))
    assert list(zip(totals.index.strftime("%Y-%m"), totals)) == [
        ("2025-02", 1674), ("2025-03", 6000), ("2025-04", 0), ("2025-05", 8715),
    ]


def test_discounts_by_department_follow_page_filters(company_db):
    sale = importer.read_sales(importer.INPUT_FILE)[0].copy()
    sale.update(Sale_ID="FIX-DISCOUNT", Product_or_Service="Test valve", Quantity="1",
                Unit_Price_EUR="100.00", Gross_Sales_EUR="100.00", Net_Sales_EUR="90.00")
    with importer.INPUT_FILE.open("a", encoding="utf-8", newline="") as export:
        csv.DictWriter(export, fieldnames=importer.SOURCE_COLUMNS, delimiter="\t").writerow(sale)
    importer.run_pipeline()

    app = AppTest.from_file(str(PAGE), default_timeout=20).run()

    def discount_table():
        assert not app.exception
        return next(table.value for table in app.dataframe if "Recorded discount" in table.value)

    assert discount_table().set_index("Department")["Recorded discount"].to_dict() == {
        "Plumbing": 11.86, "Woodwork": 4.59, "Firefighting": 0.0,
    }
    app.selectbox(key="company_product").select("Test valve").run()
    assert discount_table().to_dict("records") == [
        {"Department": "Plumbing", "Gross sales": 100.0, "Net sales": 90.0, "Recorded discount": 10.0}
    ]


def test_page_displays_last_import_time_on_reload(company_db):
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    with closing(sqlite3.connect(company_db)) as db:
        db.execute("UPDATE company_last_import SET imported_at_utc = ? WHERE id = 1",
                   ("2026-11-29T09:05:12.123456+00:00",))
        db.commit()
    app.sidebar.button[0].click().run()
    assert not app.exception
    assert "Last successful import · 2026-11-29 09:05:12 UTC" in [
        caption.value for caption in app.caption
    ]


def test_page_handles_legacy_database_without_last_import_time(company_db):
    with closing(sqlite3.connect(company_db)) as db:
        db.execute("DROP TABLE company_last_import")
        db.commit()
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    assert metrics(app)["Net sales"] == "€163.89"
    assert "Last successful import time unavailable for this database." in [
        caption.value for caption in app.caption
    ]


def test_warning_drilldown_preserves_the_recorded_amount(company_db):
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    visible = metrics(app)
    assert visible["Flagged sales"] == "3"
    assert visible["Sales with shared customer IDs"] == "2"
    assert visible["Sales with amount mismatches"] == "1"
    for issue, recorded, expected in [
        ("Gross sales mismatch", 91.74, 91.77),
        ("Net sales mismatch", 87.15, 87.18),
    ]:
        app.selectbox(key="company_warning_choice").select(issue).run()
        assert metrics(app)["Net sales"] == "€163.89"
        detail = app.dataframe[-1].value
        assert detail["Sale ID"].tolist() == ["FIX-03"]
        assert detail["Recorded (EUR)"].iloc[0] == pytest.approx(recorded)
        assert detail["Expected (EUR)"].iloc[0] == pytest.approx(expected)


def test_download_selected_review_issues(company_db, monkeypatch):
    downloads = {}
    download_button = st.download_button

    def capture_download(label, data, **options):
        downloads[options["file_name"]] = data
        return download_button(label, data, **options)

    def review_rows():
        payload = downloads["selected_review_issues.csv"].decode("utf-8-sig")
        return list(csv.DictReader(StringIO(payload)))

    monkeypatch.setattr(st, "download_button", capture_download)
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    app.multiselect(key="company_depts").set_value(["Woodwork"]).run()
    assert not app.exception
    assert [(row["Sale ID"], row["Issue"]) for row in review_rows()] == [
        ("FIX-03", "Gross sales mismatch"),
        ("FIX-03", "Missing customer ID"),
        ("FIX-03", "Net sales mismatch"),
    ]

    app.selectbox(key="company_warning_choice").select("Net sales mismatch").run()
    assert not app.exception
    row, = review_rows()
    assert row["Sale ID"] == "FIX-03"
    assert row["Issue"] == "Net sales mismatch"
    assert (row["Recorded (EUR)"], row["Expected (EUR)"], row["Difference (EUR)"]) == (
        "87.15", "87.18", "-0.03",
    )


def test_page_filters_update_finance_payments_and_quality_together(company_db):
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    assert metrics(app)["Accepted sales"] == "3"
    app.multiselect(key="company_depts").set_value(["Plumbing", "Firefighting"])
    app.date_input(key="company_dates").set_value((date(2025, 2, 25), date(2025, 3, 15)))
    app.multiselect(key="company_statuses").set_value(["Partially Paid", "Paid"]).run()
    assert metrics(app)["Net sales"] == "€76.74"
    app.selectbox(key="company_product").select("Pipe by the metre").run()
    visible = metrics(app)
    assert visible["Net sales"] == "€16.74"
    assert visible["Recorded cost"] == "€12.15"
    assert visible["Estimated gross profit"] == "€4.59"
    assert visible["Amount collected"] == "€5.00"
    assert visible["Outstanding balance"] == "€11.74"
    assert visible["Flagged sales"] == visible["Accepted sales"] == "1"
    payment_table = next(table.value for table in app.dataframe
                         if "Payment status" in table.value and "Sales" in table.value)
    assert payment_table["Payment status"].tolist() == ["Partially Paid"]
    assert payment_table["Outstanding balance"].iloc[0] == pytest.approx(11.74)
    app.multiselect(key="company_depts").set_value([]).run()
    assert not app.exception and not app.metric
    assert any("No sales match" in message.value for message in app.info)


def test_missing_database_offers_the_import_command_without_creating_a_file(tmp_path, monkeypatch):
    missing = tmp_path / "missing.db"
    monkeypatch.setattr(analytics, "DATABASE_FILE", missing)
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    assert not app.exception
    assert any("python company_pipeline.py" in block.value for block in app.code)
    assert not missing.exists()
