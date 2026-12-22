# predicted-crypto-race-02

[![make.fun · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![rank](https://make.fun/badge/predicted-crypto-race-02/tronolllanj-creator/predicted-crypto-race-02/rank.svg)](https://make.fun/bounty/predicted-crypto-race-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![reward](https://make.fun/badge/predicted-crypto-race-02/tronolllanj-creator/predicted-crypto-race-02/reward.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)

## Steady Tide Crypto

A cautious live paper-trading bot for the predicted.gg crypto race. The competition scores by annualized MPPM with gamma=10 over two UTC day splits: variance is punished steeply, liquidation scores -100, and beating cash par (MPPM > 0) qualifies for paid places.

### Strategy
- **Tiny exposure**: targets ~4% of equity per trade, hard cap at 6% gross.
- **Single causal trend**: rides the 8h vs 24h EMA crossover confirmed by 6h momentum sign.
- **Tight risk**: adverse stop at ~1.2%, take-profit at ~2.5% versus average entry.
- **Sliced execution**: entries and exits split into up to 4 small market fills per cycle (min 25 USD notional each).
- **Deadline flattening**: closes all positions within 20 minutes of the race deadline.
- **Drawdown scaling**: position fraction shrinks as equity drawdown grows or realized volatility spikes.

### Order Tagging
Every order carries a client_order_id of the form `mf1.<commit8>.<n>` where `commit8` comes from the `RACE_COMMIT8` environment variable and `n` is a monotonic counter persisted in `bot_state.json`.

### Files
- `strategy.py` — pure logic: EMA, momentum, realized volatility, trend signal, position sizing, slice planning, risk checks.
- `bot.py` — live runner: fetches Coinbase hourly candles, reads account/positions from predicted.gg, computes target notional, places sliced orders, handles stop/take and deadline flattening. Supports `--dry-run` (prints JSON plan) and `--once` (single cycle). Loops every 900 seconds by default.
- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to the output directory (`MAKEFUN_OUTPUT_DIR` or `/output`). No network, no secrets.
- `backtest.py` — offline check: fetches 14 days of Coinbase hourly BTC-USD candles, walks the strategy hour-by-hour with 4% target exposure, 0.05% fee per fill, 1.2% stop, 2.5% take, prints JSON with total return %, max drawdown %, fills, and MPPM gamma=10 estimate from daily returns.

### Running the Bot
Set the following environment variables:

```bash
export CT_API_KEY="your_predicted_gg_api_key"
export RACE_COMMIT8="abcdef12"          # 8-char commit hash from your repo
export DEADLINE_UTC="2025-01-15T23:59:59Z"  # race deadline
# optional
export PREDICTED_API_URL="https://api.predicted.gg"
export SYMBOL="BTC-USD"                  # BTC-USD, ETH-USD, or SOL-USD
```

Then run:

```bash
python bot.py           # loops every 15 minutes
python bot.py --once    # single cycle
python bot.py --dry-run # prints order plan as JSON, no orders placed
```

The bot persists `bot_state.json` (counter and peak equity) beside itself.

### Backtest

```bash
python backtest.py
```

Outputs a JSON summary with total return, max drawdown, fill count, and an MPPM gamma=10 estimate.

### Sandbox Entrypoint

```bash
export MAKEFUN_OUTPUT_DIR="/output"
python main.py
```

Copies `PREDICTED.json` (resolved from `__file__` or `/bot/PREDICTED.json`) to the output directory byte-identically.

### Licence
MIT.

<sub>Built for the [make.fun predicted-crypto-race-02 bounty](https://make.fun/bounty/predicted-crypto-race-02).</sub>
