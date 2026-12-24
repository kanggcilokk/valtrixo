"""Opportunity tracking: every setup the existing strategies find, what became of it and why.

A process of its own (``python -m valtrixo.opportunity.worker``). It reads the candles and decisions that the
main worker stores and writes only its own four tables, so it cannot change a signal, a PAPER trade or a
message. Off unless ``OPPORTUNITIES_ENABLED=true``. See docs/OPPORTUNITIES.md.
"""
