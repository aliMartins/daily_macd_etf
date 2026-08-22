"""
Strategy signal logic aligned with beta_MACD_v2.py.
Consumes daily_data, weekly_data, current date, and current positions;
outputs list of actions: CLOSE, SCALE_IN, OPEN_LONG, OPEN_SHORT.
"""
import pandas as pd
from datetime import datetime

from live_config import (
    POSITION_PCT,
    MAX_POSITIONS,
    STOP_LOSS_LONG,
    STOP_LOSS_SHORT,
    SCALE_IN_PCT,
    MACD_2DAY_EXIT_PCT,
    ALLOW_SHORTS,
    LONG_TICKERS,
    SHORT_TICKERS,
)


def get_weekly_context(weekly_data: dict, ticker: str, date: pd.Timestamp):
    wk = weekly_data.get(ticker)
    if wk is None:
        return None, None
    valid = wk[wk.index <= date]
    if valid.empty:
        return None, None
    row = valid.iloc[-1]
    return row.get("Weekly_MACD"), row.get("Weekly_MACD_Signal")


def _get_equity(date: pd.Timestamp, positions: list, daily_data: dict, cash: float) -> float:
    long_mv = sum(
        p["shares"] * daily_data[p["ticker"]].loc[date, "Close"]
        for p in positions
        if p["position_type"] == "long"
    )
    short_liab = sum(
        p["shares"] * daily_data[p["ticker"]].loc[date, "Close"]
        for p in positions
        if p["position_type"] == "short"
    )
    return cash + long_mv - short_liab


