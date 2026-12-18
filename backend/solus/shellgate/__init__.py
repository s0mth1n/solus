"""A parse-tree gate over one shell command, feeding risk.classify_shell.

The tiers in risk.py are regexes and a bounded lexer. This reads the command
with the shell's own grammar (tree-sitter-bash), resolves each simple command
through its wrappers, follows ``cd``, follows a pipeline's dataflow, and
answers with the effect: allow, ask, or refuse.

Shape ported from OpenHands' software-agent-sdk and the known-safe list from
OpenAI Codex; see docs/PROVENANCE.md and NOTICE for what came from where.

``raise_tier`` is the entry point risk.py calls: it may raise a tier, and may
lower one only for a command proved read-only.
"""

from .policy import BLIND_SPOTS, Config, classify
from .rails import ALLOW, ASK, REFUSE, Decision
from .tiers import decide, explain, raise_tier, tier_for

__all__ = [
    "ALLOW",
    "ASK",
    "REFUSE",
    "BLIND_SPOTS",
    "Config",
    "Decision",
    "classify",
    "decide",
    "explain",
    "raise_tier",
    "tier_for",
]
