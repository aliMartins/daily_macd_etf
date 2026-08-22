"""
Live automation: run at 15:58 ET (signal + place orders) and 16:15 ET (check + EOD report).
Usage:
  python run_live_bot.py --at-1558   # 2 min before close: fetch data, signals, send orders to IB
  python run_live_bot.py --at-1615   # After close: verify, EOD report (unrealized + realized PnL)
"""
import argparse
import json
import os
import sys
from datetime import datetime
import pytz
import pandas as pd

# Ensure project root on path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from live_config import (
    INITIAL_CAPITAL,
    STATE_FILE,
    REPORTS_DIR,
    SCALE_IN_PCT,
    LONG_TICKERS,
    SHORT_TICKERS,
    STOP_LOSS_LONG,
    STOP_LOSS_SHORT,
)
from live_data import fetch_daily_and_weekly, get_latest_daily_bar_date, get_common_latest_daily_bar_date
from live_signals import generate_signals, position_dict_for_signal, get_weekly_context
from live_ib import (
    connect,
    disconnect,
    get_net_liquidation,
    get_positions as ib_get_positions,
    get_open_orders,
    place_order_close_long,
    place_order_close_short,
    place_order_open_long,
    place_order_open_short,
    place_stop_loss_long,
    place_stop_loss_short,
    cancel_open_stop_orders_for_symbol,
)
from live_state import load_state, save_state, append_order_placed, append_realized_pnl
from telegram_logger import capture_and_send


def _et_now():
    return datetime.now(pytz.timezone("America/New_York"))


def _print_ticker_macd_summary(daily_data: dict, weekly_data: dict, current_date: pd.Timestamp):
    """Print for all tickers: ticker, price, D0 (MACD - MACD@d-2), D1 (daily MACD sign), D2 (daily vs signal), W1 (weekly MACD sign), W2 (weekly vs signal)."""
    tickers = sorted(set(LONG_TICKERS + SHORT_TICKERS))
    rows = []
    for ticker in tickers:
        if ticker not in daily_data or current_date not in daily_data[ticker].index:
            rows.append((ticker, None, "N/A", "-", "-", "-", "-"))
            continue
        row = daily_data[ticker].loc[current_date]
        price = float(row["Close"])
        d0_raw = row.get("MACD_2day_change")  # current MACD - MACD at d-2
        try:
            D0 = f"{float(d0_raw):.4f}" if d0_raw is not None and pd.notna(d0_raw) else "N/A"
        except (TypeError, ValueError):
            D0 = "N/A"
        macd_d = row.get("MACD")
        signal_d = row.get("MACD_Signal")
        D1 = "Positive" if (macd_d is not None and float(macd_d) > 0) else "Negative"
        D2 = "Above" if (macd_d is not None and signal_d is not None and float(macd_d) > float(signal_d)) else "Below"
        wk_m, wk_s = get_weekly_context(weekly_data, ticker, current_date)
        if wk_m is None or wk_s is None:
            W1, W2 = "-", "-"
        else:
            W1 = "Positive" if float(wk_m) > 0 else "Negative"
            W2 = "Above" if float(wk_m) > float(wk_s) else "Below"
        rows.append((ticker, price, D0, D1, D2, W1, W2))
    print("\n--- Tickers: Price, D0 (MACD - MACD@d-2), D1 (daily MACD), D2 (daily vs signal), W1 (weekly MACD), W2 (weekly vs signal) ---")
    print(f"  {'Ticker':<6}  {'Price':>10}  {'D0':>10}  {'D1':>8}  {'D2':>5}  {'W1':>8}  {'W2':>5}")
    print("  " + "-" * 62)
    for (ticker, price, d0, d1, d2, w1, w2) in rows:
        price_str = f"{price:.2f}" if price is not None else "N/A"
        print(f"  {ticker:<6}  {price_str:>10}  {d0:>10}  {d1:>8}  {d2:>5}  {w1:>8}  {w2:>5}")
    print()


def _strategy_tickers():
    """Tickers this strategy is allowed to have positions in (for filtering)."""
    return set(LONG_TICKERS) | set(SHORT_TICKERS)


def _positions_from_ib_and_state(ib_positions: list, state: dict) -> list[dict]:
    """Merge IB positions with state (entry_date, stop_price, scaled_in).
    Only includes positions whose ticker is in LONG_TICKERS or SHORT_TICKERS.
    Other account positions are ignored and do NOT use strategy slots (MAX_POSITIONS).
    """
    strategy = _strategy_tickers()
    state_by_ticker = {p["ticker"]: p for p in state.get("positions", [])}
    out = []
    for p in ib_positions:
        if p["ticker"] not in strategy:
            continue
        ticker = p["ticker"]
        st = state_by_ticker.get(ticker, {})
        entry_price = st.get("avg_price") or st.get("entry_price") or p["avg_cost"]
        from live_config import STOP_LOSS_LONG, STOP_LOSS_SHORT
        if p["position_type"] == "long":
            stop = entry_price * (1 - STOP_LOSS_LONG)
        else:
            stop = entry_price * (1 + STOP_LOSS_SHORT)
        out.append({
            "ticker": ticker,
            "position_type": p["position_type"],
            "entry_date": st.get("entry_date"),
            "entry_price": entry_price,
            "avg_price": p["avg_cost"] or entry_price,
            "shares": p["shares"],
            "stop_price": stop,
            "scaled_in": st.get("scaled_in", False),
        })
    return out