def generate_signals(
    date: pd.Timestamp,
    daily_data: dict,
    weekly_data: dict,
    positions: list[dict],
    cash: float,
    use_scale_in: bool = True,
) -> list[dict]:
    """
    Returns list of actions, each: {action, ticker, position_type?, shares?, reason?, price?, ...}.
    actions: OPEN_LONG, OPEN_SHORT, CLOSE, SCALE_IN.
    """
    actions = []
    positions = [p.copy() for p in positions]
    cash = float(cash)

    # ---- 1) EXITS (stop / MACD) ----
    for p in list(positions):
        ticker = p["ticker"]
        if ticker not in daily_data or date not in daily_data[ticker].index:
            continue
        df = daily_data[ticker]
        row = df.loc[date]
        macd_now = row["MACD"]
        macd_2d_pct = (row["MACD_2day_change"] / abs(macd_now)) if abs(macd_now) > 1e-8 else 0

        if p["position_type"] == "long":
            if row["Low"] <= p["stop_price"]:
                price = p["stop_price"]
                actions.append({
                    "action": "CLOSE",
                    "ticker": ticker,
                    "position_type": "long",
                    "shares": p["shares"],
                    "reason": "stop",
                    "price": price,
                })
                cash += p["shares"] * price
                positions.remove(p)
            elif macd_2d_pct < -MACD_2DAY_EXIT_PCT:
                price = float(row["Close"])
                actions.append({
                    "action": "CLOSE",
                    "ticker": ticker,
                    "position_type": "long",
                    "shares": p["shares"],
                    "reason": "macd",
                    "price": price,
                })
                cash += p["shares"] * price
                positions.remove(p)
        else:
            if row["High"] >= p["stop_price"]:
                price = p["stop_price"]
                actions.append({
                    "action": "CLOSE",
                    "ticker": ticker,
                    "position_type": "short",
                    "shares": p["shares"],
                    "reason": "stop",
                    "price": price,
                })
                cash -= p["shares"] * price
                positions.remove(p)
            elif macd_2d_pct > MACD_2DAY_EXIT_PCT:
                price = float(row["Close"])
                actions.append({
                    "action": "CLOSE",
                    "ticker": ticker,
                    "position_type": "short",
                    "shares": p["shares"],
                    "reason": "macd",
                    "price": price,
                })
                cash -= p["shares"] * price
                positions.remove(p)

    # ---- 2) SCALE-IN (long only, after 4 days, 2-day drop) ----
    if use_scale_in and SCALE_IN_PCT > 0:
        for p in list(positions):
            if p["position_type"] != "long" or p.get("scaled_in"):
                continue
            ticker = p["ticker"]
            if ticker not in daily_data or date not in daily_data[ticker].index:
                continue
            entry_dt = p.get("entry_date")
            if entry_dt is None:
                continue
            if isinstance(entry_dt, str):
                entry_dt = pd.Timestamp(entry_dt)
            if (date - entry_dt).days <= 4:
                continue
            df = daily_data[ticker]
            idx = df.index.get_loc(date)
            if idx < 2:
                continue
            if (
                df.iloc[idx]["Close"] < df.iloc[idx - 1]["Close"]
                and df.iloc[idx - 1]["Close"] < df.iloc[idx - 2]["Close"]
            ):
                add_s = int(p["shares"] * SCALE_IN_PCT)
                if add_s <= 0:
                    continue
                curr_p = float(df.iloc[idx]["Close"])
                actions.append({
                    "action": "SCALE_IN",
                    "ticker": ticker,
                    "position_type": "long",
                    "shares": add_s,
                    "reason": "scale_in",
                    "price": curr_p,
                })
                cash -= add_s * curr_p
                old_shares = p["shares"]
                p["avg_price"] = ((p["avg_price"] * old_shares) + (add_s * curr_p)) / (old_shares + add_s)
                p["shares"] = old_shares + add_s
                p["scaled_in"] = True

    # ---- 3) NEW ENTRIES (if slots free) ----
    if len(positions) >= MAX_POSITIONS:
        return actions

    # Backtest uses same equity/size_usd for all opens on this day (computed once)
    equity = _get_equity(date, positions, daily_data, cash)
    size_usd = equity * POSITION_PCT
    position_tickers = {p["ticker"] for p in positions}

    for ticker in LONG_TICKERS + (SHORT_TICKERS if ALLOW_SHORTS else []):
        if ticker in position_tickers:
            continue
        # Backtest does not break when full; it keeps iterating and only skips tickers already in positions
        if len(positions) + len([a for a in actions if a["action"] in ("OPEN_LONG", "OPEN_SHORT")]) >= MAX_POSITIONS:
            continue
        if ticker not in daily_data or date not in daily_data[ticker].index:
            continue
        row = daily_data[ticker].loc[date]
        wk_m, wk_s = get_weekly_context(weekly_data, ticker, date)
        if wk_m is None:
            continue

        # LONG
        if ticker in LONG_TICKERS and wk_m > wk_s:
            if row["MACD"] > 0 and row["MACD"] < row["MACD_Signal"] and wk_m > 0:
                continue
            if row["MACD_2day_change"] <= 0:
                continue
            if row["MACD"] > 0 and wk_m <= 0:
                continue
            close = float(row["Close"])
            shares = int(size_usd / close)
            if shares <= 0:
                continue
            actions.append({
                "action": "OPEN_LONG",
                "ticker": ticker,
                "shares": shares,
                "price": close,
            })
            position_tickers.add(ticker)

        # SHORT
        elif ALLOW_SHORTS and ticker in SHORT_TICKERS and wk_m < wk_s:
            # Use scalar float for comparisons (avoids numpy/pandas NaN/type edge cases)
            macd_d = float(row["MACD"]) if pd.notna(row.get("MACD")) else None
            sig_d = float(row["MACD_Signal"]) if pd.notna(row.get("MACD_Signal")) else None
            chg = row.get("MACD_2day_change")
            declining = chg is not None and pd.notna(chg) and float(chg) < 0
            wm, ws = float(wk_m), float(wk_s)
            dv_positive = macd_d is not None and macd_d > 0
            ds_above = (macd_d is not None and sig_d is not None and macd_d > sig_d)
            wd_positive = wm > 0
            wd_negative = wm < 0
            s1 = dv_positive and ds_above and wd_positive
            s2 = dv_positive and not ds_above and wd_negative
            s3 = dv_positive and not ds_above and wd_positive
            if (s1 or s2 or s3) and declining:
                close = float(row["Close"])
                shares = int(size_usd / close)
                if shares <= 0:
                    continue
                actions.append({
                    "action": "OPEN_SHORT",
                    "ticker": ticker,
                    "shares": shares,
                    "price": close,
                })
                position_tickers.add(ticker)

    return actions


def position_dict_for_signal(ticker: str, position_type: str, entry_date, entry_price: float, shares: int) -> dict:
    if position_type == "long":
        stop = entry_price * (1 - STOP_LOSS_LONG)
    else:
        stop = entry_price * (1 + STOP_LOSS_SHORT)
    return {
        "ticker": ticker,
        "position_type": position_type,
        "entry_date": pd.Timestamp(entry_date).strftime("%Y-%m-%d") if entry_date else None,
        "entry_price": entry_price,
        "avg_price": entry_price,
        "shares": shares,
        "stop_price": stop,
        "scaled_in": False,
    }
