"""
Analysis: run SQL queries on the database and make two charts.

Run this AFTER the pipeline:
    python src/analysis.py
"""

import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # just save the charts to files, don't open windows
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "stocks.db"
OUTPUT_DIR = ROOT / "outputs"

CHART_TICKER = "SHOP.TO"  # which stock gets the price + moving average chart

# ---------------------------------------------------------------------------
# SQL queries
# ---------------------------------------------------------------------------

# Best and worst day for each ticker.
# The subquery finds each ticker's highest and lowest return, then I join
# back to get the date it happened on.
BEST_WORST_DAYS = """
SELECT p.ticker,
       MAX(CASE WHEN p.daily_return_pct = x.best  THEN p.date END) AS best_day,
       ROUND(x.best, 2)  AS best_return_pct,
       MAX(CASE WHEN p.daily_return_pct = x.worst THEN p.date END) AS worst_day,
       ROUND(x.worst, 2) AS worst_return_pct
FROM daily_prices p
JOIN (SELECT ticker,
             MAX(daily_return_pct) AS best,
             MIN(daily_return_pct) AS worst
      FROM daily_prices
      GROUP BY ticker) x ON x.ticker = p.ticker
GROUP BY p.ticker
ORDER BY p.ticker;
"""

# Average monthly return.
# Step 1 (month_end): find the closing price on the LAST trading day of each
#   month. ROW_NUMBER numbers the days in each month from newest to oldest,
#   so row 1 is the last day.
# Step 2 (monthly): compare each month end to the previous month end with
#   LAG(), which grabs the value from the row before.
# Step 3: average those monthly returns per ticker.
AVG_MONTHLY_RETURN = """
WITH month_end AS (
    SELECT ticker, substr(date, 1, 7) AS month, close,
           ROW_NUMBER() OVER (PARTITION BY ticker, substr(date, 1, 7)
                              ORDER BY date DESC) AS rn
    FROM daily_prices
),
monthly AS (
    SELECT ticker, month,
           (close / LAG(close) OVER (PARTITION BY ticker ORDER BY month) - 1) * 100
               AS monthly_return_pct
    FROM month_end
    WHERE rn = 1
)
SELECT t.ticker, t.type,
       COUNT(m.monthly_return_pct)          AS months,
       ROUND(AVG(m.monthly_return_pct), 2)  AS avg_monthly_return_pct,
       ROUND(MAX(m.monthly_return_pct), 2)  AS best_month_pct,
       ROUND(MIN(m.monthly_return_pct), 2)  AS worst_month_pct
FROM monthly m
JOIN tickers t ON t.ticker = m.ticker
WHERE m.monthly_return_pct IS NOT NULL   -- the first month has nothing to compare to
GROUP BY t.ticker, t.type
ORDER BY avg_monthly_return_pct DESC;
"""

# Most volatile ticker: average of the 30 day volatility I calculated in the
# pipeline, plus how many "big move" days each one had.
MOST_VOLATILE = """
SELECT t.ticker, t.name,
       ROUND(AVG(p.volatility_30d), 2) AS avg_volatility_30d,
       SUM(p.big_move)                 AS big_move_days
FROM daily_prices p
JOIN tickers t ON t.ticker = p.ticker
GROUP BY t.ticker, t.name
ORDER BY avg_volatility_30d DESC;
"""

# Total return from the first to the last day in the database (for chart 2).
TOTAL_RETURN = """
SELECT p.ticker, t.currency,
       ROUND((last.close / first.close - 1) * 100, 2) AS total_return_pct
FROM (SELECT ticker, MIN(date) AS first_date, MAX(date) AS last_date
      FROM daily_prices GROUP BY ticker) p
JOIN daily_prices first ON first.ticker = p.ticker AND first.date = p.first_date
JOIN daily_prices last  ON last.ticker  = p.ticker AND last.date  = p.last_date
JOIN tickers t ON t.ticker = p.ticker
ORDER BY total_return_pct DESC;
"""


def run_query(conn, title: str, sql: str) -> pd.DataFrame:
    df = pd.read_sql_query(sql, conn)
    print(f"\n{title}\n" + "-" * len(title))
    print(df.to_string(index=False))
    return df


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def tidy(ax, title: str, subtitle: str):
    """Shared styling so both charts look consistent and uncluttered."""
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold", pad=20)
    ax.text(0, 1.02, subtitle, transform=ax.transAxes, fontsize=9, color="#666666")
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    ax.tick_params(colors="#666666")
    ax.grid(axis="y", color="#e6e6e6")
    ax.set_axisbelow(True)


def chart_price_with_averages(conn, ticker: str):
    df = pd.read_sql_query(
        "SELECT date, close, ma_7, ma_30 FROM daily_prices WHERE ticker = ? ORDER BY date",
        conn, params=(ticker,), parse_dates=["date"])
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(df["date"], df["close"], color="#257de0", linewidth=1.6, label="Close")
    ax.plot(df["date"], df["ma_7"], color="#f47230", linewidth=1.4, label="7 day average")
    ax.plot(df["date"], df["ma_30"], color="#00a888", linewidth=1.8, label="30 day average")
    tidy(ax, f"{ticker} price with moving averages",
         "Daily close (adjusted for dividends and splits)")
    ax.legend(frameon=False, loc="upper left")
    fig.tight_layout()
    path = OUTPUT_DIR / f"price_moving_averages_{ticker.replace('.', '_')}.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def chart_total_returns(df: pd.DataFrame):
    df = df.sort_values("total_return_pct")
    fig, ax = plt.subplots(figsize=(10, 5))
    bars = ax.barh(df["ticker"], df["total_return_pct"], color="#257de0", height=0.6)
    ax.axvline(0, color="#999999", linewidth=0.8)  # so gains and losses are easy to tell apart
    for bar, value in zip(bars, df["total_return_pct"]):
        ax.text(value, bar.get_y() + bar.get_height() / 2, f" {value:+.1f}% ",
                va="center", ha="left" if value >= 0 else "right", fontsize=9, color="#333333")
    tidy(ax, "Total return by ticker",
         "First to last day in the database, in each ticker's own currency")
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color="#e6e6e6")
    ax.spines["left"].set_visible(False)
    # Leave room on both sides so the % labels don't run into the edges.
    low, high = df["total_return_pct"].min(), df["total_return_pct"].max()
    ax.set_xlim(min(low, 0) * 1.3 - 1, max(high, 0) * 1.15 + 1)
    fig.tight_layout()
    path = OUTPUT_DIR / "total_return_by_ticker.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def main():
    if not DB_PATH.exists():
        print("No database yet. Run `python src/pipeline.py` first.")
        return
    OUTPUT_DIR.mkdir(exist_ok=True)
    pd.set_option("display.width", 120)

    conn = sqlite3.connect(DB_PATH)
    try:
        run_query(conn, "Best and worst day per ticker", BEST_WORST_DAYS)
        run_query(conn, "Average monthly return", AVG_MONTHLY_RETURN)
        run_query(conn, "Most volatile tickers", MOST_VOLATILE)
        totals = run_query(conn, "Total return over the period", TOTAL_RETURN)

        print("\nCharts saved:")
        print(" ", chart_price_with_averages(conn, CHART_TICKER).relative_to(ROOT))
        print(" ", chart_total_returns(totals).relative_to(ROOT))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
