# Live automation config (aligned with beta_MACD_v2.py, scale-in 50%)
# Paper: IB Gateway port 4002, 10k initial capital

# Strategy (from backtest)
POSITION_PCT = 0.6
MAX_POSITIONS = 3
STOP_LOSS_LONG = 0.1
STOP_LOSS_SHORT = 0.1
SCALE_IN_PCT = 0.5
MACD_2DAY_EXIT_PCT = 0.0
ALLOW_SHORTS = True

LONG_TICKERS = ["SPY", "XLU", "GLD", "AGG", "XLV", "SLV"] # "XLE", "IBIT"]
SHORT_TICKERS = ["XLU", "GLD", "XLE", "XLV", "SLV", "SPY", "AGG"]

# MACD (from build_macd_data_csv)
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9

# IB Gateway (paper)
IB_HOST = "127.0.0.1"
IB_PORT_PAPER = 4001
IB_CLIENT_ID = 5

# Capital (for sizing when IB equity not available; paper 10k)
INITIAL_CAPITAL = 17_000.0

# State and reports
STATE_FILE = "live_state.json"
REPORTS_DIR = "Outputs"
