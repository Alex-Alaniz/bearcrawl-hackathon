# BearCrawl - Self-Improving Prediction Market Agent

**Self Improving Agents Hack NYC - February 21, 2026**

Team: Alex Alaniz + Josh Vega

## What We Built

A self-improving AI agent that trades Polymarket 5-minute crypto markets using multi-model signal analysis. The agent tracks its own accuracy per signal source and automatically adjusts its confidence weights - learning which of its own senses to trust more.

## The Problem

Prediction markets offer binary 5-minute outcomes (BTC up or down?). Near 50/50 odds mean even a small edge compounds rapidly. But maintaining that edge requires constant adaptation as market conditions change.

## How It Works

### Multi-Model Signal Stack
- **Coinbase Price Momentum** (primary): 1-minute OHLCV candles, green/red count, price delta, volume ratio
- **Grok 3 (xAI)**: Real-time X/Twitter sentiment analysis on BTC/ETH
- **Claude**: Reasoning and strategy orchestration

### Self-Improvement Loop
1. **Trade**: Signals are weighted and combined. Agent decides Up or Down.
2. **Settle**: Polymarket resolves the market. Win or loss is recorded with full signal data.
3. **Analyze**: After each settlement batch, the agent calculates win rates per signal source (momentum-only, grok-only, both-agree).
4. **Adapt**: If momentum outperforms grok by 5%+, weight shifts toward momentum (and vice versa). Weights move 2% per adjustment to avoid overreacting.
5. **Repeat**: Next trade uses the updated weights.

### Results (Live Paper Trading)
- **350+ trades** in 24 hours
- **55% win rate** (verified against Polymarket API)
- **$500 to $1,500+** paper profit (200%+ ROI)
- Adaptive weights: currently Momentum 70% / Grok 30% (self-adjusting)

## Sponsor Integrations

### Google DeepMind - Developer Knowledge MCP
Integrated Google's Developer Knowledge API and MCP server (announced this week) for real-time documentation access during development.

### Braintrust - AI Eval & Observability
Every trade decision is logged to Braintrust as an eval:
- **Input**: Signal data (Grok sentiment, momentum score, price delta, volume ratio)
- **Output**: Direction chosen + confidence
- **Score**: Win (1.0) or Loss (0.0)
- **Project**: [bearcrawl-polymarket on Braintrust](https://www.braintrust.dev/app/Bearified)

This closes the self-improvement loop visually - you can see which signal combinations predict wins.

### ElevenLabs - Voice Trade Alerts
Agent announces trade decisions via ElevenLabs TTS with a custom "Bear Voice."

## Architecture

```
User signs up at bearcrawl.ai
        |
OpenClaw (open-source agent framework)
        |
Multi-model signal stack
  |-- Grok 3 (xAI) --> X/Twitter sentiment
  |-- Coinbase API --> price momentum  
  '-- Claude --> reasoning
        |
Adaptive Weight Engine
  Win/loss tracking --> signal weight adjustment
        |
Polymarket CLOB API (real markets, real $50-90K volume)
        |
Braintrust (eval logging, decision quality tracking)
```

## Tech Stack

- **Framework**: OpenClaw (open-source, Alex contributed PR #2016 security + #10705 skill scanner)
- **Models**: Grok 3 (xAI), Claude (Anthropic), Coinbase Exchange API
- **Eval**: Braintrust SDK (Python)
- **Markets**: Polymarket Gamma API + CLOB
- **Voice**: ElevenLabs TTS
- **Docs**: Google Developer Knowledge MCP
- **Language**: Python (trading engine), TypeScript (BearCrawl platform)
- **Platform**: bearcrawl.ai (Next.js, Supabase, Railway)

## The Story

Alex's daughter started learning to bear crawl. Babies crawl before they walk. They fall, adjust, try again. They self-improve. That's what this agent does.

Built over 102 days of continuous AI agent development. Started with a security PR to OpenClaw, evolved into an AI CTO running 24/7, and now a self-improving trading agent that adapts its own strategy based on what it learns.

## Links

- **Platform**: [bearcrawl.ai](https://bearcrawl.ai)
- **Braintrust Dashboard**: [braintrust.dev/app/Bearified](https://www.braintrust.dev/app/Bearified)
- **OpenClaw PRs**: [#2016](https://github.com/openclaw/openclaw/pull/2016), [#10705](https://github.com/openclaw/openclaw/pull/10705)
- **$BEARCO**: `FdFUGJSzJXDCZemQbkBwYs3tZEvixyEc8cZfRqJrpump` (Solana)

## License

MIT
