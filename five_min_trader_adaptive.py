"""
Adaptive Signal Weights - Self-Improvement Module
Analyzes historical trade outcomes to adjust momentum vs grok weights.
"""
import json
import os
from datetime import datetime, timedelta

WEIGHTS_FILE = "data/5min_trades/adaptive_weights.json"
DEFAULT_WEIGHTS = {
    "momentum_weight": 0.7,
    "grok_weight": 0.3,
    "momentum_discount": 0.9,
    "grok_only_discount": 0.8,
    "agree_bonus": 0.05,
    "last_updated": None,
    "history": []
}

def load_weights() -> dict:
    if os.path.exists(WEIGHTS_FILE):
        with open(WEIGHTS_FILE) as f:
            return json.load(f)
    return DEFAULT_WEIGHTS.copy()

def save_weights(weights: dict):
    os.makedirs(os.path.dirname(WEIGHTS_FILE), exist_ok=True)
    with open(WEIGHTS_FILE, "w") as f:
        json.dump(weights, f, indent=2)

def analyze_signal_accuracy(portfolio: dict, lookback: int = 100) -> dict:
    """Analyze win rate by signal source from recent closed positions."""
    closed = portfolio.get("closed_positions", [])[-lookback:]
    
    stats = {}
    for pos in closed:
        source = pos.get("signal_inputs", {}).get("signal_source", "unknown")
        if source not in stats:
            stats[source] = {"wins": 0, "losses": 0, "total": 0}
        stats[source]["total"] += 1
        if pos.get("did_win"):
            stats[source]["wins"] += 1
        else:
            stats[source]["losses"] += 1
    
    for source in stats:
        total = stats[source]["total"]
        stats[source]["win_rate"] = stats[source]["wins"] / total if total > 0 else 0.5
    
    return stats

def calculate_adaptive_weights(portfolio: dict) -> dict:
    """
    Self-improvement: adjust signal weights based on historical accuracy.
    If momentum-only trades win more, increase momentum weight.
    If grok-agree trades win more, increase grok weight.
    """
    weights = load_weights()
    stats = analyze_signal_accuracy(portfolio)
    
    # Need minimum sample size
    total_trades = sum(s["total"] for s in stats.values())
    if total_trades < 50:
        return weights
    
    # Get win rates by signal source
    agree_wr = stats.get("momentum+grok agree", {}).get("win_rate", 0.5)
    momentum_wr = stats.get("momentum only", {}).get("win_rate", 0.5)
    grok_wr = stats.get("grok only", {}).get("win_rate", 0.5)
    
    agree_n = stats.get("momentum+grok agree", {}).get("total", 0)
    momentum_n = stats.get("momentum only", {}).get("total", 0)
    grok_n = stats.get("grok only", {}).get("total", 0)
    
    # Adjust weights based on relative performance
    # If momentum-only outperforms, shift weight toward momentum
    if momentum_n >= 20 and grok_n >= 10:
        if momentum_wr > grok_wr + 0.05:
            # Momentum is significantly better
            weights["momentum_weight"] = min(0.85, weights["momentum_weight"] + 0.02)
            weights["grok_weight"] = max(0.15, weights["grok_weight"] - 0.02)
            weights["grok_only_discount"] = max(0.6, weights["grok_only_discount"] - 0.02)
        elif grok_wr > momentum_wr + 0.05:
            # Grok is significantly better
            weights["grok_weight"] = min(0.45, weights["grok_weight"] + 0.02)
            weights["momentum_weight"] = max(0.55, weights["momentum_weight"] - 0.02)
            weights["grok_only_discount"] = min(0.9, weights["grok_only_discount"] + 0.02)
    
    # If agree signals are much better, increase the agree bonus
    if agree_n >= 20:
        if agree_wr > 0.58:
            weights["agree_bonus"] = min(0.10, weights["agree_bonus"] + 0.01)
        elif agree_wr < 0.52:
            weights["agree_bonus"] = max(0.02, weights["agree_bonus"] - 0.01)
    
    # Log the adjustment
    weights["last_updated"] = datetime.utcnow().isoformat()
    weights["history"].append({
        "ts": weights["last_updated"],
        "stats": {k: {"wr": round(v["win_rate"], 3), "n": v["total"]} for k, v in stats.items()},
        "weights": {
            "m": round(weights["momentum_weight"], 3),
            "g": round(weights["grok_weight"], 3),
            "agree_bonus": round(weights["agree_bonus"], 3)
        }
    })
    
    # Keep only last 50 history entries
    weights["history"] = weights["history"][-50:]
    
    save_weights(weights)
    return weights

if __name__ == "__main__":
    # Test: load portfolio and calculate
    import sys
    sys.path.insert(0, ".")
    portfolio_file = "data/5min_trades/paper_positions.json"
    if os.path.exists(portfolio_file):
        with open(portfolio_file) as f:
            portfolio = json.load(f)
        
        stats = analyze_signal_accuracy(portfolio)
        print("=== Signal Accuracy by Source ===")
        for source, s in sorted(stats.items(), key=lambda x: x[1]["total"], reverse=True):
            print(f"  {source}: {s['win_rate']:.1%} ({s['wins']}W/{s['losses']}L, n={s['total']})")
        
        weights = calculate_adaptive_weights(portfolio)
        print(f"\n=== Adaptive Weights ===")
        print(f"  Momentum: {weights['momentum_weight']:.2f}")
        print(f"  Grok:     {weights['grok_weight']:.2f}")
        print(f"  Agree+:   {weights['agree_bonus']:.2f}")
        print(f"  Grok discount: {weights['grok_only_discount']:.2f}")
