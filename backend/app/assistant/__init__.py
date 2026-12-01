"""The assistant: what a language model is shown about an incident, and what
it may look up (docs/41 section 5).

Everything in this package READS. It builds a summary, answers lookups, and
later runs a conversation; it has no write path to an alarm, a device or a
ticket. An action the model suggests becomes a proposal a person confirms
through the existing API (docs/41 section 6), never a call from here.
"""
