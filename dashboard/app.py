"""
Web Dashboard - Hien thi tin hieu truc quan + Learning Stats
"""

import os
import sys
import json
import threading
import time

# Fix Unicode encoding for Windows console
if sys.platform == 'win32':
    os.system('chcp 65001 >nul 2>&1')
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

from datetime import datetime
from flask import Flask, render_template, jsonify, request
from flask_socketio import SocketIO

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Default settings (fallback if config import fails)
WEB_HOST = "0.0.0.0"
WEB_PORT = 5000

try:
    from config import settings
    WEB_HOST = settings.WEB_HOST
    WEB_PORT = settings.WEB_PORT
except Exception as e:
    print(f"[Dashboard] Cannot import config: {e}")

app = Flask(__name__,
            template_folder="templates",
            static_folder="static")
app.config["SECRET_KEY"] = "crypto-finder-bot-secret"
socketio = SocketIO(app, cors_allowed_origins="*")

# Store signals in memory
signals_store = []

# Path to signals history file
HISTORY_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "signals_history.json")


def calc_quality_score(sig, risk):
    """Tinh quality_score cho moi signal - STRICT version"""
    score = sig.get("score", 0)
    direction = sig.get("direction", "")
    consensus = sig.get("consensus_pct", 0)
    regime = sig.get("regime", {}).get("regime", "unknown")
    rr = risk.get("rr_ratio", 0)
    funding = sig.get("funding_rate", 0) or 0
    long_count = sig.get("long_count", 0)
    short_count = sig.get("short_count", 0)

    htf = sig.get("htf", {})
    mtf = sig.get("mtf", {})
    ltf = sig.get("ltf", {})
    htf_d = htf.get("direction", "neutral")
    mtf_d = mtf.get("direction", "neutral")
    ltf_d = ltf.get("direction", "neutral")
    htf_adx = htf.get("adx", 0)
    mtf_adx = mtf.get("adx", 0)
    adx = ltf.get("adx", 0)
    rsi = ltf.get("rsi", 50)
    stoch_k = ltf.get("stoch", {}).get("k", 50)

    qs = score

    # === BONUSES ===

    # Consensus
    if consensus >= 90: qs += 15
    elif consensus >= 85: qs += 12
    elif consensus >= 80: qs += 10
    elif consensus >= 75: qs += 7
    elif consensus >= 70: qs += 3

    # 3 TF alignment (RAT QUAN TRONG)
    if htf_d == direction and mtf_d == direction and ltf_d == direction:
        qs += 20
    elif htf_d == direction and mtf_d == direction:
        qs += 10
    elif htf_d == direction and ltf_d == direction:
        qs += 8
    elif mtf_d == direction and ltf_d == direction:
        qs += 5

    # ADX (chi tinh khi co gia tri > 0)
    adx_vals = [a for a in [htf_adx, mtf_adx, adx] if a and a > 0]
    strong_adx = sum(1 for a in adx_vals if a >= 30)
    vstrong = sum(1 for a in adx_vals if a >= 45)
    if vstrong >= 2: qs += 12
    elif strong_adx >= 2: qs += 8
    elif strong_adx >= 1: qs += 3

    # R:R
    if rr >= 3.0: qs += 8
    elif rr >= 2.5: qs += 4

    # Regime
    if direction == "long" and regime == "trending_up": qs += 8
    elif direction == "short" and regime == "trending_down": qs += 8

    # Funding
    if direction == "short" and funding < 0: qs += 3
    elif direction == "long" and funding > 0: qs += 3

    # Indicators count
    aligned = max(long_count, short_count)
    if aligned >= 9: qs += 8
    elif aligned >= 8: qs += 5
    elif aligned >= 7: qs += 3

    # EMA
    ema = ltf.get("ema", {})
    if isinstance(ema, dict):
        if direction == "long" and ema.get("ema_9", 0) > ema.get("ema_21", 0) > ema.get("ema_50", 0):
            qs += 5
        elif direction == "short" and ema.get("ema_9", 0) < ema.get("ema_21", 0) < ema.get("ema_50", 0):
            qs += 5

    # Structure
    struct = ltf.get("structure", {})
    if isinstance(struct, dict):
        if direction == "short" and struct.get("bos_bearish"): qs += 5
        elif direction == "long" and struct.get("bos_bullish"): qs += 5
        if direction == "short" and struct.get("trend") == "downtrend": qs += 3
        elif direction == "long" and struct.get("trend") == "uptrend": qs += 3

    # Candles
    candles = ltf.get("candlestick", [])
    if isinstance(candles, list):
        if direction == "short" and "THREE_BLACK_CROWS" in candles: qs += 3
        elif direction == "long" and "THREE_WHITE_SOLDIERS" in candles: qs += 3

    # === PENALTIES (can doi) ===

    # MTF nguoc direction = BAD
    if mtf_d != "neutral" and mtf_d != direction: qs -= 10
    elif mtf_d != direction: qs -= 3

    # HTF nguoc direction = VERY BAD
    if htf_d != "neutral" and htf_d != direction: qs -= 15

    # RSI overbought cho short / oversold cho long
    if direction == "long" and rsi > 70: qs -= 8
    elif direction == "long" and rsi > 65: qs -= 3
    elif direction == "short" and rsi < 30: qs -= 8
    elif direction == "short" and rsi < 35: qs -= 3

    # Stoch overbought cho short / oversold cho long
    if direction == "long" and stoch_k > 80: qs -= 8
    elif direction == "long" and stoch_k > 70: qs -= 3
    elif direction == "short" and stoch_k < 20: qs -= 8
    elif direction == "short" and stoch_k < 30: qs -= 3

    # ADX weak = trend khong manh
    if not adx_vals or all(a < 20 for a in adx_vals): qs -= 5

    # Regime nguoc direction
    if direction == "long" and regime == "trending_down": qs -= 8
    elif direction == "short" and regime == "trending_up": qs -= 8

    return max(qs, 0)


