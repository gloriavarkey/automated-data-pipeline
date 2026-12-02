from pathlib import Path

from streamlit.testing.v1 import AppTest

from company_pipeline import clean_company_sales, read_sales


ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "pages/Discount_Simulator.py"


def test_import_preserves_one_cent_difference_on_exit_signs():
    rows = read_sales(ROOT / "data/examples/discount_quotes.csv")
    accepted, rejected, duplicates = clean_company_sales(rows)
    assert len(accepted) == 3 and not rejected and duplicates == 0
    sign = next(sale for sale in accepted if sale["Sale_ID"] == "DEMO-SIGN")
    assert sign["net_cents"] == 19_075
    assert sign["quality_warnings"] == "Net mismatch: recorded 19075, expected 19076 cents"


def test_change_discount_and_find_first_loss():
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    for rate, quote, profit in [
        (10, "€190.76", "€78.11"),
        (20, "€169.56", "€56.91"),
        (46, "€114.45", "€1.80"),
        (47, "€112.33", "-€0.32"),
        (100, "€0.00", "-€112.65"),
    ]:
        app.slider[0].set_value(rate).run()
        assert not app.exception
        assert {item.label: item.value for item in app.metric} == {
            "Customer quote": quote, "Direct cost": "€112.65", "Estimated gross profit": profit,
        }
        assert bool(app.warning) == (rate >= 47)
        assert any("€0.01 difference for review" in item.value for item in app.caption)


def test_switch_jobs_and_reach_break_even():
    app = AppTest.from_file(str(PAGE), default_timeout=20).run()
    app.selectbox[0].select("Plumbing · Copper pipe (per metre)").run()
    assert not app.exception
    assert {item.label: item.value for item in app.metric}["Direct cost"] == "€60.75"
    app.selectbox[0].select("Woodwork · Oak shelves")
    app.slider[0].set_value(40).run()
    assert not app.exception
    assert {item.label: item.value for item in app.metric}["Estimated gross profit"] == "€0.00"
    assert any("exactly covers" in item.value for item in app.info)
