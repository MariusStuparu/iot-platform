import os
import sys

# config.py builds a DSN from these at import time; nothing connects during a
# test run, so placeholder values are enough.
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PASSWORD", "test")

# Make `import src.<module>` work — src is the package run as `python -m src.main`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