def run_at_1558():
    et = _et_now()
    print(f"[{et.isoformat()}] Running 15:58 cycle (pre-close signals + orders)")

    state = load_state()
    daily_data, weekly_data = fetch_daily_and_weekly(as_of_date=et)
    if not daily_data:
        print("ERROR: No daily data fetched.")
        return

    # Use a date that every ticker has so no ticker is skipped in signal generation (e.g. BND can be one bar behind SPY)
    current_date = get_common_latest_daily_bar_date(daily_data)
    if current_date is None:
        print("ERROR: No bar date.")
        return
    current_date = current_date.normalize()

    _print_ticker_macd_summary(daily_data, weekly_data, current_date)

    ib = connect()
    try:
        equity_raw = get_net_liquidation(ib)
        if equity_raw <= 0:
            equity_raw = INITIAL_CAPITAL
        # Cap strategy sizing at INITIAL_CAPITAL (30k); other account equity is ignored for position size
        strategy_equity = min(equity_raw, INITIAL_CAPITAL)
        ib_pos = ib_get_positions(ib)
        positions = _positions_from_ib_and_state(ib_pos, state)
        cash = strategy_equity - sum(
            p["shares"] * (daily_data.get(p["ticker"], {}).loc[current_date, "Close"] if p["ticker"] in daily_data and current_date in daily_data[p["ticker"]].index else p["avg_price"])
            for p in positions if p["position_type"] == "long"
        ) + sum(
            p["shares"] * (daily_data.get(p["ticker"], {}).loc[current_date, "Close"] if p["ticker"] in daily_data and current_date in daily_data[p["ticker"]].index else p["avg_price"])
            for p in positions if p["position_type"] == "short"
        )
    finally:
        disconnect(ib)

    # Use state positions with correct shares from IB for signal generation
    positions_for_signal = []
    for p in positions:
        ed = p.get("entry_date")
        if ed is not None:
            ed = pd.Timestamp(ed) if not isinstance(ed, pd.Timestamp) else ed
        else:
            ed = current_date
        positions_for_signal.append({**p, "entry_date": ed})
    signals = generate_signals(current_date, daily_data, weekly_data, positions_for_signal, cash, use_scale_in=True)

    if not signals:
        print("No signals. State saved (no new orders).")
        state["last_run_1558"] = et.isoformat()
        state["equity_at_start_of_day"] = equity_raw
        save_state(state)
        return

    print(f"Signals: {len(signals)}")
    for s in signals:
        print(f"  {s['action']} {s.get('ticker','')} {s.get('shares',0)} @ {s.get('price','')} ({s.get('reason','')})")

    # Build next state positions: remove closed, add opened/scaled
    next_positions = [p for p in state.get("positions", [])]
    # Remove any we're closing
    close_tickers = {s["ticker"] for s in signals if s["action"] == "CLOSE"}
    next_positions = [p for p in next_positions if p["ticker"] not in close_tickers]

    ib = connect()
    orders_result = []
    try:
        for s in signals:
            action = s["action"]
            ticker = s["ticker"]
            shares = s["shares"]
            if action == "CLOSE":
                if s["position_type"] == "long":
                    res = place_order_close_long(ib, ticker, shares)
                else:
                    res = place_order_close_short(ib, ticker, shares)
                print(f"  Order: {action} {ticker} {shares} -> {res.get('status')} {res.get('fill_price')}")
                exit_price = res.get("fill_price") or s.get("price")
                pos = next((p for p in positions if p["ticker"] == ticker), None)
                if pos and exit_price is not None:
                    if s["position_type"] == "long":
                        pnl = (exit_price - pos["avg_price"]) * shares
                    else:
                        pnl = (pos["avg_price"] - exit_price) * shares
                    append_realized_pnl(state, {"ticker": ticker, "position_type": s["position_type"], "shares": shares, "entry_price": pos["avg_price"], "exit_price": exit_price, "pnl": pnl, "reason": s.get("reason", "close")})
            elif action == "OPEN_LONG":
                res = place_order_open_long(ib, ticker, shares)
                print(f"  Order: {action} {ticker} {shares} -> {res.get('status')} {res.get('fill_price')}")
                fill = res.get("fill_price") or s.get("price")
                entry = float(fill) if fill else float(s.get("price", 0))
                next_positions.append({"ticker": ticker, "position_type": "long", "entry_date": current_date.strftime("%Y-%m-%d"), "avg_price": fill or 0, "shares": shares, "scaled_in": False})
                if entry > 0:
                    sl = place_stop_loss_long(ib, ticker, shares, entry)
                    print(f"  Stop: LONG {ticker} {shares} @ {entry * (1 - STOP_LOSS_LONG):.2f} -> {sl.get('status')}")
            elif action == "OPEN_SHORT":
                res = place_order_open_short(ib, ticker, shares)
                print(f"  Order: {action} {ticker} {shares} -> {res.get('status')} {res.get('fill_price')}")
                fill = res.get("fill_price") or s.get("price")
                entry = float(fill) if fill else float(s.get("price", 0))
                next_positions.append({"ticker": ticker, "position_type": "short", "entry_date": current_date.strftime("%Y-%m-%d"), "avg_price": fill or 0, "shares": shares, "scaled_in": False})
                if entry > 0:
                    sl = place_stop_loss_short(ib, ticker, shares, entry)
                    print(f"  Stop: SHORT {ticker} {shares} @ {entry * (1 + STOP_LOSS_SHORT):.2f} -> {sl.get('status')}")
            elif action == "SCALE_IN":
                res = place_order_open_long(ib, ticker, shares)
                print(f"  Order: {action} {ticker} {shares} -> {res.get('status')} {res.get('fill_price')}")
                fill = res.get("fill_price") or s.get("price")
                existing = next((p for p in next_positions if p["ticker"] == ticker), None)
                if existing:
                    old_s, old_avg = existing["shares"], existing["avg_price"]
                    new_total = old_s + shares
                    new_avg = (old_avg * old_s + (fill or 0) * shares) / new_total
                    # Update stop-loss quantity to new total (same stop price as at open: old_avg -10%)
                    cancel_open_stop_orders_for_symbol(ib, ticker)
                    sl = place_stop_loss_long(ib, ticker, new_total, old_avg)
                    print(f"  Stop: LONG {ticker} {new_total} @ {old_avg * (1 - STOP_LOSS_LONG):.2f} (updated for scale-in) -> {sl.get('status')}")
                    existing["shares"] = new_total
                    existing["avg_price"] = new_avg
                    existing["scaled_in"] = True
                else:
                    next_positions.append({"ticker": ticker, "position_type": "long", "entry_date": current_date.strftime("%Y-%m-%d"), "avg_price": fill or 0, "shares": shares, "scaled_in": True})
            else:
                continue
            res["action"] = action
            res["ticker"] = ticker
            res["shares"] = shares
            res["price"] = s.get("price")
            orders_result.append(res)
            append_order_placed(state, res)
            ib.sleep(0.5)  # pause between orders so IB doesn't overlook any
    finally:
        disconnect(ib)

    state["last_run_1558"] = et.isoformat()
    state["equity_at_start_of_day"] = equity_raw
    state["signals_at_1558"] = [{"action": s["action"], "ticker": s.get("ticker"), "shares": s.get("shares"), "price": s.get("price")} for s in signals]
    state["positions"] = next_positions
    save_state(state)
    print("State saved.")


