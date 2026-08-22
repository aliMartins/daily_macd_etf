import pandas as pd
import numpy as np
from datetime import datetime
import warnings
import os
#from bootstrap_MC import bootstrap_monte_carlo

# ===== SUMMARY ===================
# THIS IS THE FINAL VERSION
# This is a working version.
# This strategy includes all implementations from v3
# this strategy also LEVERAGES THREE other combinations:
#       Daily MACD < 0  Daily MACD ABOVE signal  Weekly MACD > 0 Weekly MACD ABOVE signal
#   Daily MACD > 0 Daily MACD ABOVE signal Weekly MACD > 0 Weekly MACD ABOVE signal
#   Daily MACD > 0 Daily MACD BELOW signal Weekly MACD < 0 Weekly MACD BELOW signal


warnings.filterwarnings("ignore")

# ============================================================
# ====================== USER INPUT ==========================
# ============================================================

print("=" * 70)
print("INTEGRATED MACD BACKTESTER (LONG + OPTIONAL SHORT)")
print("=" * 70)

INITIAL_CAPITAL = 10000

LEVERAGE = float(input("Select leverage multiplier (e.g. 1.0, 1.5, 2.0): "))
ALLOW_SHORTS = input("Allow short positions? (y/n): ").strip().lower() == "y"

POSITION_PCT = 0.60
MAX_POSITIONS = 4
STOP_LOSS_LONG = 0.1
STOP_LOSS_SHORT = 0.1

ANNUAL_INTEREST_RATE = 0.08
DAILY_INTEREST_RATE = ANNUAL_INTEREST_RATE / 252

MACD_LOOKBACK = 252
MACD_HIGH_PCTL = 0.9

DATA_DIR = "data"  # directory where main_Beta.py writes CSVs

LONG_TICKERS = ["SPY", "XLU", "GLD", "XLE", "BND", "XLV", "SLV", "IBIT"]
SHORT_TICKERS = ["XLU", "GLD", "XLE", "BND", "XLV", "SLV"]

print("\nCONFIGURATION")
print(f"Initial Capital: ${INITIAL_CAPITAL:,.2f}")
print(f"Leverage: {LEVERAGE}x")
print(f"Allow Shorts: {ALLOW_SHORTS}")
print("=" * 70)

# ============================================================
# ====================== CSV LOADER ==========================
# ============================================================

BASE_DATA_DIR = "data"

# ================= CSV LOADING =================

daily_data = {}
weekly_data = {}

def load_csv(ticker, timeframe):
    if timeframe == "daily":
        path = os.path.join(BASE_DATA_DIR, "daily", f"{ticker}_daily.csv")
    elif timeframe == "weekly":
        path = os.path.join(BASE_DATA_DIR, "weekly", f"{ticker}_weekly.csv")
    else:
        raise ValueError("timeframe must be 'daily' or 'weekly'")

    if not os.path.exists(path):
        raise FileNotFoundError(f"Missing CSV: {path}")

    df = pd.read_csv(path, parse_dates=["Date"])
    df.set_index("Date", inplace=True)
    numeric_cols = [
        "Open", "High", "Low", "Close", "Adj Close", "Volume"
    ]

    for col in numeric_cols:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df.dropna(subset=["Close"], inplace=True)

    return df


def macd_percentile_at_entry(df, date, macd_value, lookback=252, min_obs=20):
    past = df.loc[:date, "MACD"].tail(lookback)
    if len(past) < min_obs:
        return None
    return (past < macd_value).mean()


for ticker in set(LONG_TICKERS + SHORT_TICKERS):
    daily_data[ticker] = load_csv(ticker, "daily")
    weekly_data[ticker] = load_csv(ticker, "weekly")

# ====== define high MACD ===========================

for ticker, df in daily_data.items():
    df["MACD_high_thresh"] = (
        df["MACD"]
        .rolling(MACD_LOOKBACK)
        .quantile(MACD_HIGH_PCTL)
    )
    df["macd_unusually_high"] = False #df["MACD"] > df["MACD_high_thresh"]

# ============================================================
# ======================= POSITION ===========================
# ============================================================

