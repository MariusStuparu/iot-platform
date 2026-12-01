import os
import sys

# Make `import src.<module>` work — src is the package run as `python -m src.main`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
