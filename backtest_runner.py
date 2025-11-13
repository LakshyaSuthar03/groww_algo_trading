# ============================================================
# backtest_runner.py  (MULTI-STOCK + WALLET + 4X MARGIN + TAXES)
# Supports BOTH momentum-style and opening-orders strategies
# ============================================================

import json
import os
from copy import deepcopy
from strategy_momentum import process_candle, apply_slippage

# ---------------- USER SETTINGS ----------------
WATCHLIST = ["TATAMOTORS", "TCS", "RELIANCE"]   # expect data/{SYM}_1m.json
START_WALLET = 10000
RISK_PCT = 0.10
MARGIN_MULTIPLIER = 4

# ---------------- Helper: Costs (direction-aware) ----------------
def compute_costs(entry_price, exit_price, qty, direction):
    """
    direction: "LONG" (buy then sell) or "SHORT" (sell then buy)
    STT on sell leg, stamp duty on buy leg, brokerage per leg (min ₹20 or 0.03% per leg),
    exchange charges 0.00345% on turnover, SEBI ~ ₹10 per crore, GST 18% on brokerage+exchange.
    """
    turnover = (entry_price * qty) + (exit_price * qty)

    brokerage_entry = min(20, 0.0003 * (entry_price * qty))
    brokerage_exit = min(20, 0.0003 * (exit_price * qty))

    if direction == "LONG":
        stt = 0.001 * (exit_price * qty)               # sell leg
        stamp_duty = 0.00003 * (entry_price * qty)     # buy leg
    else:
        stt = 0.001 * (entry_price * qty)              # short: sell leg on entry
        stamp_duty = 0.00003 * (exit_price * qty)      # buy leg on exit (cover)

    exchange_charges = 0.0000345 * turnover
    sebi = 0.000001 * turnover
    gst = 0.18 * (brokerage_entry + brokerage_exit + exchange_charges)

    total = brokerage_entry + brokerage_exit + stt + exchange_charges + sebi + stamp_duty + gst
    return total

# ---------------- Position sizing ----------------
def compute_position(wallet, entry_level, sl_level):
    risk_amount = wallet * RISK_PCT
    sl_distance = abs(entry_level - sl_level)
    if sl_distance <= 0:
        return 0
    raw_qty = risk_amount / sl_distance
    max_notional = wallet * MARGIN_MULTIPLIER
    max_qty = max_notional / entry_level
    qty = min(raw_qty, max_qty)
    return int(qty)

# ---------------- Load data ----------------
def load_all_data(watchlist):
    all_data = {}
    for sym in watchlist:
        path = f"data/{sym}_1m.json"
        if not os.path.exists(path):
            print(f"❌ Missing file: {path} — skipping {sym}")
            continue
        with open(path, "r") as f:
            raw = json.load(f)
            # tolerant to two formats: {"candles": [...]} or top-level list
            candles = raw.get("candles") if isinstance(raw, dict) and raw.get("candles") else raw
            all_data[sym] = candles
    return all_data

