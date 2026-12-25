"""Signal categories: HIGH CONVICTION, OPPORTUNITY and WATCHLIST (docs/CATEGORIES.md).

A step in the opportunity tracker's process, after its cycle. It judges what the tracker recorded by the
weekly regime tests and the Risk Engine's rules, and queues Telegram messages. It writes its own tables and
the message queue only: no signal, no PAPER trade and no record of the tracker. Off unless
``CATEGORIES_ENABLED=true``.
"""
