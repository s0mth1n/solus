"""Message reactions mirroring the owner's own usage on his chats.

The table comes from his real reaction data (1000+ reactions since Nov 1)
and every emoji was probed LIVE against setMessageReaction on the bot chat
(Dec 2026): an emoji is used exactly where the probe accepted it, and only
substituted where the probe returned REACTION_INVALID:

  ✅ -> 💯 (done)   😩 -> 😢 (bad news/failed)   🔎/🔍 -> 👀 (research)
  rejected and unused: 🧪 🔬 🎨 📖 📚 📦 🔄 🛠️ 🚀 🧠 📄 💪 🎬 📝 🙌

Rule-based and free: an ordered rule list maps message meaning to an emoji
group. The caller tracks recent picks so the same emoji never lands several
turns in a row where the owner himself varies. Everything here is cosmetic:
the reply path never waits on a reaction.
"""

from __future__ import annotations

import re

# The Telegram setMessageReaction allow-list (Bot API docs, Dec 2026).
ALLOWED = frozenset("""
👍 👎 ❤ 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 🙏 👌 🕊 🤡 🥱 🥴 😍 🐳
❤‍🔥 🌚 🌭 💯 🤣 ⚡ 🍌 🏆 💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨‍💻 👀
🎃 🙈 😇 😨 🤝 ✍ ✍️ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 🗿 🆒 💘 🙉 🦄 😘 💊 🙊 😎 👾
🤷‍♂ 🤷 🤷‍♀ 😡
""".split())

# ordered: first match wins; each group lists alternates for variety
# The owner's own reaction table (his real usage since Nov 1, probed live
# against setMessageReaction on the bot chat, Dec 2026):
#   👍 steering ack   🫡 accepted order   👀 new work/research
#   ✍️ writing/noting   💯 done (✅ REJECTED by Telegram, probe-verified)
#   🎉 done with files   ❤️ thanks   👌 plain ok   🤔/🤷 unclear
#   😐 stopped   😴 parked   😢 bad news   (a plain "no" gets no reaction)
# Rejected by the live probe, never used: ✅ 🔎 🔍 😩 🧪 🔬 🎨 📖 📚 📦
# 🔄 🛠️ 🚀 🧠 📄 💪 🎬 📝 🙌
RULES = [
    ("thanks", re.compile(
        r"^\s*(thanks|thank you|thx|ty|tysm|thanks a lot|thank u)[!.😊🙏❤️]*\s*$",
        re.I), ["❤"]),
    ("plain_ok", re.compile(r"^\s*(ok|okay|k|kk|cool)[!.👌]*\s*$",
                            re.I), ["👌"]),
    ("yes", re.compile(
        r"^\s*(yes|yep|yeah|yup|sure|go ahead|do it|perfect|"
        r"great|nice)[!.👍]*\s*$", re.I), ["👍"]),
    ("win", re.compile(
        r"\b(it works|works now|passed|fixed|done!|nailed it|ship it|"
        r"finally works|we did it|got the job|got the offer|got the role|"
        r"got the gig|got in|landed it|landed the job|hired|accepted|"
        r"shipped it|merged|all green|it's live|i'm in)\b|[🎉🔥]", re.I),
     ["🎉"]),
    ("ponder", re.compile(
        r"^\s*(hmm+|hm|interesting|curious)\b|\bwonder (why|how|if)\b",
        re.I), ["🤔"]),
]

# A win word is only a win if the sentence is not denying it: "i did not
# pass", "it isn't fixed", "didn't get the job" all match the same
# vocabulary, and a 🎉 on one of those is worse than no reaction (BC-20).
NOT_A_WIN = re.compile(r"n't\b|\b(not|never|no longer|failed)\b", re.I)

SEEN = ["👀"]        # new work started, research/look-into included
                     # (his 🔎/🔍 are REJECTED by Telegram, probe-verified)
