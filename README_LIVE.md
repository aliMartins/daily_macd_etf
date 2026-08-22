# Live MACD Bot (Scale-In 50%)

Automation that runs the **beta_MACD_v2** strategy live with **scale-in at 50%**: fetches data via yfinance, runs the same entry/exit/scale-in logic as the backtest, and sends orders to IBKR via IB Gateway (paper port **4002**, **30k** initial capital).

---

## How to run (quick)

**Same directory:** Put all live files in **one folder** (e.g. `MACD_New`). From that folder:

**Option A – Automated (recommended)**  
Run the scheduler once; it will call the bot at 15:58 and 16:15 ET every day:

```text
cd MACD_New
python run_scheduler.py
```

Yes: **`run_scheduler.py` calls `run_live_bot.py`** (via subprocess) at those times. You leave the scheduler running; it does not run the bot continuously.

**Option B – Manual (one-off)**  
Run the bot yourself when you want:

```text
cd MACD_New
python run_live_bot.py --at-1558    # pre-close: signals + place orders
python run_live_bot.py --at-1615    # post-close: check + EOD report
```

**Directory layout:** These files must be in the **same directory** when you run anything:

- `run_scheduler.py` (or `run_live_bot.py`)
- `run_live_bot.py`
- `live_config.py`
- `live_data.py`
- `live_signals.py`
- `live_ib.py`
- `live_state.py`

`live_state.json` and `Outputs/` are created in that same directory.

---

## Schedule (ET)

| Time (ET) | Action |
|-----------|--------|
| **15:58** | Fetch data (incomplete daily bar = close of day for signals), compute signals, send entry/exit/add-on **market** orders to IB. |
| **16:15** | Re-fetch final daily bar, check that orders filled and positions match signals; produce **EOD report** (positions + unrealized PnL, closing orders + realized PnL) and persist state to JSON. |

## Setup

1. **Python deps**
   ```bash
   pip install -r requirements_live.txt
   ```

2. **IB Gateway**
   - Run **IB Gateway** (paper account).
   - Enable API: Configure → Settings → API → Settings: enable, port **4002** (paper).
   - No “read-only” if you want orders to be sent.

3. **Config and strategy tickers**
   - Edit `live_config.py`: `IB_PORT_PAPER = 4002`, `INITIAL_CAPITAL = 30_000`, `SCALE_IN_PCT = 0.5` (already set).
   - **Tickers** for longs and shorts are defined in `live_config.py`:
     - `LONG_TICKERS` – tickers the strategy may open **long** in (e.g. `["SPY", "XLU", "GLD", ...]`).
     - `SHORT_TICKERS` – tickers the strategy may open **short** in.
   - Only positions in these tickers are used for signals and state; other positions in the same IB account are ignored.

## Usage

**One-off (e.g. for testing)**  
- Pre-close (signals + place orders):
  ```bash
  python run_live_bot.py --at-1558
  ```
- Post-close (check + EOD report):
  ```bash
  python run_live_bot.py --at-1615
  ```

**Daily automation**  
- Run the scheduler (uses **ET**; checks every 30s):
  ```bash
  python run_scheduler.py
  ```
  Ensure IB Gateway is running before 15:58 ET.

## Files

| File | Role |
|------|------|
| `live_config.py` | Strategy and IB settings (scale-in 50%, port 4002, 30k). |
| `live_data.py` | yfinance daily/weekly + MACD (same as backtest). |
| `live_signals.py` | Entry/exit/scale-in logic aligned with beta_MACD_v2. |
| `live_ib.py` | IB Gateway client (ib_insync, sync-style). |
| `live_state.py` | Read/write `live_state.json` (positions, orders, realized PnL). |
| `run_live_bot.py` | Main: `--at-1558` and `--at-1615`. |
| `run_scheduler.py` | Scheduler for 15:58 and 16:15 ET. |
| `live_state.json` | Persisted state (created in project dir). |
| `Outputs/eod_report_YYYYMMDD.json` | EOD report (unrealized + realized PnL). |

## IB API (sync)

- **ib_insync** is used with `util.startLoop()` so calls are used in a synchronous way; `ib.sleep()` is used to wait for responses.
- Orders are placed with **market** orders; the code waits briefly for fill status before continuing.

## Verification (backtest parity)

To confirm live uses the **same calculations and logic** as the backtest:

1. Use the **same data** as the backtest: ensure `data/daily` and `data/weekly` CSVs exist (from `build_macd_data_csv`).
2. Run the verifier from the project root (same dir as `beta_MACD_v2.py` and `live_*.py`):

   ```text
   python verify_live_vs_backtest.py          # full history
   python verify_live_vs_backtest.py --limit 100   # first 100 days (faster)
   ```

   The script loads backtest data, runs the backtest with action logging, then runs `live_signals.generate_signals()` for each day with the same start-of-day state and compares actions. For a fair comparison it uses the backtest’s **MAX_POSITIONS** (e.g. 3) during verification.

3. **Result**: With current logic, the first 100 days match. Over the full history a small number of days can differ (backtest sometimes opens more positions on the same day); those are edge cases (e.g. multiple eligible tickers, same equity/size_usd). Exits, scale-in, and the first open each day are aligned.

---

## EOD report (16:15)

- **Positions**: ticker, side, shares, avg cost, mark (close), **unrealized PnL**.
- **Realized**: list of recent **closing** trades with **realized PnL** (from 15:58 close orders and state).
- **Warnings**: e.g. orders not filled by 16:15, or positions not matching signals (e.g. last-2-min move).
