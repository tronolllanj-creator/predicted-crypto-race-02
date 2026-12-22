import json
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from urllib import request, error

COINBASE_CANDLES_URL = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
GRANULARITY = 3600  # 1 hour
DAYS = 14
TARGET_EXPOSURE = Decimal('0.04')
FEE_PCT = Decimal('0.0005')
STOP_PCT = Decimal('0.012')
TAKE_PCT = Decimal('0.025')
INITIAL_EQUITY = Decimal('100000')
MIN_ORDER_NOTIONAL = Decimal('25')
MAX_GROSS_EXPOSURE = Decimal('0.06')


def fetch_candles() -> list[dict]:
    """Fetch 14 days of hourly candles from Coinbase."""
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=DAYS)
    params = f"?start={int(start.timestamp())}&end={int(end.timestamp())}&granularity={GRANULARITY}"
    url = COINBASE_CANDLES_URL + params
    
    req = request.Request(url, headers={'User-Agent': 'steady-tide-backtest/1.0'})
    try:
        with request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except error.URLError as e:
        raise RuntimeError(f"Failed to fetch candles: {e}")
    
    # Coinbase returns [time, low, high, open, close, volume] oldest first
    candles = []
    for row in data:
        candles.append({
            'time': datetime.fromtimestamp(row[0], tz=timezone.utc),
            'open': Decimal(str(row[3])),
            'high': Decimal(str(row[2])),
            'low': Decimal(str(row[1])),
            'close': Decimal(str(row[4])),
            'volume': Decimal(str(row[5])),
        })
    candles.sort(key=lambda c: c['time'])
    return candles


def ema(values: list[Decimal], period: int) -> list[Decimal | None]:
    """Exponential moving average, returns list aligned with values."""
    if len(values) < period:
        return [None] * len(values)
    k = Decimal('2') / (Decimal(period) + Decimal('1'))
    result = [None] * (period - 1)
    # seed with SMA
    sma = sum(values[:period]) / Decimal(period)
    result.append(sma)
    for v in values[period:]:
        sma = v * k + sma * (Decimal('1') - k)
        result.append(sma)
    return result


def momentum(closes: list[Decimal], lookback: int) -> list[Decimal | None]:
    """Momentum: close - close[lookback]."""
    result = [None] * lookback
    for i in range(lookback, len(closes)):
        result.append(closes[i] - closes[i - lookback])
    return result


def realized_vol(closes: list[Decimal], window: int = 24) -> list[Decimal | None]:
    """Realized volatility (std dev of log returns) over window."""
    if len(closes) < 2:
        return [None] * len(closes)
    log_rets = [None]
    for i in range(1, len(closes)):
        if closes[i-1] > 0:
            log_rets.append((closes[i] / closes[i-1]).ln())
        else:
            log_rets.append(Decimal('0'))
    
    result = [None] * window
    for i in range(window, len(log_rets)):
        window_rets = [r for r in log_rets[i-window:i] if r is not None]
        if len(window_rets) < 2:
            result.append(Decimal('0'))
            continue
        mean = sum(window_rets) / Decimal(len(window_rets))
        var = sum((r - mean) ** 2 for r in window_rets) / Decimal(len(window_rets) - 1)
        result.append(var.sqrt())
    return result


def trend_signal(candles: list[dict]) -> dict:
    """Compute trend signal from candles."""
    closes = [c['close'] for c in candles]
    if len(closes) < 24:
        return {'direction': 0, 'strength': Decimal('0'), 'fast_ema': None, 'slow_ema': None,
                'momentum': None, 'volatility': None}
    
    fast_ema = ema(closes, 8)
    slow_ema = ema(closes, 24)
    mom = momentum(closes, 6)
    vol = realized_vol(closes, 24)
    
    idx = -1
    f = fast_ema[idx]
    s = slow_ema[idx]
    m = mom[idx]
    v = vol[idx]
    
    if f is None or s is None or m is None or v is None or v == 0:
        return {'direction': 0, 'strength': Decimal('0'), 'fast_ema': f, 'slow_ema': s,
                'momentum': m, 'volatility': v}
    
    direction = 0
    if f > s and m > 0:
        direction = 1
    elif f < s and m < 0:
        direction = -1
    
    ema_gap = abs(f - s) / s if s != 0 else Decimal('0')
    strength = (ema_gap / v).min(Decimal('1')) if v != 0 else Decimal('0')
    
    return {
        'direction': direction,
        'strength': strength,
        'fast_ema': f,
        'slow_ema': s,
        'momentum': m,
        'volatility': v
    }


def position_fraction(signal: dict, equity_drawdown: Decimal) -> Decimal:
    """Compute position fraction capped at 5%, scaled by vol and drawdown."""
    base = TARGET_EXPOSURE * signal['strength']
    if signal['volatility'] and signal['volatility'] > Decimal('0.02'):
        base *= Decimal('0.02') / signal['volatility']
    if equity_drawdown > Decimal('0.05'):
        base *= Decimal('1') - min(equity_drawdown, Decimal('0.2'))
    return min(base, Decimal('0.05'))


def slice_plan(target_qty: Decimal, slices: int) -> list[str]:
    """Split target quantity into near-equal decimal strings."""
    if slices <= 0 or target_qty == 0:
        return []
    base = (target_qty / Decimal(slices)).quantize(Decimal('0.00000001'), rounding=ROUND_DOWN)
    plan = [str(base)] * slices
    remainder = target_qty - base * Decimal(slices)
    if remainder > 0:
        plan[-1] = str(Decimal(plan[-1]) + remainder)
    return plan


