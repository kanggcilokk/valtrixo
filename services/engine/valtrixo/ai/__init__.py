"""AI analyst: the user's own OpenAI or Anthropic key reviews market data and proposes a trade view.

Every answer is checked against prices, the long-only rules and the risk limits before it is shown, logged
with the data it was based on, and scored afterwards against what the market actually did.
"""
