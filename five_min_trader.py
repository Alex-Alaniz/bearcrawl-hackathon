#!/usr/bin/env python3
"""
🚀 Polymarket 5-Minute Crypto Paper Trader
==========================================
Monitors BTC/ETH 5-min markets on Polymarket.
Uses Grok API for real-time X sentiment signals.
Paper trades $500 budget, logs everything, calculates P&L.

Usage:
  python3 five_min_trader.py              # Run once (single cycle)
  python3 five_min_trader.py --loop       # Run continuously
  python3 five_min_trader.py --report     # Print P&L report
  python3 five_min_trader.py --status     # Quick status check
"""

import os
import sys
import json
import time
import math
import signal
import logging
import argparse
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ─── Config ───────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data" / "5min_trades"
LOG_FILE = DATA_DIR / "trader.log"
POSITIONS_FILE = DATA_DIR / "paper_positions.json"
TRADES_FILE = DATA_DIR / "paper_trades.jsonl"
PNL_FILE = DATA_DIR / "pnl_summary.json"
TRADE_BUFFER_FILE = DATA_DIR / "trade_buffer.jsonl"  # Buffered trades for summary posting

GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Paper trading config
STARTING_BALANCE = 500.0
MAX_TRADE_SIZE = 50.0       # Max $50 per trade
MIN_TRADE_SIZE = 10.0       # Min $10 per trade
MAX_OPEN_POSITIONS = 8      # Max concurrent positions
MIN_CONFIDENCE = 0.56       # Minimum signal confidence to trade (>50% = have edge)
MIN_EDGE = 0.0              # Price edge not required - momentum signal IS the edge
TRADE_COOLDOWN_SEC = 90     # Seconds between trades on same asset

# Assets to trade
ASSETS = ["btc", "eth"]

# ─── Logging ──────────────────────────────────────────────────────────────────

DATA_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_FILE),
    ]
)
log = logging.getLogger("5min_trader")

# ─── Environment ──────────────────────────────────────────────────────────────

def load_env():
    """Load credentials from .env or ~/.claude/agent-credentials.env"""
    env_files = [
        Path.home() / ".claude" / "agent-credentials.env",
        BASE_DIR / ".env",
    ]
    for ef in env_files:
        if ef.exists():
            with open(ef) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k, v = k.strip(), v.strip()
                        if v and not v.startswith("${"):
                            os.environ.setdefault(k, v)

load_env()