def risk_check(entry_price: Decimal, mark_price: Decimal, direction: int,
               stop_pct: Decimal, take_pct: Decimal) -> str:
    """Return 'hold', 'stop', or 'take'."""
    if direction == 0 or entry_price == 0:
        return 'hold'
    pnl_pct = (mark_price - entry_price) / entry_price * Decimal(direction)
    if pnl_pct <= -stop_pct:
        return 'stop'
    if pnl_pct >= take_pct:
        return 'take'
    return 'hold'


def compute_mppm_gamma10(daily_returns: list[Decimal]) -> Decimal:
    """MPPM with gamma=10 from daily returns."""
    if not daily_returns:
        return Decimal('0')
    # Annualize: (1 + mean_daily)^365 - 1
    mean_daily = sum(daily_returns) / Decimal(len(daily_returns))
    annual_return = (Decimal('1') + mean_daily) ** 365 - Decimal('1')
    # Variance penalty
    if len(daily_returns) > 1:
        mean = mean_daily
        var = sum((r - mean) ** 2 for r in daily_returns) / Decimal(len(daily_returns) - 1)
    else:
        var = Decimal('0')
    gamma = Decimal('10')
    mppm = annual_return - gamma * var * Decimal('365')
    return mppm


def run_backtest() -> dict:
    candles = fetch_candles()
    if len(candles) < 24:
        raise RuntimeError("Insufficient candles")
    
    equity = INITIAL_EQUITY
    peak_equity = INITIAL_EQUITY
    position = Decimal('0')  # BTC quantity
    entry_price = Decimal('0')  # average entry
    fills = 0
    equity_curve = [INITIAL_EQUITY]
    daily_returns = []
    last_day = candles[0]['time'].date()
    day_start_equity = INITIAL_EQUITY
    
    for i, candle in enumerate(candles):
        # Daily return tracking
        current_day = candle['time'].date()
        if current_day != last_day:
            day_return = (equity - day_start_equity) / day_start_equity
            daily_returns.append(day_return)
            day_start_equity = equity
            last_day = current_day
        
        # Compute signal using candles up to current
        signal = trend_signal(candles[:i+1])
        drawdown = (peak_equity - equity) / peak_equity if peak_equity > 0 else Decimal('0')
        target_frac = position_fraction(signal, drawdown)
        target_notional = equity * target_frac
        
        # Hard cap at 6% gross
        max_notional = equity * MAX_GROSS_EXPOSURE
        if target_notional > max_notional:
            target_notional = max_notional
        
        current_notional = position * candle['close']
        delta_notional = target_notional - current_notional
        
        # Risk check on existing position
        if position != 0:
            rc = risk_check(entry_price, candle['close'], 1 if position > 0 else -1,
                          STOP_PCT, TAKE_PCT)
            if rc in ('stop', 'take'):
                delta_notional = -current_notional  # flatten
        
        # Execute slices (max 4 per hour in live, but backtest executes fully)
        if abs(delta_notional) >= MIN_ORDER_NOTIONAL:
            slices = 4
            target_qty = abs(delta_notional) / candle['close']
            plan = slice_plan(target_qty, slices)
            for qty_str in plan:
                qty = Decimal(qty_str)
                notional = qty * candle['close']
                fee = notional * FEE_PCT
                if delta_notional > 0:
                    # Buy
                    cost = notional + fee
                    if cost <= equity:
                        equity -= cost
                        if position >= 0:
                            # Adding to long
                            total_cost = position * entry_price + notional
                            position += qty
                            entry_price = total_cost / position if position != 0 else Decimal('0')
                        else:
                            # Covering short
                            position += qty
                            if position >= 0:
                                entry_price = candle['close']
                        fills += 1
                else:
                    # Sell
                    proceeds = notional - fee
                    equity += proceeds
                    if position <= 0:
                        # Adding to short
                        total_cost = abs(position) * entry_price + notional
                        position -= qty
                        entry_price = total_cost / abs(position) if position != 0 else Decimal('0')
                    else:
                        # Reducing long
                        position -= qty
                        if position <= 0:
                            entry_price = candle['close']
                        fills += 1
        
        # Mark to market
        mark_value = position * candle['close']
        total_equity = equity + mark_value
        if total_equity > peak_equity:
            peak_equity = total_equity
        equity_curve.append(total_equity)
    
    # Final day return
    day_return = (equity_curve[-1] - day_start_equity) / day_start_equity
    daily_returns.append(day_return)
    
    total_return = (equity_curve[-1] - INITIAL_EQUITY) / INITIAL_EQUITY
    max_dd = Decimal('0')
    peak = INITIAL_EQUITY
    for eq in equity_curve:
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak if peak > 0 else Decimal('0')
        if dd > max_dd:
            max_dd = dd
    
    mppm = compute_mppm_gamma10(daily_returns)
    
    return {
        'total_return_pct': float(total_return * 100),
        'max_drawdown_pct': float(max_dd * 100),
        'fills': fills,
        'mppm_gamma10': float(mppm)
    }


def main() -> None:
    try:
        result = run_backtest()
        print(json.dumps(result, indent=2))
    except Exception as e:
        print(json.dumps({'error': str(e)}), file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
