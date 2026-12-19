"""Text-to-SQL data-access layer for the staff assistant ("ask your data").

The model never sees or touches the real tables. It sees a short, curated description of
read-only VIEWS (`datasets.py`, no personal data), proposes one SELECT, and we
  1. validate it as an AST (`validator.py`: one SELECT, allowlisted views/functions only),
  2. run it on a SEPARATE read-only connection with a timeout and a row cap (`executor.py`),
  3. audit it (`service.py`: SQL text, row count, duration) and return the rows as DATA.
A query that fails validation is rejected with a reason; we never rewrite and run something else.
Off by default: AI_SQL_ENABLED=false."""