XAI_API_KEY = os.environ.get("XAI_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "-1003329170074")

# ─── Braintrust Observability ─────────────────────────────────────────────────
# Braintrust is purely optional observability. If it's missing, misconfigured,
# or throws, trades continue unaffected. Never import at module level so a
# missing package never blocks startup.

_bt_logger = None

def _get_bt_logger():
    """Return a Braintrust logger, or None if unavailable."""
    global _bt_logger
    if _bt_logger is not None:
        return _bt_logger
    try:
        import braintrust  # optional dependency
        api_key = os.environ.get("BRAINTRUST_API_KEY", "")
        if not api_key or api_key.startswith("your_key"):
            return None
        _bt_logger = braintrust.init_logger(project="bearcrawl-polymarket")
        log.info("✓ Braintrust logger initialized (project: bearcrawl-polymarket)")
        return _bt_logger
    except Exception as e:
        log.debug(f"Braintrust unavailable (non-critical): {e}")
        return None


def bt_log_trade_open(position: dict, sentiment: dict):
    """Log a trade decision span to Braintrust. Fails silently."""
    try:
        logger = _get_bt_logger()
        if not logger:
            return
        momentum = sentiment.get("momentum", {})
        grok = sentiment.get("grok", {})
        span = logger.start_span(
            name="trade_decision",
            input={
                "asset": position["asset"],
                "market_slug": position["market_slug"],
                "grok_sentiment": grok.get("sentiment", sentiment.get("sentiment", "unknown")),
                "grok_confidence": grok.get("confidence", 0.5),
                "momentum_sentiment": momentum.get("sentiment", "unknown"),
                "momentum_score": momentum.get("confidence", 0.5),
                "price_delta": momentum.get("price_change_pct", 0.0),
                "volume_ratio": momentum.get("vol_ratio", 1.0),
                "signal_source": sentiment.get("signal_source", "unknown"),
                "combined_confidence": position["confidence"],
            },
        )
        span.log(output={
            "direction": position["direction"],
            "entry_price": position["entry_price"],
            "confidence": position["confidence"],
            "edge": position["edge"],
            "cost_basis": position["cost_basis"],
        })
        span.end()
        log.debug(f"Braintrust: trade_decision logged for {position['id']}")
    except Exception as e:
        log.debug(f"Braintrust trade_open log failed (non-critical): {e}")


def bt_log_trade_settlement(position: dict):
    """Log trade settlement with win/loss score to Braintrust. Fails silently."""
    try:
        logger = _get_bt_logger()
        if not logger:
            return
        did_win = position.get("did_win", False)
        resolved = position.get("resolved_direction", "unknown")
        sig = position.get("signal_inputs", {})
        span = logger.start_span(
            name="trade_settlement",
            input={
                "asset": position["asset"],
                "market_slug": position["market_slug"],
                "direction": position["direction"],
                "entry_price": position["entry_price"],
                "confidence": position["confidence"],
                "cost_basis": position["cost_basis"],
                "position_id": position["id"],
                # Signal inputs stored at open time
                "grok_sentiment": sig.get("grok_sentiment", "unknown"),
                "grok_confidence": sig.get("grok_confidence", 0.5),
                "momentum_score": sig.get("momentum_score", 0.5),
                "price_delta": sig.get("price_delta", 0.0),
                "volume_ratio": sig.get("volume_ratio", 1.0),
                "signal_source": sig.get("signal_source", "unknown"),
            },
        )
        span.log(
            output={
                "resolved_direction": resolved,
                "did_win": did_win,
                "pnl": position.get("pnl", 0.0),
                "payout": position.get("payout", 0.0),
            },
            scores={"win": 1.0 if did_win else 0.0},
            expected=resolved,
        )
        span.end()
        log.debug(
            f"Braintrust: trade_settlement logged for {position['id']} "
            f"({'WIN' if did_win else 'LOSS'})"
        )
    except Exception as e:
        log.debug(f"Braintrust settlement log failed (non-critical): {e}")

# ─── HTTP Helpers ─────────────────────────────────────────────────────────────

def http_get(url, timeout=10):
    """Simple HTTP GET returning parsed JSON."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "PolyTrader/1.0", "Accept": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        log.debug(f"GET {url} failed: {e}")
        return None

def http_post(url, data, headers=None, timeout=15):
    """HTTP POST with JSON body."""
    try:
        body = json.dumps(data).encode()
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "PolyTrader/1.0",
                **(headers or {})
            }
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        log.debug(f"POST {url} failed: {e}")
        return None

# ─── Telegram ─────────────────────────────────────────────────────────────────

def telegram_send(msg: str):
    """Send message to Telegram."""
    if not TELEGRAM_BOT_TOKEN:
        log.debug("No Telegram token, skipping notification")
        return
    
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        http_post(url, {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": msg,
            "parse_mode": "HTML"
        })
        log.debug("Telegram message sent")
    except Exception as e:
        log.warning(f"Telegram send failed: {e}")

# ─── Polymarket Market Discovery ──────────────────────────────────────────────

def get_5min_boundary(offset_intervals=0):
    """Get Unix timestamp for a 5-min market boundary."""
    now = int(time.time())
    boundary = (now // 300) * 300
    return boundary + (offset_intervals * 300)

def fetch_market(asset: str, timestamp: int):
    """Fetch a specific 5-min market by asset and timestamp."""
    slug = f"{asset}-updown-5m-{timestamp}"
    data = http_get(f"{GAMMA_API}/events?slug={slug}")
    
    if not data or len(data) == 0:
        return None
    
    event = data[0]
    market = event.get("markets", [{}])[0]
    if not market:
        return None
    
    try:
        prices = json.loads(market.get("outcomePrices", '["0.5","0.5"]'))
        token_ids = json.loads(market.get("clobTokenIds", "[]"))
        outcomes = json.loads(market.get("outcomes", '["Up","Down"]'))
        
        return {
            "asset": asset.upper(),
            "slug": slug,
            "timestamp": timestamp,
            "title": event.get("title", ""),
            "market_id": market.get("id"),
            "condition_id": market.get("conditionId"),
            "clob_token_ids": token_ids,
            "outcomes": outcomes,
            "up_price": float(prices[0]) if prices else 0.5,
            "down_price": float(prices[1]) if prices else 0.5,
            "accepting_orders": market.get("acceptingOrders", False),
            "closed": event.get("closed", False),
            "end_date": event.get("endDate"),
            "volume": float(market.get("volume") or 0),
            "last_trade_price": market.get("lastTradePrice"),
            "best_bid": market.get("bestBid"),
            "best_ask": market.get("bestAsk"),
            "resolution_source": market.get("resolutionSource", ""),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.debug(f"Parse error for {slug}: {e}")
        return None

def get_current_markets():
    """Fetch current and next 5-min markets for all assets."""
    markets = []
    boundary = get_5min_boundary(0)
    
    # Fetch current + next interval for each asset
    for asset in ASSETS:
        for offset in [0, 1]:
            ts = boundary + (offset * 300)
            m = fetch_market(asset, ts)
            if m:
                markets.append(m)
            time.sleep(0.15)
    
    return markets

def check_market_resolution(market: dict):
    """Check if a market has resolved and get result."""
    data = http_get(f"{GAMMA_API}/events?slug={market['slug']}")
    if not data or len(data) == 0:
        return None
    
    event = data[0]
    m = event.get("markets", [{}])[0]
    if not m:
        return None
    
    if not event.get("closed"):
        return None
    
    try:
        prices = json.loads(m.get("outcomePrices", '["0.5","0.5"]'))
        up_price = float(prices[0])
        down_price = float(prices[1])
        
        if up_price > 0.9:
            resolved = "Up"
        elif down_price > 0.9:
            resolved = "Down"
        else:
            return None  # Not yet resolved
        
        return {
            "resolved": resolved,
            "up_price": up_price,
            "down_price": down_price,
            "closed_at": m.get("closedTime"),
        }
    except Exception:
        return None

# ─── Binance Price Momentum ───────────────────────────────────────────────────

# Coinbase Exchange product IDs (US-accessible, same feed as Chainlink BTC/USD)
COINBASE_PRODUCTS = {
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
    "XRP": "XRP-USD",
}

def get_price_momentum(asset: str) -> dict:
    """
    Get short-term price momentum from Coinbase Exchange 1-min candles.
    Compares last 5 candles to determine trend direction.
    Coinbase BTC-USD closely tracks the Chainlink feed used for resolution.
    
    Returns: {sentiment, confidence, summary, candles}
    """
    product = COINBASE_PRODUCTS.get(asset, f"{asset}-USD")
    
    try:
        # Get last 15 1-minute candles from Coinbase Exchange
        # Format: [timestamp, low, high, open, close, volume]
        url = f"https://api.exchange.coinbase.com/products/{product}/candles?granularity=60&limit=15"
        data = http_get(url, timeout=8)
        
        if not data or len(data) < 5:
            return {"sentiment": "neutral", "confidence": 0.5, "summary": "No price data"}
        
        # Coinbase returns newest-first, reverse for chronological order
        data = list(reversed(data))
        
        # Parse candles: [timestamp, low, high, open, close, volume]
        candles = [
            {
                "open": float(c[3]),
                "high": float(c[2]),
                "low": float(c[1]),
                "close": float(c[4]),
                "volume": float(c[5]),
                "is_green": float(c[4]) >= float(c[3]),
            }
            for c in data
        ]
        
        # Last 5 candles for momentum
        recent = candles[-5:]
        last = candles[-1]
        first_recent = candles[-6] if len(candles) >= 6 else candles[0]
        
        # Count green vs red candles
        greens = sum(1 for c in recent if c["is_green"])
        reds = 5 - greens
        
        # Price change over last 5 minutes
        price_change_pct = (last["close"] - first_recent["open"]) / first_recent["open"] * 100
        
        # Volume trend (increasing = stronger signal)
        avg_vol = sum(c["volume"] for c in candles[:-5]) / max(1, len(candles) - 5)
        recent_vol = sum(c["volume"] for c in recent) / 5
        vol_ratio = recent_vol / max(1, avg_vol)
        
        # Strong momentum signals
        if greens >= 4 and price_change_pct > 0.05:
            sentiment = "bullish"
            confidence = min(0.72, 0.55 + (greens / 5) * 0.1 + min(0.07, price_change_pct * 0.5))
            if vol_ratio > 1.5:
                confidence = min(0.78, confidence + 0.05)
        elif reds >= 4 and price_change_pct < -0.05:
            sentiment = "bearish"
            confidence = min(0.72, 0.55 + (reds / 5) * 0.1 + min(0.07, abs(price_change_pct) * 0.5))
            if vol_ratio > 1.5:
                confidence = min(0.78, confidence + 0.05)
        elif greens >= 3 and price_change_pct > 0.02:
            sentiment = "bullish"
            confidence = 0.57
        elif reds >= 3 and price_change_pct < -0.02:
            sentiment = "bearish"
            confidence = 0.57
        else:
            sentiment = "neutral"
            confidence = 0.50
        
        summary = (
            f"{asset} {sentiment.upper()}: {greens}G/{reds}R candles, "
            f"Δ{price_change_pct:+.3f}%, vol_ratio={vol_ratio:.2f}x"
        )
        
        log.info(f"Binance momentum {asset}: {sentiment} ({confidence:.0%}) - {summary}")
        
        return {
            "sentiment": sentiment,
            "confidence": confidence,
            "summary": summary,
            "price_change_pct": price_change_pct,
            "greens": greens,
            "reds": reds,
            "vol_ratio": vol_ratio,
            "current_price": last["close"],
        }
    
    except Exception as e:
        log.warning(f"Price momentum error for {asset}: {e}")
        return {"sentiment": "neutral", "confidence": 0.5, "summary": f"Price data error: {e}"}

# ─── Grok Sentiment ───────────────────────────────────────────────────────────

def get_grok_sentiment(asset: str) -> dict:
    """
    Get broader X sentiment for BTC/ETH using Grok API.
    Used as a secondary signal to confirm momentum.
    Returns: {sentiment: 'bullish'|'bearish'|'neutral', confidence: 0-1, summary: str}
    """
    if not XAI_API_KEY:
        log.debug("No XAI_API_KEY - using price momentum only")
        return {"sentiment": "neutral", "confidence": 0.5, "summary": "No API key"}
    
    prompt = f"""You are a crypto market analyst with access to live X (Twitter) data.

What is the CURRENT market sentiment on X for {asset} in the LAST 30 MINUTES?
Look for: price action discussions, news, whale activity, major moves.

Respond ONLY in this exact JSON format (no other text):
{{
  "sentiment": "bullish" or "bearish" or "neutral",
  "confidence": 0.50 to 0.80,
  "summary": "one sentence, max 100 chars"
}}

Rules:
- If {asset} is moving up strongly on X right now: bullish 0.65+
- If {asset} is moving down strongly on X right now: bearish 0.65+  
- If mixed or unclear: neutral 0.50-0.55
- NEVER go above 0.80 confidence"""
    
    try:
        result = http_post(
            "https://api.x.ai/v1/chat/completions",
            {
                "model": "grok-3",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 150,
            },
            headers={"Authorization": f"Bearer {XAI_API_KEY}"},
            timeout=12
        )
        
        if not result:
            raise ValueError("Empty response from Grok API")
        
        content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
        
        # Extract JSON from response
        start = content.find("{")
        end = content.rfind("}") + 1
        if start >= 0 and end > start:
            parsed = json.loads(content[start:end])
            sentiment = parsed.get("sentiment", "neutral")
            confidence = float(parsed.get("confidence", 0.5))
            summary = parsed.get("summary", "")[:100]
            
            log.info(f"Grok {asset}: {sentiment} ({confidence:.0%}) - {summary}")
            return {
                "sentiment": sentiment,
                "confidence": confidence,
                "summary": summary,
            }
    
    except Exception as e:
        log.debug(f"Grok API error for {asset}: {e}")
    
    return {"sentiment": "neutral", "confidence": 0.5, "summary": "Grok unavailable"}

def _load_adaptive_weights() -> dict:
    """Load self-improving signal weights from disk."""
    try:
        import json as _json
        wf = "data/5min_trades/adaptive_weights.json"
        if os.path.exists(wf):
            with open(wf) as f:
                return _json.load(f)
    except Exception:
        pass
    return {"momentum_weight": 0.7, "grok_weight": 0.3, "momentum_discount": 0.9,
            "grok_only_discount": 0.8, "agree_bonus": 0.05}

def get_combined_sentiment(asset: str) -> dict:
    """
    Combine Coinbase momentum (primary) + Grok (secondary) for a final signal.
    Weights are ADAPTIVE - adjusted by self-improvement loop based on historical accuracy.
    """
    # Load adaptive weights (self-improving)
    w = _load_adaptive_weights()
    m_w = w.get("momentum_weight", 0.7)
    g_w = w.get("grok_weight", 0.3)
    m_disc = w.get("momentum_discount", 0.9)
    g_disc = w.get("grok_only_discount", 0.8)
    agree_bonus = w.get("agree_bonus", 0.05)

    # Primary: price momentum (faster, more reliable for 5-min)
    momentum = get_price_momentum(asset)
    
    # Secondary: Grok X sentiment (broader context, slower)
    grok = get_grok_sentiment(asset)
    
    m_sent = momentum["sentiment"]
    m_conf = momentum["confidence"]
    g_sent = grok["sentiment"]
    g_conf = grok["confidence"]
    
    # Combine signals using ADAPTIVE weights
    if m_sent == g_sent and m_sent != "neutral":
        # Both agree = higher confidence (adaptive bonus)
        combined_conf = min(0.82, (m_conf * m_w + g_conf * g_w) + agree_bonus)
        final_sentiment = m_sent
        signal_source = "momentum+grok agree"
    elif m_sent != "neutral" and (g_sent == "neutral" or g_conf < 0.55):
        # Momentum with weak/neutral Grok (adaptive discount)
        combined_conf = m_conf * m_disc
        final_sentiment = m_sent
        signal_source = "momentum only"
    elif m_sent == "neutral" and g_sent != "neutral" and g_conf >= 0.62:
        # Grok-only signal (adaptive discount)
        combined_conf = g_conf * g_disc
        final_sentiment = g_sent
        signal_source = "grok only"
    elif m_sent != "neutral" and g_sent != "neutral" and m_sent != g_sent:
        # Conflicting signals = skip
        return {
            "sentiment": "neutral",
            "confidence": 0.5,
            "summary": f"Conflicting: momentum={m_sent} vs grok={g_sent}",
            "signal_source": "conflict",
        }
    else:
        final_sentiment = "neutral"
        combined_conf = 0.5
        signal_source = "no signal"
    
    summary = f"[{signal_source}|w:{m_w:.0%}m/{g_w:.0%}g] {momentum['summary']}"
    
    return {
        "sentiment": final_sentiment,
        "confidence": combined_conf,
        "summary": summary,
        "signal_source": signal_source,
        "momentum": momentum,
        "grok": grok,
    }

# ─── Signal Combination ───────────────────────────────────────────────────────

def calculate_signal(market: dict, sentiment: dict) -> dict:
    """
    Combine market data + sentiment to get a trading signal.
    
    Returns: {
        should_trade: bool,
        direction: 'Up'|'Down',
        confidence: float,
        entry_price: float,
        edge: float,
        reasoning: str
    }
    """
    asset = market["asset"]
    up_price = market["up_price"]
    down_price = market["down_price"]
    volume = market["volume"]
    
    # Basic checks
    if not market.get("accepting_orders"):
        return {"should_trade": False, "reason": "Not accepting orders"}
    
    if market.get("closed"):
        return {"should_trade": False, "reason": "Market closed"}
    
    if volume < 5:
        return {"should_trade": False, "reason": f"Volume too low: ${volume:.0f}"}
    
    # Sentiment → direction
    sent = sentiment["sentiment"]
    sent_confidence = sentiment["confidence"]
    
    if sent == "bullish":
        preferred_direction = "Up"
        preferred_price = up_price
        opposed_price = down_price
    elif sent == "bearish":
        preferred_direction = "Down"
        preferred_price = down_price
        opposed_price = up_price
    else:
        # Neutral - look for price imbalance only
        if down_price > 0.6:
            preferred_direction = "Up"
            preferred_price = up_price
            sent_confidence = 0.55
        elif up_price > 0.6:
            preferred_direction = "Down"
            preferred_price = down_price
            sent_confidence = 0.55
        else:
            return {"should_trade": False, "reason": "Neutral sentiment, balanced market"}
    
    # Edge = how much the market misprices our direction
    # If we think it should be 50/50 and the opposing side is priced high,
    # our side is cheap → edge exists
    fair_value = 0.50
    edge = fair_value - preferred_price  # Positive = our side is cheap
    
    # Momentum check: price imbalance signals market expectation
    # If market already agrees with our direction, less edge but more confidence
    if preferred_price < 0.5:
        edge_confidence_boost = 0.05  # Market agrees with us
    else:
        edge_confidence_boost = -0.05  # Market disagrees
    
    total_confidence = sent_confidence + edge_confidence_boost
    total_confidence = max(0.45, min(0.85, total_confidence))
    
    src = sentiment.get("signal_source", "signal")
    reasoning = (
        f"{asset} {preferred_direction} [{src}] ({sent_confidence:.0%}), "
        f"Market: Up={up_price:.3f} Down={down_price:.3f}, "
        f"Edge={edge:+.3f}, Conf={total_confidence:.0%} | "
        f"{sentiment.get('summary', '')}"
    )
    
    should_trade = (
        total_confidence >= MIN_CONFIDENCE and
        (MIN_EDGE == 0.0 or abs(edge) >= MIN_EDGE)
    )
    
    return {
        "should_trade": should_trade,
        "direction": preferred_direction,
        "confidence": total_confidence,
        "entry_price": preferred_price,
        "edge": edge,
        "reasoning": reasoning,
        "not_trading_reason": None if should_trade else (
            f"Conf {total_confidence:.0%}<{MIN_CONFIDENCE:.0%}" if total_confidence < MIN_CONFIDENCE
            else f"Edge {abs(edge):.3f}<{MIN_EDGE:.3f}"
        )
    }

def calculate_position_size(balance: float, confidence: float, open_count: int) -> float:
    """Kelly-inspired position sizing."""
    # Base size: 2-8% of balance depending on confidence
    base_pct = 0.02 + (confidence - 0.5) * 0.12
    size = balance * base_pct
    
    # Scale down if many open positions
    if open_count >= 6:
        size *= 0.5
    elif open_count >= 4:
        size *= 0.75
    
    return max(MIN_TRADE_SIZE, min(MAX_TRADE_SIZE, size))

# ─── Paper Portfolio ──────────────────────────────────────────────────────────

def load_portfolio() -> dict:
    """Load paper trading portfolio."""
    if POSITIONS_FILE.exists():
        with open(POSITIONS_FILE) as f:
            return json.load(f)
    
    return {
        "balance": STARTING_BALANCE,
        "starting_balance": STARTING_BALANCE,
        "open_positions": [],
        "closed_positions": [],
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "total_pnl": 0.0,
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "last_trade_by_asset": {},
    }

def save_portfolio(portfolio: dict):
    """Save paper trading portfolio."""
    portfolio["last_updated"] = datetime.now(timezone.utc).isoformat()
    with open(POSITIONS_FILE, "w") as f:
        json.dump(portfolio, f, indent=2)

def log_trade(trade: dict):
    """Append trade to JSONL log."""
    with open(TRADES_FILE, "a") as f:
        f.write(json.dumps(trade) + "\n")

def open_position(portfolio: dict, market: dict, signal: dict, sentiment: dict = None) -> dict:
    """Open a new paper position."""
    open_count = len(portfolio["open_positions"])
    
    if open_count >= MAX_OPEN_POSITIONS:
        return {"success": False, "reason": "Max positions reached"}
    
    size = calculate_position_size(portfolio["balance"], signal["confidence"], open_count)
    
    if portfolio["balance"] < size:
        size = portfolio["balance"]
    
    if size < MIN_TRADE_SIZE:
        return {"success": False, "reason": f"Insufficient balance (${portfolio['balance']:.2f})"}
    
    entry_price = signal["entry_price"]
    shares = size / entry_price
    
    now = datetime.now(timezone.utc).isoformat()
    
    # Capture raw signal inputs for Braintrust observability at settlement time
    _momentum = (sentiment or {}).get("momentum", {})
    _grok = (sentiment or {}).get("grok", {})
    _signal_inputs = {
        "grok_sentiment": _grok.get("sentiment", (sentiment or {}).get("sentiment", "unknown")),
        "grok_confidence": _grok.get("confidence", 0.5),
        "momentum_sentiment": _momentum.get("sentiment", "unknown"),
        "momentum_score": _momentum.get("confidence", 0.5),
        "price_delta": _momentum.get("price_change_pct", 0.0),
        "volume_ratio": _momentum.get("vol_ratio", 1.0),
        "signal_source": (sentiment or {}).get("signal_source", "unknown"),
    } if sentiment else {}

    position = {
        "id": f"paper_{int(time.time())}_{market['asset'].lower()}",
        "market_slug": market["slug"],
        "market_title": market["title"],
        "asset": market["asset"],
        "direction": signal["direction"],
        "entry_price": entry_price,
        "shares": shares,
        "cost_basis": size,
        "confidence": signal["confidence"],
        "edge": signal["edge"],
        "reasoning": signal["reasoning"],
        "opened_at": now,
        "market_end": market["end_date"],
        "market_id": market["market_id"],
        "status": "open",
        "signal_inputs": _signal_inputs,  # Stored for Braintrust settlement logging
    }
    
    portfolio["balance"] -= size
    portfolio["open_positions"].append(position)
    portfolio["total_trades"] += 1
    portfolio["last_trade_by_asset"][market["asset"]] = time.time()
    
    save_portfolio(portfolio)
    log_trade({**position, "event": "open"})
    
    log.info(
        f"📈 PAPER TRADE: {market['asset']} {signal['direction']} "
        f"${size:.2f} @ {entry_price:.3f} | Conf: {signal['confidence']:.0%} | "
        f"Shares: {shares:.1f}"
    )
    
    # Braintrust: log trade decision (non-blocking, fails silently)
    bt_log_trade_open(position, sentiment or {})
    
    return {"success": True, "position": position, "size": size}

def settle_positions(portfolio: dict):
    """Check open positions for resolution and settle them."""
    if not portfolio["open_positions"]:
        return 0
    
    settled = 0
    still_open = []
    
    for pos in portfolio["open_positions"]:
        # Check if market has resolved
        resolution = check_market_resolution({"slug": pos["market_slug"]})
        
        if resolution is None:
            # Still open - check if market end time passed
            if pos.get("market_end"):
                end_dt = datetime.fromisoformat(pos["market_end"].replace("Z", "+00:00"))
                if datetime.now(timezone.utc) < end_dt:
                    still_open.append(pos)
                    continue
                else:
                    # Expired without resolution data - try harder
                    resolution = check_market_resolution({"slug": pos["market_slug"]})
                    if resolution is None:
                        still_open.append(pos)
                        continue
            else:
                still_open.append(pos)
                continue
        
        # Market resolved!
        resolved_direction = resolution["resolved"]
        did_win = (resolved_direction == pos["direction"])
        
        if did_win:
            payout = pos["shares"] * 1.0  # $1 per share if win
            pnl = payout - pos["cost_basis"]
            portfolio["balance"] += payout
            portfolio["wins"] += 1
        else:
            payout = 0.0
            pnl = -pos["cost_basis"]
            portfolio["losses"] += 1
        
        portfolio["total_pnl"] += pnl
        
        now = datetime.now(timezone.utc).isoformat()
        
        closed_pos = {
            **pos,
            "status": "closed",
            "resolved_direction": resolved_direction,
            "did_win": did_win,
            "payout": payout,
            "pnl": pnl,
            "closed_at": now,
        }
        
        portfolio["closed_positions"].append(closed_pos)
        log_trade({**closed_pos, "event": "close"})
        
        emoji = "✅" if did_win else "❌"
        log.info(
            f"{emoji} SETTLED: {pos['asset']} {pos['direction']} → {resolved_direction} | "
            f"PnL: ${pnl:+.2f} | Balance: ${portfolio['balance']:.2f}"
        )
        
        # Braintrust: log settlement with win/loss score (non-blocking, fails silently)
        bt_log_trade_settlement(closed_pos)
        
        settled += 1
        time.sleep(0.1)
    
    portfolio["open_positions"] = still_open
    
    if settled > 0:
        save_portfolio(portfolio)
        # Self-improvement: recalculate adaptive weights after settlements
        try:
            from five_min_trader_adaptive import calculate_adaptive_weights
            weights = calculate_adaptive_weights(portfolio)
            if weights.get("last_updated"):
                m_w = weights["momentum_weight"]
                g_w = weights["grok_weight"]
                logging.info(f"[ADAPTIVE] Weights updated: momentum={m_w:.2f}, grok={g_w:.2f}, agree_bonus={weights['agree_bonus']:.2f}")
        except Exception as e:
            logging.debug(f"[ADAPTIVE] Weight update skipped: {e}")
    
    return settled

# ─── Reporting ─────────────────────────────────────────────────────────────────

def get_pnl_report(portfolio: dict) -> str:
    """Generate P&L report string."""
    total = portfolio["total_trades"]
    wins = portfolio["wins"]
    losses = portfolio["losses"]
    pnl = portfolio["total_pnl"]
    balance = portfolio["balance"]
    starting = portfolio["starting_balance"]
    open_count = len(portfolio["open_positions"])
    
    win_rate = (wins / max(1, wins + losses)) * 100
    roi = ((balance - starting) / starting) * 100 if starting > 0 else 0
    
    now_et = datetime.now(timezone(timedelta(hours=-5))).strftime("%I:%M %p ET, %b %d")
    # Load adaptive weights for display
    try:
        aw = _load_adaptive_weights()
        weights_str = f"\n⚙️ Adaptive Weights: M={aw.get('momentum_weight',0.7):.0%} / G={aw.get('grok_weight',0.3):.0%} | Agree+: {aw.get('agree_bonus',0.05):.0%}"
    except Exception:
        weights_str = ""
    
    report = f"""
📊 <b>Polymarket 5-Min Paper Trader Report</b>
🕐 {now_et}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
💰 Balance: <b>${balance:.2f}</b> (started ${starting:.2f})
📈 Total P&L: <b>${pnl:+.2f}</b> ({roi:+.1f}% ROI)
🎯 Win Rate: <b>{win_rate:.0f}%</b> ({wins}W / {losses}L)
📝 Total Trades: {total} | Open: {open_count}{weights_str}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"""
    
    if portfolio["open_positions"]:
        report += "\n\n<b>Open Positions:</b>"
        for pos in portfolio["open_positions"][:5]:
            report += f"\n  • {pos['asset']} {pos['direction']} ${pos['cost_basis']:.0f} @ {pos['entry_price']:.3f}"
    
    if portfolio["closed_positions"]:
        last_5 = portfolio["closed_positions"][-5:]
        report += "\n\n<b>Recent Results:</b>"
        for pos in reversed(last_5):
            emoji = "✅" if pos.get("did_win") else "❌"
            report += f"\n  {emoji} {pos['asset']} {pos['direction']} → ${pos.get('pnl', 0):+.2f}"
    
    return report.strip()

def print_pnl_report(portfolio: dict):
    """Print clean P&L report to stdout."""
    total = portfolio["total_trades"]
    wins = portfolio["wins"]
    losses = portfolio["losses"]
    pnl = portfolio["total_pnl"]
    balance = portfolio["balance"]
    starting = portfolio["starting_balance"]
    win_rate = (wins / max(1, wins + losses)) * 100
    roi = ((balance - starting) / starting) * 100
    
    print("\n" + "="*60)
    print("📊 POLYMARKET 5-MIN PAPER TRADER | P&L REPORT")
    print("="*60)
    print(f"💰 Balance:    ${balance:.2f} (started ${starting:.2f})")
    print(f"📈 Total P&L:  ${pnl:+.2f} ({roi:+.1f}% ROI)")
    print(f"🎯 Win Rate:   {win_rate:.0f}% ({wins}W / {losses}L)")
    print(f"📝 Trades:     {total} total | {len(portfolio['open_positions'])} open")
    print("-"*60)
    
    if portfolio["open_positions"]:
        print(f"\nOPEN POSITIONS ({len(portfolio['open_positions'])}):")
        for pos in portfolio["open_positions"]:
            print(f"  [{pos['asset']}] {pos['direction']} ${pos['cost_basis']:.2f} @ {pos['entry_price']:.3f} | {pos['market_title']}")
    
    if portfolio["closed_positions"]:
        recent = portfolio["closed_positions"][-10:]
        print(f"\nLAST {len(recent)} TRADES:")
        for pos in reversed(recent):
            icon = "✅ WIN" if pos.get("did_win") else "❌ LOSS"
            print(f"  {icon} | {pos['asset']} {pos['direction']} | P&L: ${pos.get('pnl',0):+.2f}")
    
    print("="*60)

def save_pnl_summary(portfolio: dict):
    """Save PnL summary to JSON file."""
    total = portfolio["total_trades"]
    wins = portfolio["wins"]
    losses = portfolio["losses"]
    
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "balance": portfolio["balance"],
        "starting_balance": portfolio["starting_balance"],
        "total_pnl": portfolio["total_pnl"],
        "roi_pct": ((portfolio["balance"] - portfolio["starting_balance"]) / portfolio["starting_balance"]) * 100,
        "win_rate_pct": (wins / max(1, wins + losses)) * 100,
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "open_positions": len(portfolio["open_positions"]),
    }
    
    with open(PNL_FILE, "w") as f:
        json.dump(summary, f, indent=2)

# ─── Main Trading Loop ────────────────────────────────────────────────────────

def run_cycle(portfolio: dict) -> int:
    """Run one full trading cycle. Returns number of trades made."""
    log.info("─── Trading Cycle Start ───")
    
    # 1. Settle resolved positions
    settled = settle_positions(portfolio)
    if settled:
        log.info(f"Settled {settled} positions")
    
    # 2. Fetch current markets
    log.info("Fetching current 5-min markets...")
    markets = get_current_markets()
    active = [m for m in markets if not m.get("closed") and m.get("accepting_orders")]
    
    log.info(f"Found {len(active)} active markets ({len(markets)} total)")
    
    if not active:
        log.info("No active markets - waiting for next interval")
        return 0
    
    trades_made = 0
    
    for market in active:
        asset = market["asset"]
        
        # Check cooldown (don't trade same asset twice rapidly)
        last_trade_ts = portfolio.get("last_trade_by_asset", {}).get(asset, 0)
        if time.time() - last_trade_ts < TRADE_COOLDOWN_SEC:
            remaining = TRADE_COOLDOWN_SEC - (time.time() - last_trade_ts)
            log.debug(f"{asset} on cooldown ({remaining:.0f}s remaining)")
            continue
        
        # Check if we already have an open position on this specific market
        already_trading = any(
            p["market_slug"] == market["slug"]
            for p in portfolio["open_positions"]
        )
        if already_trading:
            log.debug(f"Already have position in {market['slug']}")
            continue
        
        # 3. Get combined signal (Binance momentum + Grok)
        log.info(f"Getting signals for {asset}...")
        sentiment = get_combined_sentiment(asset)
        
        # 4. Calculate signal
        signal = calculate_signal(market, sentiment)
        
        log.info(
            f"{asset}: signal={signal.get('should_trade')} "
            f"dir={signal.get('direction','?')} "
            f"conf={signal.get('confidence',0):.0%} "
            f"edge={signal.get('edge',0):+.3f}"
        )
        
        if not signal.get("should_trade"):
            log.info(f"  Skip: {signal.get('not_trading_reason', signal.get('reason', '?'))}")
            continue
        
        # 5. Open position (pass sentiment for Braintrust signal_inputs logging)
        result = open_position(portfolio, market, signal, sentiment)
        
        if result["success"]:
            trades_made += 1
            pos = result["position"]
            
            # Buffer trade for periodic summary (instead of individual alerts)
            trade_record = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "market": market['title'],
                "direction": signal['direction'],
                "entry_price": signal['entry_price'],
                "size": result['size'],
                "edge": signal['edge'],
                "confidence": signal['confidence'],
                "grok": sentiment['summary'][:100],
                "balance": portfolio['balance'],
            }
            try:
                with open(TRADE_BUFFER_FILE, "a") as bf:
                    bf.write(json.dumps(trade_record) + "\n")
            except Exception as e:
                log.warning(f"Failed to buffer trade: {e}")
        else:
            log.info(f"  Trade blocked: {result['reason']}")
        
        time.sleep(0.5)  # Rate limit between markets
    
    # Save PnL summary
    save_pnl_summary(portfolio)
    
    log.info(f"─── Cycle Complete: {trades_made} trades ───\n")
    return trades_made

# ─── Trade Summary ────────────────────────────────────────────────────────────

def post_trade_summary(portfolio: dict):
    """Read buffered trades, post a summary to Telegram, then clear the buffer."""
    if not TRADE_BUFFER_FILE.exists():
        log.info("No trade buffer file, nothing to summarize")
        return

    trades = []
    try:
        with open(TRADE_BUFFER_FILE, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    trades.append(json.loads(line))
    except Exception as e:
        log.error(f"Failed to read trade buffer: {e}")
        return

    # Clear the buffer
    try:
        TRADE_BUFFER_FILE.unlink()
    except Exception:
        pass

    # Also gather settled positions info
    open_count = len(portfolio.get("open_positions", []))
    wins = portfolio.get("wins", 0)
    losses = portfolio.get("losses", 0)
    win_rate = (wins / max(1, wins + losses)) * 100
    balance = portfolio.get("balance", 0)
    total_pnl = portfolio.get("total_pnl", 0)

    now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    now_et = datetime.now(timezone(timedelta(hours=-5))).strftime("%I:%M %p ET")
    start_time = portfolio.get("start_time", portfolio.get("created_at", "unknown"))
    runtime = ""
    try:
        if isinstance(start_time, (int, float)):
            elapsed = time.time() - start_time
            hours = int(elapsed // 3600)
            mins = int((elapsed % 3600) // 60)
            runtime = f" | Runtime: {hours}h{mins}m"
    except Exception:
        pass

    if not trades:
        # Still post a status update even with no trades
        msg = (
            f"📊 <b>15-Min Trading Summary</b> ({now_et})\n"
            f"No new trades this period.\n\n"
            f"💰 Balance: ${balance:.2f} | PnL: ${total_pnl:+.2f}{runtime}\n"
            f"📈 Win Rate: {win_rate:.0f}% ({wins}W/{losses}L) | Open: {open_count}"
        )
    else:
        # Build trade list
        trade_lines = []
        total_size = 0
        for t in trades:
            arrow = "⬆️" if t["direction"].lower() == "up" else "⬇️"
            t_time = ""
            try:
                ts = t.get("timestamp", t.get("opened_at", 0))
                if ts:
                    t_time = datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=-5))).strftime("%I:%M %p")
            except Exception:
                pass
            trade_lines.append(
                f"  {arrow} {t['market'][:45]}\n"
                f"     {t_time} | Entry: {t['entry_price']:.3f} | ${t['size']:.0f} | Conf: {t['confidence']:.0%}"
            )
            total_size += t.get("size", 0)

        trades_text = "\n".join(trade_lines)
        msg = (
            f"📊 <b>15-Min Trading Summary</b> ({now_et})\n"
            f"<b>{len(trades)} trade(s)</b> | ${total_size:.0f} deployed\n\n"
            f"{trades_text}\n\n"
            f"💰 Balance: ${balance:.2f} | PnL: ${total_pnl:+.2f}{runtime}\n"
            f"📈 Win Rate: {win_rate:.0f}% ({wins}W/{losses}L) | Open: {open_count}"
        )

    telegram_send(msg)
    log.info(f"Posted summary: {len(trades)} trades")

# ─── Entry Points ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Polymarket 5-Min Paper Trader")
    parser.add_argument("--loop", action="store_true", help="Run continuously")
    parser.add_argument("--report", action="store_true", help="Print P&L report")
    parser.add_argument("--status", action="store_true", help="Quick status")
    parser.add_argument("--settle", action="store_true", help="Settle open positions")
    parser.add_argument("--summary", action="store_true", help="Post buffered trade summary to Telegram")
    parser.add_argument("--interval", type=int, default=60, help="Loop interval seconds (default: 60)")
    args = parser.parse_args()
    
    portfolio = load_portfolio()
    
    if args.summary:
        post_trade_summary(portfolio)
        return
    
    if args.report:
        print_pnl_report(portfolio)
        return
    
    if args.status:
        open_count = len(portfolio["open_positions"])
        wins = portfolio["wins"]
        losses = portfolio["losses"]
        win_rate = (wins / max(1, wins + losses)) * 100
        print(f"Balance: ${portfolio['balance']:.2f} | "
              f"PnL: ${portfolio['total_pnl']:+.2f} | "
              f"Win Rate: {win_rate:.0f}% ({wins}W/{losses}L) | "
              f"Open: {open_count}")
        return
    
    if args.settle:
        log.info("Settling open positions...")
        settled = settle_positions(portfolio)
        log.info(f"Settled {settled} positions")
        print_pnl_report(portfolio)
        return
    
    if args.loop:
        log.info("🚀 Starting continuous 5-min paper trader...")
        log.info(f"  Balance: ${portfolio['balance']:.2f}")
        log.info(f"  Interval: {args.interval}s")
        log.info(f"  Assets: {ASSETS}")
        log.info(f"  Min confidence: {MIN_CONFIDENCE:.0%}")
        log.info(f"  Min edge: {MIN_EDGE:.3f}")
        
        # Send startup message
        telegram_send(
            f"🚀 <b>5-Min Paper Trader Started</b>\n"
            f"Balance: ${portfolio['balance']:.2f}\n"
            f"Assets: {', '.join(ASSETS)}\n"
            f"Strategy: Grok sentiment + price edge\n"
            f"Min confidence: {MIN_CONFIDENCE:.0%}"
        )
        
        cycle_count = 0
        
        def handle_stop(sig, frame):
            log.info("\n⛔ Stopping trader...")
            print_pnl_report(portfolio)
            msg = get_pnl_report(portfolio) + "\n\n⛔ <i>Trader stopped</i>"
            telegram_send(msg)
            sys.exit(0)
        
        signal.signal(signal.SIGINT, handle_stop)
        signal.signal(signal.SIGTERM, handle_stop)
        
        while True:
            try:
                cycle_count += 1
                log.info(f"\n═══ Cycle #{cycle_count} ═══")
                portfolio = load_portfolio()  # Reload in case of external changes
                run_cycle(portfolio)
                
                # Send hourly report
                if cycle_count % 60 == 0:
                    telegram_send(get_pnl_report(portfolio))
                
                time.sleep(args.interval)
                
            except KeyboardInterrupt:
                handle_stop(None, None)
            except Exception as e:
                log.error(f"Cycle error: {e}", exc_info=True)
                time.sleep(30)
    
    else:
        # Single run
        log.info("Running single trading cycle...")
        run_cycle(portfolio)
        print_pnl_report(portfolio)

if __name__ == "__main__":
    main()
