"""Explore how a proposed discount changes a synthetic quote."""

from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from company_analytics import euro
from company_pipeline import cents, clean_company_sales, discounted_amount, number, read_sales


EXAMPLES = Path(__file__).resolve().parents[1] / "data/examples/discount_quotes.csv"

st.set_page_config(page_title="Discount simulator", layout="wide")
st.title("Discount simulator")
st.write("Choose a synthetic job and change the discount to see how much gross profit it leaves.")

sales, _, _ = clean_company_sales(read_sales(EXAMPLES))
jobs = {f"{sale['Department']} · {sale['Product_or_Service']}": sale for sale in sales}
job = jobs[st.selectbox("Sample job", list(jobs))]
quantity = number(job["Quantity"])
unit_price = number(job["Unit_Price_EUR"])
unit_cost = number(job["Unit_Cost_EUR"])
gross = quantity * unit_price
cost = job["cost_cents"]
st.caption(
    f"Quantity {quantity:f} · Unit price {euro(cents(unit_price))} · "
    f"Unit cost {euro(cents(unit_cost))} · Full price {euro(cents(gross))}"
)

discount = st.slider("Proposed discount", 0, 100, 10, format="%d%%")
rates = list(range(101))
net_quotes = [cents(discounted_amount(gross, rate)) for rate in rates]
net = net_quotes[discount]
profit = net - cost

quote_card, cost_card, profit_card = st.columns(3)
quote_card.metric("Customer quote", euro(net))
cost_card.metric("Direct cost", euro(cost))
profit_card.metric("Estimated gross profit", euro(profit), help="Customer quote minus direct cost, before overhead.")
if profit < 0:
    st.warning(f"The quote is {euro(-profit)} below direct cost.")
elif profit == 0:
    st.info("This quote exactly covers direct cost.")

chart = go.Figure(go.Scatter(
    x=rates, y=[(value - cost) / 100 for value in net_quotes],
    mode="lines", name="Gross profit", line=dict(color="#167D74"),
    hovertemplate="%{x}% discount · €%{y:,.2f}<extra></extra>",
))
chart.add_hline(y=0, line_dash="dot", line_color="#64748b")
chart.add_scatter(
    x=[discount], y=[profit / 100], mode="markers", name="Your quote",
    marker=dict(size=12, color="#e08a24", line=dict(color="#343434", width=1)),
    hovertemplate="Your quote · %{x}% discount · €%{y:,.2f}<extra></extra>",
)
chart.update_xaxes(title_text="Discount", ticksuffix="%")
chart.update_yaxes(title_text="Estimated gross profit (€)")
chart.update_layout(height=310, margin=dict(t=10, b=0), showlegend=False)
st.plotly_chart(chart)

with st.expander("Compare with the recorded sale"):
    original_discount = number(job["Discount_Percent"])
    exact = discounted_amount(gross, original_discount)
    expected = cents(exact)
    recorded = job["net_cents"]
    st.write(
        f"At the recorded {original_discount:f}% discount, the line total is €{exact:f} "
        f"before rounding. The importer rounds to **{euro(expected)}**. "
        f"The sample records **{euro(recorded)}**."
    )
    if recorded != expected:
        st.caption(
            f"The importer keeps the recorded amount and flags the "
            f"{euro(abs(expected - recorded))} difference for review."
        )