# ---------------- Main backtester ----------------
def run_backtest_multi():
    all_data = load_all_data(WATCHLIST)
    if not all_data:
        print("No data found for any symbol. Exiting.")
        return

    # state
    rolling = {sym: [] for sym in WATCHLIST}
    positions = {sym: [] for sym in WATCHLIST}   # list of pos dicts per symbol
    wallet = float(START_WALLET)
    peak_wallet = wallet
    trade_log = []

    # length sync
    max_len = max(len(v) for v in all_data.values())

    for i in range(max_len):
        for sym in WATCHLIST:
            if sym not in all_data:
                continue
            candles = all_data[sym]
            if i >= len(candles):
                continue
            c = candles[i]
            rolling[sym].append(c)

            # ensure positions[sym] is a list
            if positions.get(sym) is None:
                positions[sym] = []

            # pass per-symbol positions list to strategy
            try:
                signal = process_candle(rolling[sym], positions[sym])
            except Exception as e:
                print(f"[{sym}] strategy error: {e}")
                signal = {"event": "NO_SETUP"}

            # ---------- Handle SETUP variants ----------
            # Two supported returns:
            # 1) {"event":"SETUP","setup": {...}}   (single)
            # 2) {"event":"SETUP","setups": [{...}, {...}]} (list)
            if signal.get("event") == "SETUP":
                # collect setups
                setups = []
                if "setups" in signal and isinstance(signal["setups"], list):
                    setups = signal["setups"]
                elif "setup" in signal and isinstance(signal["setup"], dict):
                    setups = [signal["setup"]]

                for st in setups:
                    # st must contain direction, entry, tp, sl OR default to LONG style
                    direction = st.get("direction", "LONG")
                    entry = st["entry"]
                    tp = st["tp"]
                    sl = st["sl"]

                    qty = compute_position(wallet, entry, sl)
                    print(f"\n[{sym}] SETUP dir={direction} entry={entry:.2f} tp={tp:.2f} sl={sl:.2f} qty={qty}")

                    if qty <= 0:
                        print(f"[{sym}] SKIP — qty=0")
                        continue

                    pos = {
                        "direction": direction,
                        "entry": entry,
                        "tp": tp,
                        "sl": sl,
                        "entry_filled": None,
                        "qty": qty,
                        "setup_at": st.get("setup_at")
                    }
                    positions[sym].append(pos)
                # done handling setups; continue to next symbol
                continue

            # ---------- ENTRY logic ----------
            # For each open position with entry_filled is None, check if this candle touches entry
            pos_list = positions[sym]
            if pos_list:
                for pos in list(pos_list):  # iterate copy because we may remove
                    if pos["entry_filled"] is not None:
                        continue
                    direction = pos["direction"]
                    seq = [c["open"], c["low"], c["high"], c["close"]]
                    filled_flag = False

                    for px in seq:
                        if px is None:
                            continue
                        if direction == "LONG":
                            if px >= pos["entry"]:
                                filled_price = apply_slippage(pos["entry"], "LONG", True)
                                pos["entry_filled"] = filled_price
                                pos["fill_time"] = c["time"]
                                print(f"[{sym}] LONG FILLED @ {filled_price:.2f} x {pos['qty']}")
                                filled_flag = True
                                break
                        else:  # SHORT: fill when price touches/breaks entry (which is a breakdown price)
                            if px <= pos["entry"]:
                                filled_price = apply_slippage(pos["entry"], "SHORT", True)
                                pos["entry_filled"] = filled_price
                                pos["fill_time"] = c["time"]
                                print(f"[{sym}] SHORT FILLED @ {filled_price:.2f} x {pos['qty']}")
                                filled_flag = True
                                break
                    # if not filled, we simply wait

            # ---------- EXIT logic ----------
            # Strategy may return {"event":"EXIT", "exits":[...]} or {"event":"EXIT", ... single}
            if signal.get("event") == "EXIT":
                exits = []
                if "exits" in signal and isinstance(signal["exits"], list):
                    exits = signal["exits"]
                elif "exit" in signal and isinstance(signal["exit"], dict):
                    exits = [signal["exit"]]
                elif "exit_price" in signal:  # older single-exit format
                    exits = [{"pos": None, "exit_price": signal["exit_price"], "reason": signal.get("exit_reason"), "pnl": signal.get("pnl")}]

                # If exits include pos objects (from new opening-order process), handle them.
                # Otherwise, we will try to match based on TP/SL touched using current candle seq.
                if exits:
                    for ex in exits:
                        pos_ref = ex.get("pos")
                        exit_price = ex.get("exit_price", None)
                        reason = ex.get("reason", "EXIT")
                        pnl_unit = ex.get("pnl", None)

                        # If pos_ref is provided (object reference), use it
                        if pos_ref in positions[sym]:
                            pos = pos_ref
                        else:
                            # try to locate a filled position matching direction and close proximity
                            pos = None
                            for p in positions[sym]:
                                if p["entry_filled"] is None:
                                    continue
                                # simple heuristic: same direction and not yet exited
                                if reason in ("TP", "SL") or True:
                                    pos = p
                                    break

                        if pos is None:
                            # nothing to close
                            continue

                        # If exit_price not provided, compute from pos and reason
                        if exit_price is None:
                            # use tp/sl
                            if reason == "TP":
                                exit_price = pos["tp"]
                            elif reason == "SL":
                                exit_price = pos["sl"]
                            else:
                                exit_price = pos["entry_filled"]

                        qty = pos["qty"]
                        direction = pos["direction"]

                        # gross pnl calculation depends on direction
                        if direction == "LONG":
                            gross = (exit_price - pos["entry_filled"]) * qty
                        else:
                            gross = (pos["entry_filled"] - exit_price) * qty

                        costs = compute_costs(pos["entry_filled"], exit_price, qty, direction)
                        net = gross - costs

                        wallet += net
                        peak_wallet = max(peak_wallet, wallet)

                        print(f"[{sym}] EXIT {reason} ({direction}) @ {exit_price:.2f} | Gross={gross:.2f}, Costs={costs:.2f}, Net={net:.2f} | Wallet=₹{wallet:.2f}")

                        trade_log.append({
                            "symbol": sym,
                            "direction": direction,
                            "entry": pos["entry_filled"],
                            "exit": exit_price,
                            "qty": qty,
                            "gross": gross,
                            "costs": costs,
                            "net": net,
                            "reason": reason,
                            "setup_at": pos.get("setup_at"),
                            "fill_time": pos.get("fill_time")
                        })

                        # remove position
                        try:
                            positions[sym].remove(pos)
                        except ValueError:
                            pass

                # if no explicit exits object returned, we still check current candle for TP/SL on filled positions
            # Additionally, do passive TP/SL checking per filled positions in case strategy didn't return explicit EXIT
            # (this keeps compatibility with older single-position strategies)
            # We'll inspect the last candle sequence and close positions if TP/SL touched.
            seq = [c["open"], c["high"], c["low"], c["close"]]
            for pos in list(positions[sym]):
                if pos["entry_filled"] is None:
                    continue
                direction = pos["direction"]
                touched = False
                exit_price = None
                reason = None

                # For LONG, TP when px >= tp, SL when px <= sl
                # For SHORT, TP when px <= tp, SL when px >= sl
                for px in seq:
                    if px is None:
                        continue
                    if direction == "LONG":
                        if px >= pos["tp"]:
                            exit_price = apply_slippage(pos["tp"], "LONG", False)
                            reason = "TP"
                            touched = True
                            break
                        if px <= pos["sl"]:
                            exit_price = apply_slippage(pos["sl"], "LONG", False)
                            reason = "SL"
                            touched = True
                            break
                    else:  # SHORT
                        if px <= pos["tp"]:
                            exit_price = apply_slippage(pos["tp"], "SHORT", False)
                            reason = "TP"
                            touched = True
                            break
                        if px >= pos["sl"]:
                            exit_price = apply_slippage(pos["sl"], "SHORT", False)
                            reason = "SL"
                            touched = True
                            break

                if touched and exit_price is not None:
                    qty = pos["qty"]
                    if direction == "LONG":
                        gross = (exit_price - pos["entry_filled"]) * qty
                    else:
                        gross = (pos["entry_filled"] - exit_price) * qty
                    costs = compute_costs(pos["entry_filled"], exit_price, qty, direction)
                    net = gross - costs
                    wallet += net
                    peak_wallet = max(peak_wallet, wallet)

                    print(f"[{sym}] AUTO-EXIT {reason} ({direction}) @ {exit_price:.2f} | Gross={gross:.2f}, Costs={costs:.2f}, Net={net:.2f} | Wallet=₹{wallet:.2f}")

                    trade_log.append({
                        "symbol": sym,
                        "direction": direction,
                        "entry": pos["entry_filled"],
                        "exit": exit_price,
                        "qty": qty,
                        "gross": gross,
                        "costs": costs,
                        "net": net,
                        "reason": reason,
                        "setup_at": pos.get("setup_at"),
                        "fill_time": pos.get("fill_time")
                    })

                    try:
                        positions[sym].remove(pos)
                    except ValueError:
                        pass

    # ---------------- SUMMARY ----------------
    total_net = sum(t["net"] for t in trade_log) if trade_log else 0.0
    print("\n============ BACKTEST COMPLETE ============")
    print(f"Start Wallet: ₹{START_WALLET:.2f}")
    print(f"Final Wallet: ₹{wallet:.2f}")
    print(f"Total Net PnL: ₹{wallet - START_WALLET:.2f}")
    print(f"Trades: {len(trade_log)}")
    print(f"Max Drawdown: ₹{peak_wallet - wallet:.2f}")

    # write trades
    out_f = "trade_log.json"
    try:
        with open(out_f, "w") as f:
            json.dump(trade_log, f, indent=2)
        print(f"Trade log written: {out_f}")
    except Exception as e:
        print("Could not write trade log:", e)

if __name__ == "__main__":
    run_backtest_multi()