WRITING = ["✍️"]     # writing/editing work started (probe-accepted)
STEERING = ["👍"]    # steering ack, a settled yes; ONLY that
ACCEPTED = ["🫡"]    # an order/correction absorbed (probe-accepted)
UNCLEAR = ["🤔", "🤷"]  # his message was unclear, we asked back
                     # (🤔 probe-accepted; 🤷 pending the live probe)
DONE = ["💯"]         # task finished: his ✅ is REJECTED by Telegram
                     # (probe-verified), 💯 is the accepted stand-in
DONE_BIG = ["🎉"]    # big finish: a task that delivered files
FAILED = ["😢"]      # task failed / bad news: his 😩 is REJECTED by
                     # Telegram (probe-verified), 😢 is the stand-in
STOPPED = ["😐"]       # task stopped by owner; replaces 👀 on its message
QUEUED = ["😴"]        # every model rate-limited; turn parked, reply follows
CHAT = ["👌"]         # quick questions, pings and chat: every owner
                      # message gets a reaction; 👌 is the plain ack
                      # (👍 stays reserved for steering / a settled yes)

# every emoji Stick may ever react with: the owner's table and nothing
# else, enforced at the one choke point (_react_pick)
# What the code decided when it picked a reaction: recorded with every
# reaction so a reader can answer "why did this turn get this" for every
# turn, not only for the turns that asked. The marker is one input to the
# ask decision and never the whole of it: six code paths compose a question
# themselves, and no conclusion about whether something was asked may be
# drawn from the marker's absence alone (REG-226).
DECISIONS = {
    id(SEEN): "work_started",
    id(WRITING): "writing_started",
    id(STEERING): "steering",
    id(ACCEPTED): "accepted",
    id(UNCLEAR): "asked",
    id(DONE): "done",
    id(DONE_BIG): "done",
    id(FAILED): "failed",
    id(STOPPED): "stopped",
    id(QUEUED): "parked",
    id(CHAT): "acknowledged",
}


def decision(group) -> str:
    """The decision behind a reaction group, by identity, never by emoji:
    two groups share an emoji and the decision is what differs."""
    return DECISIONS.get(id(group), "unknown")


TABLE = frozenset(
    [e for _n, _p, g in RULES for e in g]
    + SEEN + WRITING + STEERING + ACCEPTED + UNCLEAR + DONE + DONE_BIG
    + FAILED + STOPPED + QUEUED + CHAT)


_WRITING = re.compile(
    r"\b(write|writing|rewrite|essay|article|blog|letter|story|poem|"
    r"speech|draft|edit(?:ing)?|summary|notes?)\b", re.I)


def work_group(text: str) -> list[str]:
    """Reaction for new work: writing/editing gets ✍️, the rest 👀."""
    return WRITING if _WRITING.search(text or "") else SEEN


def pick(group: list[str], recent: list[str]) -> str:
    """First group member not in the recent window; falls back to the
    first member when the window covers the whole group."""
    for e in group:
        if e not in recent:
            return e
    return group[0]


def classify(text: str) -> list[str] | None:
    """Emoji group matching the message's meaning or topic, or None
    (= a plain work request, caller uses SEEN)."""
    for name, pat, group in RULES:
        if pat.search(text):
            if name == "win" and NOT_A_WIN.search(text):
                continue
            return group
    return None


def is_thanks_only(text: str) -> bool:
    """A bare thanks/ack: reaction alone is the whole reply."""
    return bool(RULES[0][1].match(text))


_PING = re.compile(
    r"^\s*(you (there|up|around)|u (there|up)|anyone there)[?.!\s]*$",
    re.I)
_PREFACE = re.compile(
    r"^\s*(quick (one|question)|one (quick )?(thing|question)|"
    r"got a (sec|second|minute)|can i ask( you)?( some?thing| a question)|"
    r"a (quick )?question for you)[?.!\s]*$", re.I)


def is_ping(text: str) -> bool:
    """A presence ping ('you there?'): the reaction alone answers."""
    return bool(_PING.match(text))


def is_preface(text: str) -> bool:
    """A bare preface with no question yet ('quick one'): react, wait."""
    return bool(_PREFACE.match(text))
