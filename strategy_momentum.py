# ============================================================
# strategy_momentum.py  (VOLUME SPIKE BASED BREAKOUT STRATEGY)
# ============================================================

SLIPPAGE_PCT = 0.0005

VOL_WINDOW = 10
VOLUME_SPIKE_FACTOR = 2.5   # e.g., 250% of recent avg

TP_PCT = 0.02
SL_PCT = 0.01


def apply_slippage(price, direction, is_entry):
    slip = price * SLIPPAGE_PCT
    if direction == "LONG":
        return price + slip if is_entry else price - slip
    else:  # SHORT
        return price - slip if is_entry else price + slip


def simulate_seq(o, h, l, c):
    if c >= o:
        return [o, l, h, c]
    return [o, h, l, c]


# ---------------------------------------------------------
# Detect abnormal volume spike & direction breakout
# ---------------------------------------------------------
def detect_volume_breakout(candles):

    if len(candles) <= VOL_WINDOW:
        return None

    window = candles[-(VOL_WINDOW+1):-1]  # previous N volumes
    last = candles[-1]

    avg_vol = sum(c["volume"] for c in window) / VOL_WINDOW
    current_vol = last["volume"]

    # ----- Volume spike check -----
    if current_vol < avg_vol * VOLUME_SPIKE_FACTOR:
        return None

    # ----- Decide direction based on candle -----
    o = last["open"]
    h = last["high"]
    l = last["low"]
    c = last["close"]

    if c > o:      # Bull breakout → LONG
        entry = h
        direction = "LONG"
        tp = entry * (1 + TP_PCT)
        sl = entry * (1 - SL_PCT)

    elif c < o:    # Bear breakdown → SHORT
        entry = l
        direction = "SHORT"
        tp = entry * (1 - TP_PCT)
        sl = entry * (1 + SL_PCT)

    else:
        return None  # Do nothing for neutral candles

    return {
        "direction": direction,
        "entry": entry,
        "tp": tp,
        "sl": sl,
        "setup_at": last["time"]
    }


# ---------------------------------------------------------
# Main engine → SETUP / EXIT detection
# ---------------------------------------------------------
def process_candle(candles, positions_for_symbol):

    # Only detect new setup if no positions exist
    if positions_for_symbol is None or len(positions_for_symbol) == 0:
        setup = detect_volume_breakout(candles)
        if setup:
            return {"event": "SETUP", "setups": [setup]}
        return {"event": "NO_SETUP"}

    # Process EXIT for filled positions
    last = candles[-1]
    seq = simulate_seq(last["open"], last["high"], last["low"], last["close"])

    exits_triggered = []

    for pos in positions_for_symbol:
        if pos["entry_filled"] is None:
            continue

        direction = pos["direction"]

        for px in seq:

            # ===== LONG Exits =====
            if direction == "LONG":
                if px >= pos["tp"]:
                    exit_price = apply_slippage(pos["tp"], "LONG", False)
                    exits_triggered.append({
                        "pos": pos,
                        "exit_price": exit_price,
                        "reason": "TP",
                        "pnl": exit_price - pos["entry_filled"]
                    })
                    break

                if px <= pos["sl"]:
                    exit_price = apply_slippage(pos["sl"], "LONG", False)
                    exits_triggered.append({
                        "pos": pos,
                        "exit_price": exit_price,
                        "reason": "SL",
                        "pnl": exit_price - pos["entry_filled"]
                    })
                    break

            # ===== SHORT Exits =====
            else:
                if px <= pos["tp"]:
                    exit_price = apply_slippage(pos["tp"], "SHORT", False)
                    exits_triggered.append({
                        "pos": pos,
                        "exit_price": exit_price,
                        "reason": "TP",
                        "pnl": pos["entry_filled"] - exit_price
                    })
                    break

                if px >= pos["sl"]:
                    exit_price = apply_slippage(pos["sl"], "SHORT", False)
                    exits_triggered.append({
                        "pos": pos,
                        "exit_price": exit_price,
                        "reason": "SL",
                        "pnl": pos["entry_filled"] - exit_price
                    })
                    break

    if exits_triggered:
        return {"event": "EXIT", "exits": exits_triggered}

    return {"event": "HOLD"}
