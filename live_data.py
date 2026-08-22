"""
Fetch daily/weekly data via yfinance and compute MACD.
Supports "incomplete" daily bar (e.g. at 15:58 ET) by using latest available OHLC for today.
"""
import pandas as pd
import yfinance as yf
from datetime import datetime, timedelta
import pytz

from live_config import (
    LONG_TICKERS,
    SHORT_TICKERS,
    MACD_FAST,
    MACD_SLOW,
    MACD_SIGNAL,
)


def _flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def calculate_macd(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["Close"] = pd.to_numeric(df["Close"], errors="coerce")
    exp1 = df["Close"].ewm(span=MACD_FAST, adjust=False).mean()
    exp2 = df["Close"].ewm(span=MACD_SLOW, adjust=False).mean()
    df["MACD"] = exp1 - exp2
    df["MACD_Signal"] = df["MACD"].ewm(span=MACD_SIGNAL, adjust=False).mean()
    df["MACD_2day_change"] = df["MACD"] - df["MACD"].shift(2)
    return df


def calculate_weekly_macd(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["Close"] = pd.to_numeric(df["Close"], errors="coerce")
    exp1 = df["Close"].ewm(span=MACD_FAST, adjust=False).mean()
    exp2 = df["Close"].ewm(span=MACD_SLOW, adjust=False).mean()
    df["Weekly_MACD"] = exp1 - exp2
    df["Weekly_MACD_Signal"] = df["Weekly_MACD"].ewm(span=MACD_SIGNAL, adjust=False).mean()
    return df


def _all_tickers():
    return list(set(LONG_TICKERS + SHORT_TICKERS))


def fetch_daily_and_weekly(
    as_of_date: datetime | None = None,
    include_today_incomplete: bool = True,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """
    Fetch daily and weekly OHLC for all tickers, compute MACD.
    as_of_date: date to treat as "today" (default: now ET).
    include_today_incomplete: if True, ensure the latest daily bar includes today (incomplete).
    """
    et = pytz.timezone("America/New_York")
    if as_of_date is None:
        as_of_date = datetime.now(et)
    if as_of_date.tzinfo is None:
        as_of_date = et.localize(as_of_date)
    # Request enough history for MACD (need ~35+ bars)
    start = (as_of_date - timedelta(days=400)).strftime("%Y-%m-%d")
    end = (as_of_date + timedelta(days=2)).strftime("%Y-%m-%d")

    daily_data = {}
    weekly_data = {}

    for ticker in _all_tickers():
        try:
            daily = yf.download(
                ticker,
                start=start,
                end=end,
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            daily = _flatten_columns(daily)
            if daily.empty or len(daily) < 30:
                continue
            daily.index = pd.to_datetime(daily.index).tz_localize(None)
            daily = calculate_macd(daily)

            weekly = yf.download(
                ticker,
                start=start,
                end=end,
                interval="1wk",
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            weekly = _flatten_columns(weekly)
            if weekly.empty or len(weekly) < 5:
                continue
            weekly.index = pd.to_datetime(weekly.index).tz_localize(None)
            weekly = calculate_weekly_macd(weekly)

            daily_data[ticker] = daily
            weekly_data[ticker] = weekly
        except Exception as e:
            print(f"Warning: {ticker} fetch failed: {e}")
            continue

    return daily_data, weekly_data


def get_latest_daily_bar_date(daily_data: dict[str, pd.DataFrame]) -> pd.Timestamp | None:
    """Return the latest date present across all daily DataFrames (the 'current' bar date)."""
    if not daily_data:
        return None
    return max(df.index.max() for df in daily_data.values())


def get_common_latest_daily_bar_date(daily_data: dict[str, pd.DataFrame]) -> pd.Timestamp | None:
    """Return the latest date that EVERY ticker has data for. Use this so no ticker is skipped for missing date."""
    if not daily_data:
        return None
    return min(df.index.max() for df in daily_data.values())