def run_at_1615():
    et = _et_now()
    print(f"[{et.isoformat()}] Running 16:15 cycle (post-close check + EOD report)")

    state = load_state()
    daily_data, weekly_data = fetch_daily_and_weekly(as_of_date=et)
    if not daily_data:
        print("ERROR: No daily data.")
        return

    current_date = get_common_latest_daily_bar_date(daily_data)
    if current_date is None:
        current_date = pd.Timestamp(et.date()).normalize()
    else:
        current_date = current_date.normalize()

    ib = connect()
    try:
        equity_raw = get_net_liquidation(ib)
        ib_pos = ib_get_positions(ib)
        open_orders = get_open_orders(ib)
    finally:
        disconnect(ib)

    # Cap strategy sizing at 30k (same as 15:58); report shows actual account equity
    equity = equity_raw if equity_raw > 0 else INITIAL_CAPITAL
    strategy_equity = min(equity_raw, INITIAL_CAPITAL) if equity_raw > 0 else INITIAL_CAPITAL
    positions = _positions_from_ib_and_state(ib_pos, state)
    cash_approx = strategy_equity - sum(
        p["shares"] * (daily_data[p["ticker"]].loc[current_date, "Close"] if p["ticker"] in daily_data and current_date in daily_data[p["ticker"]].index else p["avg_price"])
        for p in positions if p["position_type"] == "long"
    ) + sum(
        p["shares"] * (daily_data[p["ticker"]].loc[current_date, "Close"] if p["ticker"] in daily_data and current_date in daily_data[p["ticker"]].index else p["avg_price"])
        for p in positions if p["position_type"] == "short"
    )
    _print_ticker_macd_summary(daily_data, weekly_data, current_date)
    signals_final = generate_signals(current_date, daily_data, weekly_data, positions, cash_approx, use_scale_in=True)

    warnings = []
    # Check: any open orders left?
    if open_orders:
        warnings.append(f"OPEN ORDERS NOT FILLED: {len(open_orders)} order(s) still open at 16:15.")
    # Check: do we have positions that signal says to close, or missing positions signal says to open?
    signal_opens = {(s["ticker"], s.get("position_type", "long")) for s in signals_final if s["action"] in ("OPEN_LONG", "OPEN_SHORT")}
    signal_closes = {s["ticker"] for s in signals_final if s["action"] == "CLOSE"}
    current_tickers = {p["ticker"] for p in positions}
    for t in signal_closes:
        if t in current_tickers:
            warnings.append(f"Position {t} still open but signal said CLOSE (possible fill after 15:58).")
    for (ticker, ptype) in signal_opens:
        if ticker not in current_tickers:
            warnings.append(f"Signal said OPEN {ptype} {ticker} but no position (order may not have filled).")

    state["last_run_1615"] = et.isoformat()
    state["warnings"] = warnings

    # ---- EOD report: positions (unrealized) + closed (realized) ----
    report = {
        "date": current_date.strftime("%Y-%m-%d"),
        "time_et": et.isoformat(),
        "equity": equity,
        "positions": [],
        "realized_today": [],
        "warnings": warnings,
    }

    for p in positions:
        ticker = p["ticker"]
        if ticker not in daily_data or current_date not in daily_data[ticker].index:
            mark = p["avg_price"]
        else:
            mark = float(daily_data[ticker].loc[current_date, "Close"])
        if p["position_type"] == "long":
            unrealized = (mark - p["avg_price"]) * p["shares"]
        else:
            unrealized = (p["avg_price"] - mark) * p["shares"]
        report["positions"].append({
            "ticker": ticker,
            "position_type": p["position_type"],
            "shares": p["shares"],
            "avg_cost": p["avg_price"],
            "mark": mark,
            "unrealized_pnl": round(unrealized, 2),
        })

    report["realized_today"] = state.get("realized_pnl", [])[-20:]  # last 20 for today

    os.makedirs(REPORTS_DIR, exist_ok=True)
    report_path = os.path.join(REPORTS_DIR, f"eod_report_{current_date.strftime('%Y%m%d')}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print("\n--- EOD Report ---")
    print(f"Equity: ${equity:,.2f}")
    print("Positions (unrealized PnL):")
    for r in report["positions"]:
        print(f"  {r['ticker']} {r['position_type']} {r['shares']} @ {r['avg_cost']:.2f} mark {r['mark']:.2f}  PnL: ${r['unrealized_pnl']:.2f}")
    if report["realized_today"]:
        print("Recent realized:")
        for t in report["realized_today"][-5:]:
            print(f"  {t.get('ticker')} {t.get('pnl')} ({t.get('reason')})")
    if warnings:
        print("Warnings:")
        for w in warnings:
            print(f"  ! {w}")

    state["positions"] = [{"ticker": p["ticker"], "position_type": p["position_type"], "entry_date": p.get("entry_date"), "avg_price": p["avg_price"], "shares": p["shares"], "scaled_in": p.get("scaled_in")} for p in positions]
    save_state(state)
    print(f"\nReport saved: {report_path}")


def main():
    parser = argparse.ArgumentParser(description="Live MACD bot: 15:58 pre-close / 16:15 EOD")
    parser.add_argument("--at-1558", action="store_true", help="Run 15:58 logic: fetch data, signals, place orders")
    parser.add_argument("--at-1615", action="store_true", help="Run 16:15 logic: verify, EOD report")
    parser.add_argument("--now", action="store_true", help="Run pre-close logic now (same as --at-1558). Use anytime for testing.")
    parser.add_argument("--now-eod", action="store_true", help="Run post-close logic now (same as --at-1615). Use anytime for testing.")
    args = parser.parse_args()
    if args.at_1558 or args.now:
        with capture_and_send("Pre-close (15:58)"):
            run_at_1558()
    elif args.at_1615 or args.now_eod:
        with capture_and_send("EOD Report (16:15)"):
            run_at_1615()
    else:
        parser.print_help()
        print("\nExamples:")
        print("  python run_live_bot.py --now       # run pre-close logic anytime (testing)")
        print("  python run_live_bot.py --now-eod  # run EOD report anytime (testing)")
        print("  python run_live_bot.py --at-1558  # same as --now")
        print("  python run_live_bot.py --at-1615  # same as --now-eod")


if __name__ == "__main__":
    main()
