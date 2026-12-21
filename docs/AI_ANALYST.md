# AI analyst

The AI analyst sends one pair's market data to **your own** OpenAI or Anthropic (Claude) account and asks for a
short-term trade view. Valtrixo then checks the answer against the market and your risk rules, shows it, logs it,
and later scores it against what the price actually did.

It is an opinion, not an oracle. The model sees only the candles and indicator values it is sent; it has no
news, order book or on-chain data. Its "confidence" is the model's own estimate. The track record on the AI
analyst page is the only measurement that counts.

## Setup

1. On the server, set `AI_KEY_ENCRYPTION_SECRET` to 32 or more random characters (for example
   `openssl rand -base64 48`) in `services/engine/.env`, and restart the API and the worker. Without it, keys
   cannot be saved. If you change it later, saved keys can no longer be decrypted and must be entered again.
2. Open **AI analyst** in the dashboard (writes need `DASHBOARD_BASIC_AUTH` in production).
3. Paste an API key, choose a model and save. **Check key and list models** confirms the key works and fills
   the model list with what your account can use.
   - OpenAI: create a key at platform.openai.com. Any model that supports Structured Outputs works.
   - Anthropic: create a key at platform.claude.com. `claude-sonnet-5-5` is a good balance of quality and cost;
     `claude-opus-5-5` is stronger and dearer; `claude-haiku-5-5` is the cheapest.
4. Choose the default AI, the answer language (Bahasa Indonesia or English), the daily request limit and the
   answer length limit.

## What happens on "Analyse with AI"

1. **Freshness check.** The 15m, 1H, 4H and 1D candles stored by the worker must be current (at most one candle
   interval plus 3 minutes late) and long enough. If not, nothing is sent and you are told why.
2. **Context.** About 290 closed candles (96 × 15m, 72 × 1H, 60 × 4H, 60 × 1D), indicator readings per timeframe
   (EMA20/50/200, RSI, MACD histogram, ATR %, volume ratio, 20-bar high and low, last confirmed swing high and
   low), what the two rule-based strategies say on the last candle, the current price and spread, your fees,
   slippage, risk per trade and minimum R:R. Roughly 5,000–7,000 input tokens.
3. **Request.** OpenAI Responses API or Anthropic Messages API, with a JSON schema so the answer always has the
   same fields: BUY or WAIT, confidence, entry, stop, up to three take-profits with sell percentages, maximum
   holding time, summary, reasons, risks and what would prove the idea wrong.
4. **Checks.** A BUY is accepted only if the entry is within 1% above or 2% below the current price, the stop is
   below the entry and between 0.3% and 20% away, the targets are above the entry in ascending order, the sell
   percentages add up to at most 100%, the holding time is at most 168 hours, and the position sizer accepts it
   with your limits (minimum R:R to TP1 after costs, open positions, exposure, daily loss, exchange minimums).
   A BUY that fails is shown as **blocked by your rules**, with the reasons. The AI never overrides a limit.
5. **Log.** Every request is stored in `ai_predictions` with the model, the time of the newest candle sent, the
   price, the answer, the checks, token counts, latency, and a hash of the exact data sent.

Failed requests (invalid key, quota, timeout, refusal, cut-off answer) are logged too and count toward the daily
limit.

## Second opinion on live signals

Under Riset › Strategi each live strategy has a *Tanya AI* (ask the AI) switch. When it is on, every new signal for
that strategy triggers one analysis of the pair (same key, model, checks and daily limit as a manual request).
The answer is linked to the signal, shown on its card, sent to Telegram, and scored like any other prediction.
It never changes or cancels the signal: comparing the two track records is the point.

## Forward scoring

Every five minutes the worker updates open predictions from the 15m candles that closed after them:

- **Accepted BUY:** entry at the next 15m open. Outcome is *TP1 hit*, *Stopped out* (stop assumed first if one
  candle touches both) or *Time limit* (exit at the close when the holding time ends), with the result after
  fees and slippage. If the next open is already beyond the stop or TP1, the outcome is *No valid entry*.
- **WAIT:** after 24 hours, the largest rise and fall from the next open are recorded, so you can see whether
  waiting was right.

The page summarises per model: requests, BUYs passed and blocked, WAITs, how often TP1 came first, the average
result, and the average confidence of winners versus losers (a model whose confidence means anything should
score its winners higher).

## Security

- Keys are encrypted with AES-256-GCM (key derived from `AI_KEY_ENCRYPTION_SECRET` with HKDF-SHA256, bound to the
  provider name) and stored in `ai_provider_keys`. Only the last four characters are ever returned by the API.
- Keys are decrypted only inside the API process when a request is sent, and never logged. Provider error
  messages are passed on without the key.
- Saving, removing and using keys needs the `write` role; the dashboard holds that token on its server side.
- Usage is billed by the provider to your account. The daily request limit (default 30) caps it.

## Costs, roughly

One analysis is about 6,000 input and 300–1,500 output tokens (more for reasoning models). Check the current
per-token prices on the provider's pricing page; multiply by your daily limit for a worst case.

## Endpoints

See API_DOCUMENTATION.md: `GET/PUT /api/ai/settings`, `PUT/DELETE /api/ai/keys/{provider}`,
`POST /api/ai/keys/{provider}/models`, `POST /api/ai/analyze`, `GET /api/ai/predictions`,
`GET /api/ai/predictions/{id}`.
