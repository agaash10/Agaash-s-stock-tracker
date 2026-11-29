"""
My stock data pipeline.

Pulls daily prices for the stocks and ETFs I hold or follow, cleans them,
adds a few metrics, loads everything into SQLite, and checks the data.

Run it from the project folder:
    python src/pipeline.py
"""

import logging
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import yfinance as yf

# ---------------------------------------------------------------------------
# Settings (change these to track different stocks)
# ---------------------------------------------------------------------------

# Yahoo Finance symbols. Canadian listings need ".TO" on the end (Toronto).
# I picked SHOP.TO (the TSX listing) instead of SHOP on the Nasdaq so all my
# Canadian holdings are in CAD.
TICKERS = {
    "VDY.TO":  {"name": "Vanguard FTSE Canadian High Dividend Yield ETF", "type": "ETF",   "currency": "CAD"},
    "VFV.TO":  {"name": "Vanguard S&P 500 Index ETF",                     "type": "ETF",   "currency": "CAD"},
    "XEQT.TO": {"name": "iShares Core Equity ETF Portfolio",              "type": "ETF",   "currency": "CAD"},
    "QQC.TO":  {"name": "Invesco NASDAQ 100 Index ETF",                   "type": "ETF",   "currency": "CAD"},
    "SHOP.TO": {"name": "Shopify Inc.",                                   "type": "Stock", "currency": "CAD"},
    "NVDA":    {"name": "NVIDIA Corporation",                             "type": "Stock", "currency": "USD"},
    "MSFT":    {"name": "Microsoft Corporation",                          "type": "Stock", "currency": "USD"},
    "AMZN":    {"name": "Amazon.com Inc.",                                "type": "Stock", "currency": "USD"},
}

HISTORY_PERIOD = "1y"        # how much history to pull each run
BIG_MOVE_THRESHOLD = 3.0     # a day counts as "unusual" if it moved more than this %

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
DB_PATH = ROOT / "data" / "stocks.db"
LOG_DIR = ROOT / "logs"

LOG_DIR.mkdir(exist_ok=True)
RAW_DIR.mkdir(parents=True, exist_ok=True)

# Logging instead of print() so every run leaves a record in logs/pipeline.log
# (with timestamps), which is really useful when something breaks later.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "pipeline.log"), logging.StreamHandler()],
)
log = logging.getLogger("pipeline")


# ---------------------------------------------------------------------------
# 1. EXTRACT
# ---------------------------------------------------------------------------

def download_ticker(ticker: str) -> pd.DataFrame:
    """Download daily prices from Yahoo Finance.

    auto_adjust=True means the prices are adjusted for dividends and splits.
    That matters for returns: VDY pays a big dividend, and without adjusting,
    the price drop on the dividend date would look like a loss.
    """
    df = yf.Ticker(ticker).history(period=HISTORY_PERIOD, interval="1d", auto_adjust=True)
    # yfinance sometimes returns an empty table instead of raising an error,
    # so I treat "no rows" as a failed download too.
    if df.empty:
        raise ValueError(f"no data returned for {ticker}")
    return df.reset_index()  # turn the Date index into a normal column


def load_fallback(ticker: str) -> pd.DataFrame:
    """If the download fails, use the most recent CSV saved on an earlier run.

    The filenames start with the pull date (YYYY-MM-DD), so sorting them
    alphabetically also sorts them by date, and the last one is the newest.
    """
    safe_name = ticker.replace(".", "_")
    saved = sorted(RAW_DIR.glob(f"*_{safe_name}.csv"))
    if not saved:
        raise FileNotFoundError(f"no saved CSV to fall back on for {ticker}")
    log.warning("  using fallback file %s", saved[-1].name)
    return pd.read_csv(saved[-1])


def extract(tickers=TICKERS) -> dict:
    """Get raw data for every ticker, save it to data/raw, and return it.

    One bad ticker shouldn't stop the whole run, so each one gets its own
    try/except. If both the download and the fallback fail, it's skipped and
    the validate step will report it as missing.
    """
    today = date.today().isoformat()
    raw = {}
    for ticker in tickers:
        try:
            df = download_ticker(ticker)
            # Date first in the name so files sort by date, e.g. 2026-11-29_VFV_TO.csv
            path = RAW_DIR / f"{today}_{ticker.replace('.', '_')}.csv"
            df.to_csv(path, index=False)
            log.info("Downloaded %-8s %4d rows -> %s", ticker, len(df), path.name)
        except Exception as error:
            log.warning("Download failed for %s (%s)", ticker, error)
            try:
                df = load_fallback(ticker)
            except FileNotFoundError as fallback_error:
                log.error("  skipping %s: %s", ticker, fallback_error)
                continue
        raw[ticker] = df
    return raw


# ---------------------------------------------------------------------------
# 2. TRANSFORM
# ---------------------------------------------------------------------------

