import os
import sys
import json
import time
import argparse
import decimal
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

# Import strategy functions
from strategy import (
    trend_signal,
    position_fraction,
    slice_plan,
    risk_check,
    Candle,
)


def get_env(name: str, default: Optional[str] = None) -> str:
    val = os.environ.get(name, default)
    if val is None:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def parse_deadline_utc(deadline_str: str) -> datetime:
    dt = datetime.fromisoformat(deadline_str.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class HTTPClient:
    def __init__(self, timeout: int = 10):
        self.timeout = timeout
    
    def get(self, url: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8') if e.fp else ''
            raise RuntimeError(f"GET {url} failed: {e.code} {e.reason} - {body}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"GET {url} failed: {e.reason}")
    
    def post(self, url: str, data: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        body = json.dumps(data).encode('utf-8')
        h = {'Content-Type': 'application/json'}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=body, headers=h, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8') if e.fp else ''
            raise RuntimeError(f"POST {url} failed: {e.code} {e.reason} - {body}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"POST {url} failed: {e.reason}")


class BotState:
    def __init__(self, state_path: Path):
        self.state_path = state_path
        self.counter = 0
        self.peak_equity = decimal.Decimal('100000')
        self.load()
    
    def load(self):
        if self.state_path.exists():
            try:
                with open(self.state_path, 'r') as f:
                    data = json.load(f)
                self.counter = int(data.get('counter', 0))
                self.peak_equity = decimal.Decimal(str(data.get('peak_equity', '100000')))
            except (json.JSONDecodeError, ValueError, KeyError):
                pass
    
    def save(self):
        data = {
            'counter': self.counter,
            'peak_equity': str(self.peak_equity),
        }
        tmp = self.state_path.with_suffix('.tmp')
        with open(tmp, 'w') as f:
            json.dump(data, f)
        tmp.replace(self.state_path)
    
    def next_order_id(self, commit8: str) -> str:
        self.counter += 1
        self.save()
        return f"mf1.{commit8}.{self.counter}"
    
    def update_peak(self, equity: decimal.Decimal):
        if equity > self.peak_equity:
            self.peak_equity = equity
            self.save()


def fetch_coinbase_candles(symbol: str, hours: int = 200) -> List[Candle]:
    # Coinbase uses product IDs like BTC-USD
    url = f"https://api.exchange.coinbase.com/products/{symbol}/candles"
    params = {
        'granularity': 3600,  # 1 hour
        'start': (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat().replace('+00:00', 'Z'),
        'end': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
    }
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    client = HTTPClient()
    data = client.get(full_url)
    # Coinbase returns [time, low, high, open, close, volume] oldest first
    candles = []
    for row in data:
        if len(row) >= 6:
            ts = datetime.fromtimestamp(row[0], tz=timezone.utc)
            candles.append(Candle(
                timestamp=ts,
                open=decimal.Decimal(str(row[3])),
                high=decimal.Decimal(str(row[2])),
                low=decimal.Decimal(str(row[1])),
                close=decimal.Decimal(str(row[4])),
                volume=decimal.Decimal(str(row[5])),
            ))
    return candles


def get_account(http: HTTPClient, base_url: str, api_key: str) -> Dict[str, Any]:
    url = f"{base_url.rstrip('/')}/v1/account"
    headers = {'Authorization': f'Bearer {api_key}'}
    return http.get(url, headers=headers)


def get_positions(http: HTTPClient, base_url: str, api_key: str) -> List[Dict[str, Any]]:
    url = f"{base_url.rstrip('/')}/v1/positions"
    headers = {'Authorization': f'Bearer {api_key}'}
    return http.get(url, headers=headers)


def place_order(http: HTTPClient, base_url: str, api_key: str, order: Dict[str, Any]) -> Dict[str, Any]:
    url = f"{base_url.rstrip('/')}/v1/orders"
    headers = {'Authorization': f'Bearer {api_key}'}
    return http.post(url, order, headers=headers)


def compute_position_notional(positions: List[Dict[str, Any]], symbol: str, mark_price: decimal.Decimal) -> decimal.Decimal:
    total = decimal.Decimal('0')
    for pos in positions:
        if pos.get('symbol') == symbol:
            qty = decimal.Decimal(str(pos.get('quantity', '0')))
            total += qty * mark_price
    return total


def compute_avg_entry(positions: List[Dict[str, Any]], symbol: str) -> Optional[decimal.Decimal]:
    total_qty = decimal.Decimal('0')
    total_cost = decimal.Decimal('0')
    for pos in positions:
        if pos.get('symbol') == symbol:
            qty = decimal.Decimal(str(pos.get('quantity', '0')))
            entry = decimal.Decimal(str(pos.get('avg_entry_price', '0')))
            if qty != 0:
                total_qty += qty
                total_cost += qty * entry
    if total_qty == 0:
        return None
    return total_cost / total_qty


def build_plan(
    signal: Dict[str, Any],
    equity: decimal.Decimal,
    current_notional: decimal.Decimal,
    mark_price: decimal.Decimal,
    avg_entry: Optional[decimal.Decimal],
    drawdown: decimal.Decimal,
    symbol: str,
    state: BotState,
    commit8: str,
) -> List[Dict[str, Any]]:
    """Return list of order dicts to place."""
    orders = []
    direction = signal.get('direction', 0)
    
    # Risk check first
    if avg_entry is not None and direction != 0:
        risk = risk_check(
            entry_price=avg_entry,
            mark_price=mark_price,
            direction=direction,
            stop_pct=decimal.Decimal('0.012'),
            take_pct=decimal.Decimal('0.025'),
        )
        if risk in ('stop', 'take'):
            # Flatten position
            target_notional = decimal.Decimal('0')
        else:
            # Normal sizing
            pf = position_fraction(signal, drawdown)
            target_notional = equity * pf
    else:
        pf = position_fraction(signal, drawdown)
        target_notional = equity * pf
    
    # Hard cap at 6% gross exposure
    max_notional = equity * decimal.Decimal('0.06')
    if abs(target_notional) > max_notional:
        target_notional = max_notional if target_notional > 0 else -max_notional
    
    # Compute delta
    delta_notional = target_notional - current_notional
    
    # Minimum order notional 25 USD
    min_notional = decimal.Decimal('25')
    if abs(delta_notional) < min_notional:
        return []
    
    # Determine quantity (base currency)
    delta_qty = delta_notional / mark_price
    
    # Slice into at most 4 pieces
    slices = min(4, max(1, int(abs(delta_qty) / (min_notional / mark_price)) + 1))
    slice_qtys = slice_plan(abs(delta_qty), slices)
    
    side = 'buy' if delta_qty > 0 else 'sell'
    
    for sq in slice_qtys:
        order = {
            'client_order_id': state.next_order_id(commit8),
            'symbol': symbol,
            'side': side,
            'type': 'market',
            'quantity': str(sq),
        }
        orders.append(order)
    
    return orders


def build_flatten_plan(
    current_notional: decimal.Decimal,
    mark_price: decimal.Decimal,
    symbol: str,
    state: BotState,
    commit8: str,
) -> List[Dict[str, Any]]:
    """Build orders to flatten position completely."""
    if current_notional == 0:
        return []
    
    orders = []
    qty = abs(current_notional) / mark_price
    side = 'sell' if current_notional > 0 else 'buy'
    
    # Slice into at most 4 pieces
    min_notional = decimal.Decimal('25')
    slices = min(4, max(1, int(qty / (min_notional / mark_price)) + 1))
    slice_qtys = slice_plan(qty, slices)
    
    for sq in slice_qtys:
        order = {
            'client_order_id': state.next_order_id(commit8),
            'symbol': symbol,
            'side': side,
            'type': 'market',
            'quantity': str(sq),
        }
        orders.append(order)
    
    return orders


def run_cycle(
    http: HTTPClient,
    base_url: str,
    api_key: str,
    symbol: str,
    deadline: datetime,
    state: BotState,
    commit8: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    
    # Check deadline
    if now >= deadline - timedelta(minutes=20):
        return {'action': 'deadline_approaching', 'message': 'Within 20 minutes of deadline, flattening'}
    
    # Fetch candles
    candles = fetch_coinbase_candles(symbol, hours=200)
    if len(candles) < 30:
        raise RuntimeError(f"Insufficient candles: {len(candles)}")
    
    # Compute signal
    signal = trend_signal(candles)
    
    # Get account and positions
    account = get_account(http, base_url, api_key)
    positions = get_positions(http, base_url, api_key)
    
    equity = decimal.Decimal(str(account.get('equity', '100000')))
    state.update_peak(equity)
    
    drawdown = decimal.Decimal('0')
    if state.peak_equity > 0:
        drawdown = (state.peak_equity - equity) / state.peak_equity
    
    mark_price = decimal.Decimal(str(candles[-1].close))
    current_notional = compute_position_notional(positions, symbol, mark_price)
    avg_entry = compute_avg_entry(positions, symbol)
    
    # Build orders
    orders = build_plan(signal, equity, current_notional, mark_price, avg_entry, drawdown, symbol, state, commit8)
    
    # Check if we need to flatten due to risk
    if avg_entry is not None and signal.get('direction', 0) != 0:
        risk = risk_check(avg_entry, mark_price, signal['direction'], decimal.Decimal('0.012'), decimal.Decimal('0.025'))
        if risk in ('stop', 'take'):
            orders = build_flatten_plan(current_notional, mark_price, symbol, state, commit8)
    
    plan = {
        'timestamp': now.isoformat(),
        'signal': signal,
        'equity': str(equity),
        'drawdown': str(drawdown),
        'mark_price': str(mark_price),
        'current_notional': str(current_notional),
        'avg_entry': str(avg_entry) if avg_entry else None,
        'orders': orders,
        'dry_run': dry_run,
    }
    
    if dry_run:
        return plan
    
    # Place orders
    results = []
    for order in orders:
        try:
            resp = place_order(http, base_url, api_key, order)
            results.append({'order': order, 'response': resp})
        except Exception as e:
            results.append({'order': order, 'error': str(e)})
    
    plan['results'] = results
    return plan


def main():
    parser = argparse.ArgumentParser(description='Steady Tide Crypto live paper-trading bot')
    parser.add_argument('--dry-run', action='store_true', help='Print plan as JSON without placing orders')
    parser.add_argument('--once', action='store_true', help='Run single cycle and exit')
    args = parser.parse_args()
    
    # Environment variables
    api_key = get_env('CT_API_KEY')
    commit8 = get_env('RACE_COMMIT8')
    base_url = os.environ.get('PREDICTED_API_URL', 'https://api.predicted.gg')
    symbol = os.environ.get('SYMBOL', 'BTC-USD')
    deadline_str = get_env('DEADLINE_UTC')
    deadline = parse_deadline_utc(deadline_str)
    
    # State file beside bot.py
    state_path = Path(__file__).parent / 'bot_state.json'
    state = BotState(state_path)
    
    http = HTTPClient(timeout=10)
    
    if args.once:
        plan = run_cycle(http, base_url, api_key, symbol, deadline, state, commit8, args.dry_run)
        print(json.dumps(plan, indent=2, default=str))
        return
    
    # Loop every 900 seconds
    while True:
        try:
            plan = run_cycle(http, base_url, api_key, symbol, deadline, state, commit8, args.dry_run)
            print(json.dumps(plan, indent=2, default=str))
            
            # Check if deadline approaching
            if plan.get('action') == 'deadline_approaching':
                break
        except Exception as e:
            print(json.dumps({'error': str(e), 'timestamp': datetime.now(timezone.utc).isoformat()}), file=sys.stderr)
        
        time.sleep(900)


if __name__ == '__main__':
    main()