class Position:
    def __init__(
            self,
            ticker,
            position_type,
            entry_date,
            entry_price,
            shares,
            entry_macd,
            entry_macd_signal,
            entry_macd_2day,
            weekly_macd,
            weekly_signal,
            leverage_applied,
            macd_percentile=None
    ):

        self.ticker = ticker
        self.position_type = position_type
        self.entry_date = entry_date
        self.entry_price = entry_price
        self.shares = shares
        self.entry_macd = entry_macd
        self.entry_macd_signal = entry_macd_signal
        self.entry_macd_2day = entry_macd_2day
        self.weekly_macd_at_entry = weekly_macd
        self.weekly_signal_at_entry = weekly_signal
        self.leverage = leverage_applied
        self.macd_percentile_252 = macd_percentile

        self.exit_date = None
        self.exit_price = None
        self.exit_reason = None

        if position_type == "long":
            self.stop_price = entry_price * (1 - STOP_LOSS_LONG)
            self.borrowed_amount = max(
                0,
                (entry_price * shares * leverage_applied) -
                (entry_price * shares)
            )
            self.interest_accrued = 0.0
        else:
            self.stop_price = entry_price * (1 + STOP_LOSS_SHORT)
            self.borrowed_amount = 0.0
            self.interest_accrued = 0.0

    def update_interest(self):
        if self.borrowed_amount > 0:
            self.interest_accrued += self.borrowed_amount * DAILY_INTEREST_RATE

    def pnl(self, price):
        if self.position_type == "long":
            return (price - self.entry_price) * self.shares * self.leverage - self.interest_accrued
        else:
            return (self.entry_price - price) * self.shares * self.leverage

# ============================================================
# ==================== BACKTEST ENGINE =======================
# ============================================================