def clean_prices(raw: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Fix types and dates, drop duplicates and rows with no price."""
    df = raw.rename(columns=str.lower)[["date", "open", "high", "low", "close", "volume"]].copy()

    # Yahoo dates look like "2025-03-04 00:00:00-05:00". I only care about
    # the day, so I keep the first 10 characters. This also avoids timezone
    # problems when Toronto and US stocks are mixed together.
    df["date"] = pd.to_datetime(df["date"].astype(str).str[:10], errors="coerce")

    # Force numbers to be numbers. Anything weird (like text) becomes NaN.
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # A row without a date or a closing price is useless to me, so it goes.
    df = df.dropna(subset=["date", "close"])
    # Missing volume isn't a big deal for my analysis, so I just set it to 0.
    df["volume"] = df["volume"].fillna(0).astype(int)

    # The same date twice would double count that day; keep the last copy.
    df = df.drop_duplicates(subset=["date"], keep="last")
    df = df.sort_values("date").reset_index(drop=True)
    df.insert(0, "ticker", ticker)
    return df


def add_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """Add daily return %, moving averages and volatility.

    This expects ONE ticker, sorted by date. If tickers were mixed, the first
    day of one stock would be compared to the last day of another.
    """
    df = df.copy()
    df["daily_return_pct"] = df["close"].pct_change() * 100
    # Moving averages smooth out the daily noise so the trend is easier to see.
    # min_periods means the 30 day average stays empty until there's 30 days
    # of data, instead of showing a misleading average of only 3 days.
    df["ma_7"] = df["close"].rolling(window=7, min_periods=7).mean()
    df["ma_30"] = df["close"].rolling(window=30, min_periods=30).mean()
    # Volatility = how much the daily returns jump around (standard deviation)
    # over the last 30 days. Higher = riskier / bumpier ride.
    df["volatility_30d"] = df["daily_return_pct"].rolling(window=30, min_periods=30).std()
    return df


def flag_big_moves(df: pd.DataFrame, threshold: float = BIG_MOVE_THRESHOLD) -> pd.DataFrame:
    """Mark days where the price moved more than `threshold` % up OR down.

    abs() is there because a -4% day is just as "unusual" as a +4% day.
    """
    df = df.copy()
    df["big_move"] = (df["daily_return_pct"].abs() > threshold).astype(int)
    return df


def transform(raw: dict) -> pd.DataFrame:
    """Clean each ticker on its own, add metrics, then stack them together."""
    frames = []
    for ticker, raw_df in raw.items():
        df = clean_prices(raw_df, ticker)
        df = add_metrics(df)
        df = flag_big_moves(df)
        log.info("Transformed %-8s %4d rows, %d big move days",
                 ticker, len(df), df["big_move"].sum())
        frames.append(df)
    combined = pd.concat(frames, ignore_index=True)
    combined["date"] = combined["date"].dt.strftime("%Y-%m-%d")  # SQLite stores dates as text
    return combined


# ---------------------------------------------------------------------------
# 3. LOAD
# ---------------------------------------------------------------------------

CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS tickers (
    ticker    TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    type      TEXT NOT NULL,      -- 'ETF' or 'Stock'
    currency  TEXT NOT NULL       -- 'CAD' or 'USD'
);

CREATE TABLE IF NOT EXISTS daily_prices (
    ticker            TEXT NOT NULL,
    date              TEXT NOT NULL,     -- YYYY-MM-DD
    open              REAL,
    high              REAL,
    low               REAL,
    close             REAL NOT NULL,
    volume            INTEGER,
    daily_return_pct  REAL,
    ma_7              REAL,
    ma_30             REAL,
    volatility_30d    REAL,
    big_move          INTEGER NOT NULL DEFAULT 0,
    -- One row per ticker per day. This is what stops duplicates.
    PRIMARY KEY (ticker, date),
    FOREIGN KEY (ticker) REFERENCES tickers (ticker)
);
"""

# "Upsert": insert the row, but if that ticker + date already exists, update
# it instead. This is what makes the load safe to run again and again:
# running it twice gives the same table, not double the rows.
UPSERT_PRICE = """
INSERT INTO daily_prices (ticker, date, open, high, low, close, volume,
                          daily_return_pct, ma_7, ma_30, volatility_30d, big_move)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (ticker, date) DO UPDATE SET
    open = excluded.open, high = excluded.high, low = excluded.low,
    close = excluded.close, volume = excluded.volume,
    daily_return_pct = excluded.daily_return_pct, ma_7 = excluded.ma_7,
    ma_30 = excluded.ma_30, volatility_30d = excluded.volatility_30d,
    big_move = excluded.big_move;
"""

PRICE_COLUMNS = ["ticker", "date", "open", "high", "low", "close", "volume",
                 "daily_return_pct", "ma_7", "ma_30", "volatility_30d", "big_move"]


def load(df: pd.DataFrame, db_path: Path = DB_PATH) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")  # SQLite has these OFF by default
        conn.executescript(CREATE_TABLES)

        # Parent table first, otherwise the foreign key would reject the prices.
        for ticker in df["ticker"].unique():
            info = TICKERS.get(ticker, {"name": ticker, "type": "Unknown", "currency": "Unknown"})
            conn.execute(
                """INSERT INTO tickers (ticker, name, type, currency) VALUES (?, ?, ?, ?)
                   ON CONFLICT (ticker) DO UPDATE SET
                       name = excluded.name, type = excluded.type, currency = excluded.currency""",
                (ticker, info["name"], info["type"], info["currency"]),
            )

        # sqlite3 doesn't understand pandas' NaN, so turn NaN into None (= NULL).
        rows = df[PRICE_COLUMNS].astype(object).where(df[PRICE_COLUMNS].notna(), None)
        conn.executemany(UPSERT_PRICE, rows.values.tolist())
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
        log.info("Loaded %d rows (daily_prices now has %d rows in total)", len(df), total)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. VALIDATE
# ---------------------------------------------------------------------------

def validate(df: pd.DataFrame, db_path: Path = DB_PATH) -> bool:
    """Check what actually ended up in the database and write a report.

    Returns True if every check passed.
    """
    conn = sqlite3.connect(db_path)
    checks = []  # (check name, passed?, details)

    # Every ticker I asked for should have data.
    loaded = {row[0] for row in conn.execute("SELECT DISTINCT ticker FROM daily_prices")}
    missing = sorted(set(TICKERS) - loaded)
    checks.append(("All tickers have data", not missing, f"missing: {missing}" if missing else f"{len(loaded)} of {len(TICKERS)}"))

    # Prices can't be zero or negative.
    bad = conn.execute("""SELECT COUNT(*) FROM daily_prices
                          WHERE close <= 0 OR open < 0 OR high < 0 OR low < 0""").fetchone()[0]
    checks.append(("No negative or zero prices", bad == 0, f"{bad} bad rows"))

    # The primary key should prevent this, but I check anyway in case the
    # table was ever created without it.
    dups = conn.execute("""SELECT COUNT(*) FROM (SELECT ticker, date FROM daily_prices
                           GROUP BY ticker, date HAVING COUNT(*) > 1)""").fetchone()[0]
    checks.append(("No duplicate ticker + date rows", dups == 0, f"{dups} duplicates"))

    # Row counts match: every row from this run should be in the database.
    # (The DB can have MORE rows than this run, because older days from past
    # runs stay in there. So I only count the dates this run covered.)
    for ticker, group in df.groupby("ticker"):
        in_db = conn.execute(
            "SELECT COUNT(*) FROM daily_prices WHERE ticker = ? AND date BETWEEN ? AND ?",
            (ticker, group["date"].min(), group["date"].max()),
        ).fetchone()[0]
        checks.append((f"Row count matches for {ticker}", in_db == len(group),
                       f"{len(group)} transformed, {in_db} in database"))

    # Missing trading days: markets are closed on weekends and holidays, so a
    # gap of up to 4 days is normal (like Friday -> Tuesday on a long weekend).
    # A gap of more than 5 calendar days probably means data is missing.
    prices = pd.read_sql_query("SELECT ticker, date FROM daily_prices ORDER BY ticker, date", conn)
    conn.close()
    prices["date"] = pd.to_datetime(prices["date"])
    prices["gap_days"] = prices.groupby("ticker")["date"].diff().dt.days
    gaps = prices[prices["gap_days"] > 5]
    detail = "none" if gaps.empty else ", ".join(
        f"{r.ticker} before {r.date:%Y-%m-%d} ({int(r.gap_days)} days)" for r in gaps.itertuples())
    checks.append(("No missing trading days (gaps over 5 days)", gaps.empty, detail))

    # Build the report, print it, and save a timestamped copy in logs/.
    passed = sum(ok for _, ok, _ in checks)
    lines = [f"DATA QUALITY REPORT  {datetime.now():%Y-%m-%d %H:%M:%S}", "=" * 72]
    lines += [f"[{'PASS' if ok else 'FAIL'}] {name:<42} {details}" for name, ok, details in checks]
    lines += ["=" * 72, f"{passed} passed, {len(checks) - passed} failed"]
    report = "\n".join(lines)
    print("\n" + report + "\n")

    report_path = LOG_DIR / f"quality_report_{datetime.now():%Y%m%d_%H%M%S}.txt"
    report_path.write_text(report + "\n")
    log.info("Quality report saved to %s", report_path.relative_to(ROOT))
    return passed == len(checks)


# ---------------------------------------------------------------------------
# Run everything in order
# ---------------------------------------------------------------------------

def run_pipeline() -> bool:
    log.info("===== Pipeline started =====")
    raw = extract()
    if not raw:
        # Nothing downloaded and no fallback files: stop instead of crashing later.
        log.error("No data for any ticker, stopping.")
        return False
    df = transform(raw)
    load(df)
    all_passed = validate(df)
    log.info("===== Pipeline finished (%s) =====", "all checks passed" if all_passed else "SOME CHECKS FAILED")
    return all_passed


if __name__ == "__main__":
    import sys
    # Exit code 1 when checks fail, so a scheduler (or me) can tell it went wrong.
    sys.exit(0 if run_pipeline() else 1)
