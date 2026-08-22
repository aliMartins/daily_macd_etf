"""
Persist live state to JSON: positions (our view), orders placed, realized PnL, EOD report data.
"""
import json
import os
from datetime import datetime
from pathlib import Path

from live_config import STATE_FILE, REPORTS_DIR


def _default_path() -> str:
    return os.path.join(os.path.dirname(__file__), STATE_FILE)


def load_state(path: str | None = None) -> dict:
    path = path or _default_path()
    if not os.path.exists(path):
        return {
            "positions": [],
            "orders_placed": [],
            "realized_pnl": [],
            "last_run_1558": None,
            "last_run_1615": None,
            "equity_at_start_of_day": None,
            "warnings": [],
        }
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict, path: str | None = None) -> None:
    path = path or _default_path()
    Path(os.path.dirname(path)).mkdir(parents=True, exist_ok=True)
    # Serialize dates
    def _serialize(obj):
        if hasattr(obj, "isoformat"):
            return obj.isoformat()
        if isinstance(obj, dict):
            return {k: _serialize(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_serialize(x) for x in obj]
        return obj
    state = _serialize(state)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def append_realized_pnl(state: dict, trade: dict) -> None:
    """Append a closed trade to realized_pnl (for EOD report)."""
    state.setdefault("realized_pnl", [])
    state["realized_pnl"].append({
        "ticker": trade.get("ticker"),
        "position_type": trade.get("position_type"),
        "shares": trade.get("shares"),
        "entry_price": trade.get("entry_price"),
        "exit_price": trade.get("exit_price"),
        "pnl": trade.get("pnl"),
        "reason": trade.get("reason"),
        "closed_at": datetime.now().isoformat(),
    })


def append_order_placed(state: dict, order: dict) -> None:
    state.setdefault("orders_placed", [])
    state["orders_placed"].append({
        **order,
        "placed_at": datetime.now().isoformat(),
    })
