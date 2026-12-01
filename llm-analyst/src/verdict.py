"""The single place that decides whether a model output means "nothing to report".

The prompts ask for the bare word NO_INSIGHT, but Qwen3-4B often reasons in prose first
and puts the verdict last ("... No actionable insight beyond the gradient. NO_INSIGHT"),
or per device ("WEATHER WS90 NO_INSIGHT"). A start-of-text match let 11 of those through
as stored facts (2026-07 → 2026-10), mailed verbatim. The token anywhere is the verdict:
when the model contradicts its own prose, the prose is the part that is wrong — and the
dates a battery insight could carry are in the mailer's table anyway.
"""

from __future__ import annotations

import re

# Word boundaries, so NO_INSIGHT. / **NO_INSIGHT** match but NO_INSIGHTS_TABLE does not.
_NO_INSIGHT = re.compile(r"(?<![A-Z0-9_])NO_INSIGHT(?![A-Z0-9_])")


def is_no_insight(text: str) -> bool:
    return not text.strip() or bool(_NO_INSIGHT.search(text.upper()))