def get_quality_rating(qs):
    """Chuyen quality_score sang rating"""
    if qs >= 100:
        return "PLATINUM", "\U0001f48e"
    elif qs >= 85:
        return "GOLD", "\U0001f947"
    elif qs >= 70:
        return "SILVER", "\U0001f948"
    else:
        return "BRONZE", "\U0001f949"


def load_signals_from_file():
    """Load signals tu file JSON"""
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, "r") as f:
                data = json.load(f)

            # Clear old data
            signals_store.clear()

            for item in data[-500:]:
                # Giu nguyen cau truc {signal: {...}, risk: {...}, ...}
                sig = item.get("signal", item)
                risk = item.get("risk", {})

                # Tinh quality_score va rating moi
                qs = calc_quality_score(sig, risk)
                rating_text, rating_emoji = get_quality_rating(qs)

                # Tao entry cho dashboard voi day du fields
                entry = {
                    "signal": {
                        "symbol": sig.get("symbol", ""),
                        "direction": sig.get("direction", ""),
                        "strength": rating_text,
                        "score": sig.get("score", 0),
                        "quality_score": qs,
                        "trade_type": sig.get("trade_type", ""),
                        "entry_price": sig.get("entry_price", risk.get("entry", 0)),
                        "confidence": sig.get("confidence", 0),
                        "rating": {"rank": rating_text, "emoji": rating_emoji},
                        "regime": sig.get("regime", {}),
                        "leverage_info": sig.get("leverage_info", {}),
                        "multi_tf_aligned": sig.get("multi_tf_aligned", False),
                        "confluence_score": sig.get("confluence_score", 0),
                        "htf": sig.get("htf", {}),
                        "mtf": sig.get("mtf", {}),
                        "ltf": sig.get("ltf", {}),
                        "funding_rate": sig.get("funding_rate"),
                        "open_interest": sig.get("open_interest"),
                        "consensus_pct": sig.get("consensus_pct", 0),
                        "long_count": sig.get("long_count", 0),
                        "short_count": sig.get("short_count", 0),
                        "signal_type": sig.get("signal_type", "unknown"),
                    },
                    "risk": {
                        "entry": risk.get("entry", sig.get("entry_price", 0)),
                        "sl": risk.get("sl", 0),
                        "sl_pct": risk.get("sl_pct", 0),
                        "tps": risk.get("tps", []),
                        "rr_ratio": risk.get("rr_ratio", 0),
                        "leverage": risk.get("leverage", 1),
                        "risk_pct": risk.get("risk_pct", 0),
                        "position": risk.get("position", {}),
                        "liquidation_price": risk.get("liquidation_price", 0),
                        "atr": risk.get("atr", 0),
                        "atr_pct": risk.get("atr_pct", 0),
                    },
                    "timestamp": item.get("timestamp", ""),
                    "status": item.get("status", "active"),
                    "tp_hits": item.get("tp_hits", []),
                }
                signals_store.append(entry)

            print(f"[Dashboard] Loaded {len(signals_store)} signals from history")
        else:
            print(f"[Dashboard] History file not found: {HISTORY_FILE}")
    except Exception as e:
        print(f"[Dashboard] Cannot load signals history: {e}")