class IntegratedBacktester:
    def __init__(self, daily_data, weekly_data):
        self.daily_data = daily_data
        self.weekly_data = weekly_data
        self.cash = INITIAL_CAPITAL
        self.positions = []
        self.closed_trades = []
        self.realized_pnl = 0.0
        self.equity_curve = []
        self.current_date = None


    def adjusted_equity(self, date):
        equity = INITIAL_CAPITAL + self.realized_pnl
        for pos in self.positions:
            df = self.daily_data[pos.ticker]
            if date not in df.index:
                continue
            price = df.loc[date, "Close"]

            equity += pos.pnl(price)
        return equity

    def get_weekly_context(self, ticker, date):
        wk = self.weekly_data[ticker]
        valid = wk[wk.index <= date]
        if valid.empty:
            return None, None
        row = valid.iloc[-1]
        return row["Weekly_MACD"], row["Weekly_MACD_Signal"]

    def close_position(self, pos, price, reason):
        pnl = pos.pnl(price)

        #=====MISCELLANEOUS TO THE CSV OUTPUT =====
        pnl_sign = "Win" if pnl > 0 else "Loss"

        daily_macd_sign = "Positive" if pos.entry_macd > 0 else "Negative"
        daily_macd_vs_signal = (
            "Above" if pos.entry_macd > pos.entry_macd_signal else "Below"
        )

        if pos.weekly_macd_at_entry is None:
            weekly_macd_sign = "N/A"
            weekly_macd_vs_signal = "N/A"
        else:
            weekly_macd_sign = "Positive" if pos.weekly_macd_at_entry > 0 else "Negative"
            weekly_macd_vs_signal = (
                "Above"
                if pos.weekly_macd_at_entry > pos.weekly_signal_at_entry
                else "Below"
            )
        # ==========================================

        self.realized_pnl += pnl
        self.closed_trades.append({
            "ticker": pos.ticker,
            "position_type": pos.position_type,
            "entry_date": pos.entry_date,
            "entry_price": pos.entry_price,
            "exit_date": self.current_date,
            "exit_price": price,
            "exit_reason": reason,
            "shares": pos.shares,
            "pnl": pnl,
            "return_pct": pnl / (pos.entry_price * pos.shares) * 100,
            "hold_days": (self.current_date - pos.entry_date).days,
            "entry_macd_value": pos.entry_macd,
            "entry_macd_signal": pos.entry_macd_signal,
            "entry_macd_2day_change": pos.entry_macd_2day,
            "weekly_macd_at_entry": pos.weekly_macd_at_entry,
            "weekly_signal_at_entry": pos.weekly_signal_at_entry,
            "interest_paid": pos.interest_accrued,
            "PnL_sign": pnl_sign,
            "daily_macd_sign": daily_macd_sign,
            "daily_macd_vs_signal": daily_macd_vs_signal,
            "weekly_macd_sign": weekly_macd_sign,
            "weekly_macd_vs_signal": weekly_macd_vs_signal,
            "entry_size_usd": pos.entry_price * pos.shares,
            "macd_percentile_252": pos.macd_percentile_252,
        })

    def run(self):
        all_dates = sorted(
            set().union(*[df.index for df in self.daily_data.values()])
        )

        leverage_for_trade = 1.0

        for date in all_dates:
            self.current_date = date

            for pos in self.positions:
                pos.update_interest()

            # exits
            for pos in self.positions[:]:
                df = self.daily_data[pos.ticker]
                if date not in df.index:
                    continue
                row = df.loc[date]

                price = row["Close"]

                if pos.position_type == "long":
                    if row["Low"] <= pos.stop_price:
                        self.positions.remove(pos)
                        self.close_position(pos, pos.stop_price, "stop_loss")
                    elif not row["macd_unusually_high"]:
                        # Normal regime → fast exit
                        if row["MACD_2day_change"] < 0:
                            self.positions.remove(pos)
                            self.close_position(pos, price, "macd_exit")
                    else:
                        # Strong trend regime → slower exit
                        if row["MACD"] < row["MACD_Signal"]:
                            self.positions.remove(pos)
                            self.close_position(pos, price, "macd_signal_exit")


                else:
                    if row["High"] >= pos.stop_price:
                        self.positions.remove(pos)
                        self.close_position(pos, pos.stop_price, "stop_loss")
                    elif row["MACD_2day_change"] > 0:
                        self.positions.remove(pos)
                        self.close_position(pos, price, "macd_exit")

            # entries
            if len(self.positions) < MAX_POSITIONS:
                equity = self.adjusted_equity(date)
                size = equity * POSITION_PCT * LEVERAGE
            # ========== LONG POSITION ============================

                for ticker in LONG_TICKERS:
                    if any(p.ticker == ticker for p in self.positions):
                        continue
                    if date not in self.daily_data[ticker].index:
                        continue
                    row = self.daily_data[ticker].loc[date]

                    wk_macd, wk_sig = self.get_weekly_context(ticker, date)
                    if wk_macd <= wk_sig:
                        continue

                    # ----- LONG VETO #1 -----
                    # Do NOT enter long if daily MACD is positive but below signal
                    # while weekly MACD is positive and above signal
                    if (
                            row["MACD"] > 0 and
                            row["MACD"] < row["MACD_Signal"] and
                            wk_macd > 0 and
                            wk_macd > wk_sig
                    ):
                        continue

                    if row["MACD_2day_change"] > 0:

                        # NEW RULE:
                        # If daily MACD is positive, require weekly MACD > 0
                        if row["MACD"] > 0 and wk_macd <= 0:
                            continue

                        shares = int(size / row["Close"])
                        if shares > 0:
                            macd_pct = macd_percentile_at_entry(
                                self.daily_data[ticker],
                                date,
                                row["MACD"]
                            )

                            # default
                            leverage_for_trade = 1.0

                            # ----- SELECTIVE LEVERAGE (LONG) -----
                            if LEVERAGE > 1.0:

                                # LONG REGIME A
                                if (
                                        row["MACD"] < 0 and
                                        row["MACD"] > row["MACD_Signal"] and
                                        wk_macd > 0 and
                                        wk_macd > wk_sig
                                ):
                                    leverage_for_trade = LEVERAGE

                                # LONG REGIME B
                                elif (
                                        row["MACD"] > 0 and
                                        row["MACD"] > row["MACD_Signal"] and
                                        wk_macd > 0 and
                                        wk_macd > wk_sig
                                ):
                                    leverage_for_trade = LEVERAGE

                            self.positions.append(Position(
                                ticker,
                                "long",
                                date,
                                row["Close"],
                                shares,
                                row["MACD"],
                                row["MACD_Signal"],
                                row["MACD_2day_change"],
                                wk_macd,
                                wk_sig,
                                leverage_for_trade,
                                macd_percentile=macd_pct
                            ))


            # ==== SHORT POSITIONS ======================================
                if ALLOW_SHORTS:
                    for ticker in SHORT_TICKERS:
                        if any(p.ticker == ticker for p in self.positions):
                            continue
                        if date not in self.daily_data[ticker].index:
                            continue
                        row = self.daily_data[ticker].loc[date]

                        wk_macd, wk_sig = self.get_weekly_context(ticker, date)
                        if wk_macd is None or wk_macd >= wk_sig:
                            continue

                        # ----- SHORT VETO #2 -----
                        # Do NOT short if daily MACD is above signal
                        # even if weekly MACD is bearish and below signal
                        if (
                                row["MACD"] > 0 and
                                row["MACD"] > row["MACD_Signal"] and
                                wk_macd < 0 and
                                wk_macd < wk_sig
                        ):
                            continue

                        if row["MACD_2day_change"] < 0 and row["MACD"] > 0:
                            shares = int(size / row["Close"])
                            if shares > 0:

                                macd_pct = macd_percentile_at_entry(
                                    self.daily_data[ticker],
                                    date,
                                    row["MACD"]
                                )

                                leverage_for_trade = 1.0

                                # ----- SELECTIVE LEVERAGE (SHORT) -----
                                if LEVERAGE > 1.0:
                                    if (
                                            row["MACD"] > 0 and
                                            row["MACD"] < row["MACD_Signal"] and
                                            wk_macd < 0 and
                                            wk_macd < wk_sig
                                    ):
                                        leverage_for_trade = LEVERAGE

                                self.positions.append(Position(
                                    ticker,
                                    "short",
                                    date,
                                    row["Close"],
                                    shares,
                                    row["MACD"],
                                    row["MACD_Signal"],
                                    row["MACD_2day_change"],
                                    wk_macd,
                                    wk_sig,
                                    leverage_for_trade,
                                    macd_percentile=macd_pct
                                ))

            equity = self.adjusted_equity(date)
            self.equity_curve.append({"date": date, "equity": equity})

