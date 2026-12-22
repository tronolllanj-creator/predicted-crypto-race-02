from dataclasses import dataclass
from typing import List, Dict
import math
MAX_EXPOSURE_AFTER_LOSING_DAY = 0.5  # Cap position size to 50% of normal after any daily loss


@dataclass
class Candle:
    timestamp: int  # UTC seconds
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class Signal:
    direction: int  # +1 long, -1 short, 0 flat
    strength: float  # 0.0 to 1.0
    fast_ema: float
    slow_ema: float
    momentum: float
    volatility: float


def ema(values: List[float], period: int) -> List[float]:
    """Exponential moving average. Returns list same length as values."""
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(result[-1] + k * (v - result[-1]))
    return result


def momentum(closes: List[float], lookback: int) -> float:
    """Simple momentum: (close[-1] - close[-lookback-1]) / close[-lookback-1]."""
    if len(closes) <= lookback:
        return 0.0
    return (closes[-1] - closes[-lookback - 1]) / closes[-lookback - 1]


def realized_vol(closes: List[float]) -> float:
    """Annualized realized volatility from hourly log returns."""
    if len(closes) < 2:
        return 0.0
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    if not rets:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    # Annualize: hourly vol * sqrt(24 * 365)
    return math.sqrt(var) * math.sqrt(24 * 365)


def trend_signal(candles: List[Candle]) -> Dict:
    """Compute trend signal from candles.
    Returns dict with direction, strength, fast_ema, slow_ema, momentum, volatility."""
    if len(candles) < 24:
        return {
            'direction': 0,
            'strength': 0.0,
            'fast_ema': 0.0,
            'slow_ema': 0.0,
            'momentum': 0.0,
            'volatility': 0.0
        }
    
    closes = [c.close for c in candles]
    fast_ema_vals = ema(closes, 8)
    slow_ema_vals = ema(closes, 24)
    
    fast_ema = fast_ema_vals[-1]
    slow_ema = slow_ema_vals[-1]
    mom = momentum(closes, 6)
    vol = realized_vol(closes)
    
    # Direction: fast EMA vs slow EMA confirmed by 6h momentum sign
    ema_gap = fast_ema - slow_ema
    if ema_gap > 0 and mom > 0:
        direction = 1
    elif ema_gap < 0 and mom < 0:
        direction = -1
    else:
        direction = 0
    
    # Strength: EMA gap normalized by volatility, clamped 0..1
    if vol > 0:
        raw_strength = abs(ema_gap) / (slow_ema * vol * math.sqrt(1/24))  # hourly vol approx
    else:
        raw_strength = 0.0
    strength = max(0.0, min(1.0, raw_strength))
    
    return {
        'direction': direction,
        'strength': strength,
        'fast_ema': fast_ema,
        'slow_ema': slow_ema,
        'momentum': mom,
        'volatility': vol
    }


def position_fraction(signal: Dict, equity_drawdown: float) -> float:
    """Target position fraction of equity.
    Capped at 0.05, scaled down by volatility and drawdown."""
    base = 0.05 * signal['strength']
    
    # Scale down for high volatility (annualized > 100%)
    vol_scale = 1.0
    if signal['volatility'] > 1.0:
        vol_scale = 1.0 / signal['volatility']
    
    # Scale down for drawdown (equity_drawdown as positive fraction, e.g. 0.1 = 10%)
    dd_scale = 1.0 - min(0.9, equity_drawdown * 2)
    
    frac = base * vol_scale * dd_scale
    return max(0.0, min(0.05, frac))


def slice_plan(target_qty: float, slices: int) -> List[str]:
    """Split target_qty into near-equal decimal-string quantities."""
    if slices <= 0 or target_qty <= 0:
        return []
    base = target_qty / slices
    # Distribute rounding remainder to first slices
    result = []
    remaining = target_qty
    for i in range(slices):
        if i == slices - 1:
            q = remaining
        else:
            q = round(base, 8)
            remaining -= q
        # Format as decimal string without scientific notation
        result.append(f"{q:.8f}".rstrip('0').rstrip('.') if '.' in f"{q:.8f}" else str(q))
    return result


def risk_check(entry_price: float, mark_price: float, direction: int,
               stop_pct: float, take_pct: float) -> str:
    """Return 'hold', 'stop', or 'take' based on adverse/excursion."""
    if direction == 0 or entry_price <= 0:
        return 'hold'
    pnl_pct = (mark_price - entry_price) / entry_price * direction
    if pnl_pct <= -stop_pct:
        return 'stop'
    if pnl_pct >= take_pct:
        return 'take'
    return 'hold'