def check_outcomes_in_store():
    """Kiem tra TP/SL hits cho cac signal active trong signals_store"""
    try:
        import requests as req
        resp = req.get("https://fapi.binance.com/fapi/v1/ticker/price", timeout=10)
        if resp.status_code != 200:
            return
        tickers = {t["symbol"]: float(t["price"]) for t in resp.json()}
    except Exception:
        return

    updated = False
    for entry in signals_store:
        status = entry.get("status", "active")
        if status not in ("active", None, "", "N/A"):
            continue

        sig = entry.get("signal", {})
        risk = entry.get("risk", {})
        symbol = sig.get("symbol", "")
        if symbol not in tickers:
            continue

        price = tickers[symbol]
        direction = sig.get("direction", "")
        sl = risk.get("sl", 0)
        tps = risk.get("tps", [])
        tp_prices = [tp.get("price", 0) if isinstance(tp, dict) else tp for tp in tps]

        # Check SL
        if sl > 0:
            if direction == "long" and price <= sl:
                entry["status"] = "sl_hit"
                updated = True
                continue
            elif direction == "short" and price >= sl:
                entry["status"] = "sl_hit"
                updated = True
                continue

        # Check TPs
        tp_hits = entry.get("tp_hits", [])
        for i, tp in enumerate(tp_prices):
            if tp > 0 and i not in tp_hits:
                if direction == "long" and price >= tp:
                    tp_hits.append(i)
                    updated = True
                elif direction == "short" and price <= tp:
                    tp_hits.append(i)
                    updated = True

        entry["tp_hits"] = tp_hits

        # Update status based on TP hits
        if entry.get("status") != "sl_hit":
            if len(tp_hits) >= 3:
                entry["status"] = "tp3_hit"
                updated = True
            elif len(tp_hits) >= 2:
                entry["status"] = "tp2_hit"
                updated = True
            elif len(tp_hits) >= 1:
                entry["status"] = "tp1_hit"
                updated = True
            else:
                entry["status"] = "active"

    # Save back to file if updated
    if updated:
        try:
            with open(HISTORY_FILE, "w") as f:
                json.dump(signals_store, f, indent=2, default=str)
            print(f"[Dashboard] Updated signal outcomes")
        except Exception:
            pass


def auto_refresh_loop():
    """Tu dong refresh signals tu file moi 30 giay + check outcomes"""
    while True:
        try:
            time.sleep(30)
            if os.path.exists(HISTORY_FILE):
                load_signals_from_file()
                check_outcomes_in_store()
        except Exception:
            pass


# Load signals on startup
load_signals_from_file()
check_outcomes_in_store()

