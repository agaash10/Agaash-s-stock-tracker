# Stock Data Pipeline and Tracker

A small Python project that pulls daily prices for the stocks and ETFs I hold or follow, cleans them, calculates a few metrics, stores everything in a SQLite database, checks the data quality, and makes some charts.

I built it to learn the basics of data engineering (extract, transform, load) using something I actually care about: my own investments.

![Total return by ticker](outputs/total_return_by_ticker.png)

## What it tracks

| Ticker | What it is | Currency |
|---|---|---|
| VDY.TO | Vanguard FTSE Canadian High Dividend Yield ETF | CAD |
| VFV.TO | Vanguard S&P 500 Index ETF | CAD |
| XEQT.TO | iShares Core Equity ETF Portfolio | CAD |
| QQC.TO | Invesco NASDAQ 100 Index ETF | CAD |
| SHOP.TO | Shopify | CAD |
| NVDA | NVIDIA | USD |
| MSFT | Microsoft | USD |
| AMZN | Amazon | USD |

**Why these:** [write a sentence or two in your own words, e.g. which ones you hold, which you're watching, and why]

## What it does

1. **Extract:** downloads about 1 year of daily prices for each ticker with `yfinance` and saves the raw data to `data/raw/` with the date in the filename. If a download fails, it uses the most recent CSV saved on an earlier run.
2. **Transform:** using pandas, it:
   * cleans the data: fixes dates and types, removes duplicate days, and drops rows with no price;
   * calculates the daily return %, 7 day and 30 day moving averages, and 30 day volatility (rolling standard deviation of daily returns);
   * flags days where the price moved more than 3%.
3. **Load:** saves everything into SQLite with two tables, `tickers` and `daily_prices`, linked by a foreign key. It uses an "upsert", so running it again updates rows instead of duplicating them.
4. **Validate:** checks the database (all tickers present, no negative prices, no duplicates, row counts match, no big gaps in trading days), prints a PASS/FAIL report, and saves it to `logs/` with a timestamp.
5. **Analyze:** runs SQL queries for the best and worst day per ticker, average monthly return, and most volatile ticker, then saves two charts to `outputs/`.

```
yfinance  ──>  data/raw/*.csv  ──>  clean + metrics (pandas)  ──>  data/stocks.db (SQLite)
   │  (fallback: last saved CSV)                                        │
   └────────────────────────────────────────────────────────────>  quality report (logs/)
                                                                        │
                                                         SQL analysis + charts (outputs/)
```

## How to run it

You need Python 3.10 or newer and an internet connection (for the download).

```bash
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

python src/pipeline.py            # extract, transform, load, validate
python src/analysis.py            # SQL results + charts
pytest                            # run the tests
```

To track different stocks, edit the `TICKERS` list at the top of `src/pipeline.py`. Canadian listings need `.TO` at the end.

## Project structure

```
data/raw/            raw CSVs from each download (not committed)
data/stocks.db       SQLite database (not committed)
logs/                pipeline.log and timestamped quality reports
outputs/             charts
src/pipeline.py      extract(), transform(), load(), validate(), run_pipeline()
src/analysis.py      SQL queries and charts
tests/               pytest tests for the transform functions
```

## Tools used

Python, pandas, yfinance, SQLite (`sqlite3`), SQL, matplotlib, pytest, Python's `logging` module, Git.

## Some decisions I made

* **Adjusted prices:** I use prices adjusted for dividends and splits. Otherwise, VDY's dividend payments would show up as fake losses.
* **Percentages, not dollars:** the comparisons use % returns because some tickers are in CAD and some are in USD.
* **One ticker at a time in transform:** returns and moving averages are calculated per ticker. That way one stock's numbers never get mixed into another's.
* **Gap check of more than 5 days:** markets close on weekends and holidays, so gaps of up to 4 days are normal.

## What I learned

* How extract, transform and load fit together, and why each step is its own function.
* How a primary key on (ticker, date) plus an upsert makes a load safe to run again.
* That SQLite doesn't enforce foreign keys unless you turn them on.
* Window functions (`ROW_NUMBER`, `LAG`) for monthly returns.
* That yfinance can return an empty table instead of raising an error, so "no rows" has to be treated as a failure.
* [add something that went wrong for you and how you fixed it]

## Limitations and future ideas

* It's run by hand. I could schedule it to run every day after the market closes.
* It re-downloads a full year each time. It could fetch only the days since the last run.
* It doesn't convert USD to CAD, so dollar amounts can't be compared across currencies.
* I'd like to add my actual holdings (number of shares) to track portfolio value over time.
* I could add more tests, for example for the load step using a temporary database.
