"""The language model behind the assistant: which one, where it is, and how
to reach it (docs/41).

Nothing in the alarm, severity, correlation, acknowledgement or clearing
paths imports this package, and a test keeps it that way
(tests/test_llm_providers.py). A model explains and drafts; it does not
decide.
"""