# Start auto-refresh thread
refresh_thread = threading.Thread(target=auto_refresh_loop, daemon=True)
refresh_thread.start()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/api/stats")
def get_stats():
    """API lay thong ke tong hop"""
    if not signals_store:
        return jsonify({
            "total": 0, "strong": 0, "medium": 0, "weak": 0,
            "long_count": 0, "short_count": 0,
            "tp1_hits": 0, "tp2_hits": 0, "tp3_hits": 0, "sl_hits": 0,
            "tp_sl_ratio": 0, "win_rate": 0,
            "platinum": 0, "gold": 0, "silver": 0, "bronze": 0,
        })

    # Only count active signals (not TP/SL hit)
    active_signals = [s for s in signals_store if s.get("status", "active") in ("active", None, "", "N/A")]
    total = len(active_signals)
    long_count = len([s for s in active_signals if s.get("signal", {}).get("direction") == "long"])
    short_count = len([s for s in active_signals if s.get("signal", {}).get("direction") == "short"])

    # Rating counts (active only)
    platinum = len([s for s in active_signals if s.get("signal", {}).get("strength") == "PLATINUM"])
    gold = len([s for s in active_signals if s.get("signal", {}).get("strength") == "GOLD"])
    silver = len([s for s in active_signals if s.get("signal", {}).get("strength") == "SILVER"])
    bronze = len([s for s in active_signals if s.get("signal", {}).get("strength") == "BRONZE"])

    # TP/SL hits
    tp1_hits = 0
    tp2_hits = 0
    tp3_hits = 0
    sl_hits = 0

    for s in signals_store:
        status = s.get("status", "")
        tp_hits = s.get("tp_hits", [])

        if status == "sl_hit":
            sl_hits += 1
        if 0 in tp_hits or status == "tp1_hit":
            tp1_hits += 1
        if 1 in tp_hits or status == "tp2_hit":
            tp2_hits += 1
        if 2 in tp_hits or status == "tp3_hit":
            tp3_hits += 1

    # TP/SL ratio
    total_tp = tp1_hits + tp2_hits + tp3_hits
    tp_sl_ratio = round(total_tp / sl_hits, 2) if sl_hits > 0 else total_tp

    # Win rate
    resolved = sl_hits + tp1_hits
    win_rate = round(tp1_hits / resolved * 100, 1) if resolved > 0 else 0

    return jsonify({
        "total": total,
        "strong": platinum + gold,
        "medium": silver,
        "weak": bronze,
        "long_count": long_count,
        "short_count": short_count,
        "platinum": platinum,
        "gold": gold,
        "silver": silver,
        "bronze": bronze,
        "tp1_hits": tp1_hits,
        "tp2_hits": tp2_hits,
        "tp3_hits": tp3_hits,
        "sl_hits": sl_hits,
        "tp_sl_ratio": tp_sl_ratio,
        "win_rate": win_rate,
    })


@app.route("/api/signals")
def get_signals():
    """API lay tat ca signals"""
    limit = request.args.get("limit", 200, type=int)
    trade_type = request.args.get("type", "all")
    status_filter = request.args.get("status", "all")

    filtered = signals_store
    if trade_type != "all":
        filtered = [s for s in filtered if s.get("signal", {}).get("trade_type") == trade_type]
    if status_filter != "all":
        filtered = [s for s in filtered if s.get("status") == status_filter]

    return jsonify({
        "signals": filtered[-limit:],
        "total": len(filtered),
        "timestamp": datetime.utcnow().isoformat(),
    })


@app.route("/api/add_signal", methods=["POST"])
def add_signal():
    """API them signal moi (tu scanner)"""
    data = request.json
    if data:
        signals_store.append(data)
        # Keep only last 500 signals
        if len(signals_store) > 500:
            signals_store.pop(0)
        socketio.emit("new_signal", data)
    return jsonify({"status": "ok"})