# ============================================================
# ======================= RUN ================================
# ============================================================

if __name__ == "__main__":
    bt = IntegratedBacktester(daily_data, weekly_data)
    bt.run()

    # ===== Build DataFrames =====
    equity_df = pd.DataFrame(bt.equity_curve).set_index("date")
    trades_df = pd.DataFrame(bt.closed_trades)

    # # ==== RUN MONTE CARLO SIMULATION ======
    # mc_boot = bootstrap_monte_carlo(
    #     trades_df,
    #     n_sims=2000,
    #     plot=True
    # )
    #
    # print("\n--- BOOTSTRAP MONTE CARLO ---")
    # for k, v in mc_boot.items():
    #     if "dd" in k or "prob" in k:
    #         print(f"{k}: {v * 100:.1f}%")
    #     else:
    #         print(f"{k}: {v:.3f}")

    # ===== Core Metrics =====
    initial_equity = INITIAL_CAPITAL
    final_equity = equity_df["equity"].iloc[-1]
    total_return = (final_equity - initial_equity) / initial_equity * 100

    days = (equity_df.index[-1] - equity_df.index[0]).days
    years = days / 365.25
    annualized_return = ((1 + total_return / 100) ** (1 / years) - 1) * 100 if years > 0 else 0

    equity_df["daily_return"] = equity_df["equity"].pct_change().fillna(0)
    sharpe_ratio = (
        np.sqrt(252) * equity_df["daily_return"].mean() /
        equity_df["daily_return"].std()
        if equity_df["daily_return"].std() > 0 else 0
    )

    equity_df["peak"] = equity_df["equity"].cummax()
    equity_df["drawdown_usd"] = equity_df["equity"] - equity_df["peak"]
    equity_df["drawdown_pct"] = equity_df["drawdown_usd"] / equity_df["peak"] * 100

    max_dd_usd = equity_df["drawdown_usd"].min()
    max_dd_pct = equity_df["drawdown_pct"].min()

    # ===== Print Summary =====
    print("\n" + "=" * 60)
    print("INTEGRATED MACD STRATEGY — SUMMARY")
    print("=" * 60)
    print(f"Initial Capital: ${initial_equity:,.2f}")
    print(f"Final Equity: ${final_equity:,.2f}")
    print(f"Total Return: {total_return:.2f}%")
    print(f"Annualized Return: {annualized_return:.2f}%")
    print(f"Sharpe Ratio: {sharpe_ratio:.2f}")
    print(f"Max Drawdown: {max_dd_pct:.2f}%")
    print(f"Max Drawdown (USD): ${max_dd_usd:,.2f}")
    print(f"Trading Years: {years:.2f}")

    # ===== Trade Statistics =====
    if not trades_df.empty:
        winners = trades_df[trades_df["pnl"] > 0]
        losers = trades_df[trades_df["pnl"] < 0]

        win_rate = len(winners) / len(trades_df) * 100
        avg_win = winners["pnl"].mean()
        avg_loss = losers["pnl"].mean()
        profit_factor = abs(winners["pnl"].sum() / losers["pnl"].sum()) if losers["pnl"].sum() != 0 else np.inf
        avg_hold = trades_df["hold_days"].mean()

        print("\n--- TRADE STATISTICS ---")
        print(f"Total Trades: {len(trades_df)}")
        print(f"Winning Trades: {len(winners)} ({win_rate:.1f}%)")
        print(f"Losing Trades: {len(losers)} ({100 - win_rate:.1f}%)")
        print(f"Average Win: ${avg_win:,.2f}")
        print(f"Average Loss: ${avg_loss:,.2f}")
        print(f"Profit Factor: {profit_factor:.2f}")
        print(f"Average Hold Days: {avg_hold:.1f}")

    # ===== Save CSVs =====
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    trades_df.to_csv(f"Outputs/integrated_macd_trades_{ts}_v4.csv", index=False)
    equity_df.to_csv(f"Outputs/integrated_macd_equity_{ts}_v4.csv")

    print("\nBACKTEST COMPLETE 🚀")
