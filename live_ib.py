"""
IB Gateway client using ib_insync (sync-style with util.startLoop()).
Paper account: port 4002.
"""
from ib_insync import IB, Stock, MarketOrder, Order, util
import time

from live_config import IB_HOST, IB_PORT_PAPER, IB_CLIENT_ID, STOP_LOSS_LONG, STOP_LOSS_SHORT


def _stock_contract(symbol: str) -> Stock:
    return Stock(symbol, "SMART", "USD")


def connect(host: str = IB_HOST, port: int = IB_PORT_PAPER, client_id: int = IB_CLIENT_ID) -> IB:
    """Start event loop if needed and connect. Uses sync API (util.startLoop())."""
    try:
        util.startLoop()
    except RuntimeError:
        pass
    ib = IB()
    ib.connect(host, port, clientId=client_id)
    return ib


def disconnect(ib: IB) -> None:
    if ib.isConnected():
        ib.disconnect()


def get_net_liquidation(ib: IB) -> float:
    """Return NetLiquidation value in account (USD)."""
    # Request account summary: ib_insync may use Client.reqAccountSummary(reqId, groupName, tags)
    try:
        ib.client.reqAccountSummary(0, "All", "NetLiquidation")
    except (TypeError, AttributeError):
        try:
            ib.reqAccountSummary("All", "NetLiquidation")
        except TypeError:
            pass  # accountValues() may already be populated on connect
    ib.sleep(1)
    for av in ib.accountValues():
        if av.tag == "NetLiquidation" and (getattr(av, "currency", "") in ("USD", "")):
            return float(av.value)
    return 0.0


def get_positions(ib: IB) -> list[dict]:
    """
    Return list of {ticker, position_type, shares, avg_cost}.
    position_type: 'long' if position > 0, 'short' if position < 0.
    """
    ib.reqPositions()
    ib.sleep(1)
    out = []
    for pos in ib.positions():
        symbol = pos.contract.symbol
        qty = pos.position
        if qty == 0:
            continue
        position_type = "long" if qty > 0 else "short"
        avg_cost = pos.avgCost if hasattr(pos, "avgCost") and pos.avgCost else 0.0
        out.append({
            "ticker": symbol,
            "position_type": position_type,
            "shares": abs(int(qty)),
            "avg_cost": float(avg_cost),
        })
    return out


def place_market_order(
    ib: IB,
    symbol: str,
    side: str,
    quantity: int,
) -> dict:
    """
    Place market order. side: 'BUY' or 'SELL'.
    Returns {order_id, status, fill_price, message} (status from orderStatus).
    """
    if quantity <= 0:
        return {"order_id": None, "status": "Invalid", "fill_price": None, "message": "qty<=0"}
    contract = _stock_contract(symbol)
    ib.qualifyContracts(contract)
    order = MarketOrder(side, quantity)
    trade = ib.placeOrder(contract, order)
    # Wait a few seconds for fill (market order usually fills quickly)
    for _ in range(15):
        ib.sleep(1)
        status = trade.orderStatus.status
        if status in ("Filled", "Cancelled", "ApiCancelled", "Inactive"):
            break
    fill_price = None
    if trade.fills:
        fill_price = float(trade.fills[0].execution.avgPrice)
    return {
        "order_id": trade.order.orderId,
        "status": status,
        "fill_price": fill_price,
        "message": getattr(trade.orderStatus, "whyHeld", None) or "",
    }


def place_order_close_long(ib: IB, symbol: str, shares: int) -> dict:
    return place_market_order(ib, symbol, "SELL", shares)


def place_order_close_short(ib: IB, symbol: str, shares: int) -> dict:
    return place_market_order(ib, symbol, "BUY", shares)


def place_order_open_long(ib: IB, symbol: str, shares: int) -> dict:
    return place_market_order(ib, symbol, "BUY", shares)


def place_order_open_short(ib: IB, symbol: str, shares: int) -> dict:
    return place_market_order(ib, symbol, "SELL", shares)


def place_stop_loss_order(
    ib: IB,
    symbol: str,
    side: str,
    quantity: int,
    stop_price: float,
) -> dict:
    """
    Place a stop-loss order (triggers as market when price hits stop_price).
    side: 'SELL' for long (stop below entry), 'BUY' for short (stop above entry).
    stop_price: trigger price (e.g. entry * (1 - 0.10) for long, entry * (1 + 0.10) for short).
    Returns {order_id, status, message}.
    """
    if quantity <= 0 or stop_price <= 0:
        return {"order_id": None, "status": "Invalid", "message": "qty or stop_price invalid"}
    # Round to min tick 0.01 so IB accepts the order
    stop_price = round(float(stop_price), 2)
    contract = _stock_contract(symbol)
    ib.qualifyContracts(contract)
    order = Order()
    order.action = side
    order.totalQuantity = quantity
    order.orderType = "STP"
    order.auxPrice = stop_price
    order.tif = "GTC"
    trade = ib.placeOrder(contract, order)
    ib.sleep(0.5)
    status = trade.orderStatus.status
    return {
        "order_id": trade.order.orderId,
        "status": status,
        "message": getattr(trade.orderStatus, "whyHeld", None) or "",
    }


def place_stop_loss_long(ib: IB, symbol: str, shares: int, entry_price: float) -> dict:
    """Stop loss for long: sell when price hits entry * (1 - STOP_LOSS_LONG)."""
    stop_price = round(entry_price * (1 - STOP_LOSS_LONG), 2)
    return place_stop_loss_order(ib, symbol, "SELL", shares, stop_price)


def place_stop_loss_short(ib: IB, symbol: str, shares: int, entry_price: float) -> dict:
    """Stop loss for short: buy when price hits entry * (1 + STOP_LOSS_SHORT)."""
    stop_price = round(entry_price * (1 + STOP_LOSS_SHORT), 2)
    return place_stop_loss_order(ib, symbol, "BUY", shares, stop_price)


def get_open_orders(ib: IB) -> list:
    """Return list of open (non-filled, non-cancelled) orders."""
    ib.sleep(0.5)
    return [t for t in ib.openTrades() if t.orderStatus.status not in ("Filled", "Cancelled", "ApiCancelled", "Inactive")]


def cancel_open_stop_orders_for_symbol(ib: IB, symbol: str) -> int:
    """
    Cancel any open stop (STP) orders for the given symbol.
    Returns number of orders cancelled.
    """
    ib.sleep(0.3)
    cancelled = 0
    for t in ib.openTrades():
        if t.orderStatus.status in ("Filled", "Cancelled", "ApiCancelled", "Inactive"):
            continue
        if getattr(t.contract, "symbol", None) != symbol:
            continue
        if getattr(t.order, "orderType", None) != "STP":
            continue
        try:
            ib.cancelOrder(t.order)
            cancelled += 1
            ib.sleep(0.2)
        except Exception:
            pass
    return cancelled