@app.route("/api/find_signals")
def find_signals():
    """API tim signal TOT NHAT - loc ky chi lay 2-3 signal xuat sac nhat"""
    try:
        best_signals = []
        for item in signals_store:
            status = item.get("status", "active")
            if status not in ("active", None, "", "N/A"):
                continue

            sig = item.get("signal", {})
            risk = item.get("risk", {})

            score = sig.get("score", 0)
            direction = sig.get("direction", "")
            consensus = sig.get("consensus_pct", 0)
            multi_tf = sig.get("multi_tf_aligned", False)
            rsi = sig.get("ltf", {}).get("rsi", 50)
            adx = sig.get("ltf", {}).get("adx", 0)
            stoch_k = sig.get("ltf", {}).get("stoch", {}).get("k", 50) if isinstance(sig.get("ltf", {}).get("stoch"), dict) else 50
            regime = sig.get("regime", {}).get("regime", "unknown")
            signal_type = sig.get("signal_type", "unknown")
            rr = risk.get("rr_ratio", 0)
            long_count = sig.get("long_count", 0)
            short_count = sig.get("short_count", 0)
            funding = sig.get("funding_rate", 0)
            if funding is None:
                funding = 0

            htf = sig.get("htf", {})
            mtf = sig.get("mtf", {})
            ltf = sig.get("ltf", {})
            htf_adx = htf.get("adx", 0)
            mtf_adx = mtf.get("adx", 0)
            htf_direction = htf.get("direction", "neutral")
            mtf_direction = mtf.get("direction", "neutral")
            ltf_direction = ltf.get("direction", "neutral")

            # ========== FILTER CO BAN (BAT BUOC) ==========

            # 1. Multi-TF aligned - BAT BUOC
            if not multi_tf:
                continue

            # 2. Score >= 50
            if score < 50:
                continue

            # 3. Consensus >= 70%
            if consensus < 70:
                continue

            # 4. ADX >= 25 tren LTF
            if adx < 25:
                continue

            # 5. Regime alignment - KHONG nguoc trend
            if direction == "long" and regime in ("trending_down",):
                continue
            if direction == "short" and regime in ("trending_up",):
                continue

            # 6. RSI hop ly (KHONG overbought/oversold cuc doan)
            if direction == "long" and rsi > 75:
                continue
            if direction == "short" and rsi < 25:
                continue

            # 7. Stochastic hop ly
            if direction == "long" and stoch_k > 85:
                continue
            if direction == "short" and stoch_k < 15:
                continue

            # 8. HTF khong nguoc trend
            if htf_direction != "neutral" and htf_direction != direction:
                continue

            # 9. MTF khong nguoc trend (chi bo qua neutral)
            if mtf_direction != "neutral" and mtf_direction != direction:
                continue

            # ========== TINH DIEM CHAT LUONG (STRICT) ==========
            quality_score = score
            reasons = []

            # --- Consensus bonus ---
            if consensus >= 90:
                quality_score += 15; reasons.append("Consensus cuc cao")
            elif consensus >= 85:
                quality_score += 12; reasons.append("Consensus rat cao")
            elif consensus >= 80:
                quality_score += 10; reasons.append("Consensus cao")
            elif consensus >= 75:
                quality_score += 7; reasons.append("Consensus on dinh")
            elif consensus >= 70:
                quality_score += 3

            # --- Multi-TF bonus (RAT QUAN TRONG) ---
            all_same = (htf_direction == direction and mtf_direction == direction and ltf_direction == direction)
            two_htf_mtf = (htf_direction == direction and mtf_direction == direction)
            two_htf_ltf = (htf_direction == direction and ltf_direction == direction)
            two_mtf_ltf = (mtf_direction == direction and ltf_direction == direction)
            if all_same:
                quality_score += 20; reasons.append("3 TF dong thuan")
            elif two_htf_mtf:
                quality_score += 10; reasons.append("HTF+MTF dong thuan")
            elif two_htf_ltf:
                quality_score += 8; reasons.append("HTF+LTF dong thuan")
            elif two_mtf_ltf:
                quality_score += 5; reasons.append("MTF+LTF dong thuan")

            # --- ADX bonus (chi tinh khi > 0) ---
            adx_vals = [a for a in [htf_adx, mtf_adx, adx] if a and a > 0]
            strong_adx_count = sum(1 for a in adx_vals if a >= 30)
            very_strong_adx = sum(1 for a in adx_vals if a >= 45)
            if very_strong_adx >= 2:
                quality_score += 12; reasons.append("ADX cuc manh")
            elif strong_adx_count >= 2:
                quality_score += 8; reasons.append("ADX manh")
            elif strong_adx_count >= 1:
                quality_score += 3

            # --- R:R bonus ---
            if rr >= 3.0:
                quality_score += 8; reasons.append("R:R cao")
            elif rr >= 2.5:
                quality_score += 4; reasons.append("R:R tot")

            # --- Regime alignment bonus ---
            if direction == "long" and regime == "trending_up":
                quality_score += 8; reasons.append("Uptrend")
            elif direction == "short" and regime == "trending_down":
                quality_score += 8; reasons.append("Downtrend")

            # --- Funding rate bonus ---
            if direction == "short" and funding < 0:
                quality_score += 3; reasons.append("Funding thuan SHORT")
            elif direction == "long" and funding > 0:
                quality_score += 3; reasons.append("Funding thuan LONG")

            # --- Indicator count bonus ---
            aligned = max(long_count, short_count)
            if aligned >= 9:
                quality_score += 8; reasons.append(f"{aligned} indicators dong thuan")
            elif aligned >= 8:
                quality_score += 5; reasons.append(f"{aligned} indicators")
            elif aligned >= 7:
                quality_score += 3

            # --- EMA alignment bonus ---
            ema_data = ltf.get("ema", {})
            if isinstance(ema_data, dict):
                if direction == "long" and ema_data.get("ema_9", 0) > ema_data.get("ema_21", 0) > ema_data.get("ema_50", 0):
                    quality_score += 5; reasons.append("EMA Bullish aligned")
                elif direction == "short" and ema_data.get("ema_9", 0) < ema_data.get("ema_21", 0) < ema_data.get("ema_50", 0):
                    quality_score += 5; reasons.append("EMA Bearish aligned")

            # --- Structure bonus ---
            structure = ltf.get("structure", {})
            if isinstance(structure, dict):
                if direction == "short" and structure.get("bos_bearish"):
                    quality_score += 5; reasons.append("BOS Bearish")
                elif direction == "long" and structure.get("bos_bullish"):
                    quality_score += 5; reasons.append("BOS Bullish")
                if direction == "short" and structure.get("trend") == "downtrend":
                    quality_score += 3
                elif direction == "long" and structure.get("trend") == "uptrend":
                    quality_score += 3

            # --- Candlestick bonus ---
            candles = ltf.get("candlestick", [])
            if isinstance(candles, list):
                if direction == "short" and "THREE_BLACK_CROWS" in candles:
                    quality_score += 3; reasons.append("Three Black Crows")
                elif direction == "long" and "THREE_WHITE_SOLDIERS" in candles:
                    quality_score += 3; reasons.append("Three White Soldiers")

            # --- PENALTIES (can doi) ---
            # MTF nguoc direction = BAD
            if mtf_direction != "neutral" and mtf_direction != direction:
                quality_score -= 10; reasons.append("MTF nguoc trend")
            elif mtf_direction != direction:
                quality_score -= 3

            # HTF nguoc direction = VERY BAD
            if htf_direction != "neutral" and htf_direction != direction:
                quality_score -= 15; reasons.append("HTF nguoc trend")

            # RSI overbought cho short / oversold cho long
            if direction == "long" and rsi > 70:
                quality_score -= 8
            elif direction == "long" and rsi > 65:
                quality_score -= 3
            elif direction == "short" and rsi < 30:
                quality_score -= 8
            elif direction == "short" and rsi < 35:
                quality_score -= 3

            # Stoch overbought cho short / oversold cho long
            if direction == "long" and stoch_k > 80:
                quality_score -= 8
            elif direction == "long" and stoch_k > 70:
                quality_score -= 3
            elif direction == "short" and stoch_k < 20:
                quality_score -= 8
            elif direction == "short" and stoch_k < 30:
                quality_score -= 3

            # ADX weak
            if not adx_vals or all(a < 20 for a in adx_vals):
                quality_score -= 5

            # Regime nguoc direction
            if direction == "long" and regime == "trending_down":
                quality_score -= 8
            elif direction == "short" and regime == "trending_up":
                quality_score -= 8

            quality_score = max(quality_score, 0)

            # --- Rating ---
            if quality_score >= 100:
                rating_text = "PLATINUM"
                rating_emoji = "💎"
            elif quality_score >= 85:
                rating_text = "GOLD"
                rating_emoji = "🥇"
            elif quality_score >= 70:
                rating_text = "SILVER"
                rating_emoji = "🥈"
            else:
                rating_text = "BRONZE"
                rating_emoji = "🥉"

            best_signals.append({
                "symbol": sig.get("symbol", ""),
                "direction": direction.upper(),
                "score": score,
                "quality_score": quality_score,
                "strength": sig.get("strength", ""),
                "signal_type": signal_type,
                "entry": risk.get("entry", 0),
                "sl": risk.get("sl", 0),
                "sl_pct": risk.get("sl_pct", 0),
                "tp1": risk.get("tps", [{}])[0].get("price", 0) if risk.get("tps") else 0,
                "tp2": risk.get("tps", [{}])[1].get("price", 0) if len(risk.get("tps", [])) > 1 else 0,
                "tp3": risk.get("tps", [{}])[2].get("price", 0) if len(risk.get("tps", [])) > 2 else 0,
                "tp4": risk.get("tps", [{}])[3].get("price", 0) if len(risk.get("tps", [])) > 3 else 0,
                "tp5": risk.get("tps", [{}])[4].get("price", 0) if len(risk.get("tps", [])) > 4 else 0,
                "rr_ratio": rr,
                "leverage": risk.get("leverage", 1),
                "consensus_pct": consensus,
                "multi_tf_aligned": multi_tf,
                "regime": regime,
                "rsi": round(rsi, 1) if isinstance(rsi, float) else rsi,
                "adx": round(adx, 1) if isinstance(adx, float) else adx,
                "htf_adx": round(htf_adx, 1) if isinstance(htf_adx, float) else htf_adx,
                "mtf_adx": round(mtf_adx, 1) if isinstance(mtf_adx, float) else mtf_adx,
                "funding_rate": round(funding, 6) if isinstance(funding, float) else funding,
                "long_count": long_count,
                "short_count": short_count,
                "reasons": reasons,
                "rating_text": rating_text,
                "rating_emoji": rating_emoji,
                "timestamp": item.get("timestamp", ""),
            })

        # Sort by quality_score DESC
        best_signals.sort(key=lambda x: x["quality_score"], reverse=True)

        # Gan priority (thu tu uu tien)
        for i, sig in enumerate(best_signals):
            sig["priority"] = i + 1

        # Chi lay TOP 3
        top_signals = best_signals[:3]

        result = {
            "total_signals": len(signals_store),
            "filtered_signals": len(best_signals),
            "best_signals": top_signals,
            "all_candidates": best_signals,
            "message": f"Tim thay {len(best_signals)} signal tot, hien thi top {len(top_signals)}",
            "timestamp": datetime.utcnow().isoformat(),
        }

        return jsonify(result)

    except Exception as e:
        return jsonify({"error": str(e), "best_signals": [], "all_candidates": []})


def run_dashboard():
    """Chay dashboard server"""
    port = int(os.environ.get("PORT", WEB_PORT))
    print(f"Dashboard running at http://{WEB_HOST}:{port}")
    socketio.run(app, host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    run_dashboard()
