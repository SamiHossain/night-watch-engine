# Night Watch Engine

Real-time fraud rule engine for RUET CSE Fest 2K27, AI Hackathon (Byte City).
Fraud rules arrive as **spoken English** and change mid-night; money decisions stay **deterministic**.

## Design: the LLM translates, the code decides

```mermaid
flowchart LR
  G[Grader] -->|POST /decide| V[Validate]
  V --> O[Per-night ordering and idempotency]
  O --> P[Pipeline: frozen, funds, rules, capacity, freeze]
  R[Spoken rules] --> L[LLM translator] --> C[Schema check and cache] --> P
  P --> S[(In-memory ledger and history)]
```

- **No LLM in the money path.** Rules are translated once, validated and cached by text.
- **No double spend.** One worker per night applies events one at a time in `seq` order.
- **Messy delivery.** Duplicates replay the first answer; gaps are given up after `gap_timeout_ms`.
- **Hedged LLM calls.** If the first provider is slow or fails, a second is asked.

## Layout

| File | Role |
|---|---|
| `app/main.py` | HTTP endpoints |
| `app/validation.py` | Request schema and error codes |
| `app/engine.py` | Ordering, ledger, decision pipeline |
| `app/features.py` | Every fact and feature in the keyword table |
| `app/rules.py` | Rule evaluation |
| `app/compiler.py`, `app/prompt.py` | English to JSON rules |

## Run

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...   # and/or GROQ_API_KEY
uvicorn app.main:app --port 8000
python tests/replay.py http://127.0.0.1:8000
python -m pytest -q          # offline, needs pytest
```

State is in memory, so run exactly **one instance with one worker**.

## Known assumption

When several rules match, the strictest decision wins (DECLINE > HOLD > APPROVE)
and the rules with that decision supply the reason codes.

## AI tools used

Claude (design and code generation). Rule translation at runtime: Gemini and/or Groq.
