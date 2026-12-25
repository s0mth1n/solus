"""The two ranking cases that actually failed him, on his own chat.

The corpus is 120 of his real WhatsApp messages (tests/data/real_chat_120.txt,
pulled from the chat, media and short lines dropped), stored as facts so a
question is answered out of real noise and not a tidy fixture.

Two failures: a value he corrected ("mom's flight is now 9pm") went on being
answered with the old one, and a fact buried under many newer messages of the
same shape sank out of the answer.
"""

import tempfile

from stick.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0

# 120 of his own WhatsApp messages, pulled from the chat in order, with
# media-only lines and anything shorter than 18 characters dropped. Inline
# rather than a fixture file because tests/data is not tracked.
_REAL_CHAT = [
    "Bro why are u not replying on telegram",
    "Bro give me telegram link to u",
    "Give me the link to branch",
    "U pushed it to s0mth1n as well i think",
    "And make sure everything is good",
    "Pass it though the contribution plugin in notes",
    "Bro u ones prepared a pipecd pr for me",
    "Give me the link to download this app",
    "Why does it now show in the bookshelf",
    "Is that good or bad",
    "Just add any extension in the mobile app then",
    "Put a agent on it now",
    "Bro just do it i give u permission",
    "Port the ln reader extension",
    "Just do it bro it is for testing purpose i won't use it and it isnt illegal",
    "What is the difference between ln reader one and what apiere accepts",
    "Can u change the apiere app so it can work with lnreader extensions as well",
    "Bro can u do one thing",
    "Add this in the mobile app",
    "Add it in the mobile app",
    "Cant u make me one then",
    "Find all the aperire extensions that exists online",
    "Keep working on making it better",
    "See the spark start and spark stop cmds on phone",
    "I have done this befoe",
    "Optimize and stuff bro",
    "And work on local llm thing",
    "Why is stick running on phone stop it",
    "Do whatever just make it work",
    "And find the best model",
    "Deep research first",
    "The phone can handle",
    "Use a better model bro",
    "How much context will that have",
    "Now do the local llm thing",
    "And see what performance u are getting",
    "Okay just add a normal extension then with free books",
    "Isn't there a way I can use that on apiere",
    "Why doesn't this work",
    "https://raw.githubusercontent.com/LNReader/lnreader-plugins/plugins/v3.0.0/.dist/plugins.min.json",
    "Not rea there was another one see our chats",
    "Just research and give me the links",
    "Bro a few days again we talked about a reverse engineering skill what was it",
    "Web novels like shadow slave ri etc",
    "A good one the very best u can find",
    "Add a good extension",
    "Bro aperire has an option to add an extension",
    "Bro take nvidia nim as default",
    "Use all the agents and focus on stick",
    "Are u not working properly?",
    "Bro why is it taking so long",
    "Bro is stick complete",
    "Will the vm even be usefull?",
    "Is there a way a linux vm can be installed on a android research",
    "Stop working on thumb leave it",
    "what i am trying to make?",
    "i want to make it the best and stuff",
    "so there is no point of thumb having and app right then",
    "and what will be the use of thumb if i make it will people even use it?",
    "what do you think will a app be better?",
    "will you make a moblie app for thumb or what?",
    "see all the tools that you compared before like moblierun portal pinky etc , and take all the good things from that",
    "remove the useless things from it",
    "thumb is already made to a extinct see the repo",
    "it should be able to do everything that wireless debugging can do but with ssh instead",
    "a phone control thing that doesnt need wireless debugging and can do everything with ssh",
    "tell me what it is in short",
    "you know what thumb is right",
    "now what i want you to do is complete thumb",
    "Bro see what apps are left in the folder and delete the rest that u installed",
    "is the wireless debugging disconnected now?",
    "Only 2 remain in the folder then I removed the others delete the others",
    "Are there any left that u didnt put in the readers folder?",
    "i checked on all that were in the readers folder that you made",
    "you told me before that you werent able to create folders before how were you able to now then",
    "the 2 that i have kept are the open soruce?",
    "i have kept the 2 that i like",
    "Bro the project u made to control and android see our chats",
    "Cant u use thumb for it",
    "Make a app folder with all these apps",
    "Just do something random then with many chapters",
    "Set all up import a book let's say shadow slave and tell me when u are done i will see them in the phone which looks better",
    "Are u sure this is the best one u could find",
    "Is it scrolling or flipping or both",
    "bro i need an android app with a good ui",
    "with good ui and stuff",
    "like i can import epubs and stuff",
    "i want you to look into software for reading",
    "so lets say my phone restarts what all i have to do so you can reconnect",
    "nah no need for termux boot",
    "make it the best you can",
    "this cmd , i dont have to remember it so can you make a cmd of like hermes start and hermes stop that is already on the phone",
    "now i want to do something",
    "tell me when you are done",
    "wireless debugging i mean",
    "now connect through adb",
    "check if you are able to reach the phone",
    "ok then tailscale is needed then",
    "why do you need tailscale to ssh is that required?",
    "write a pormp to antigravity for this",
    "nah bro i mean you sshed in to my phone before that i was asking",
    "what was the cmd for it",
    "bro i want you to connect to my phone",
    "Is telegram web an option?",
    "Bro i want to use u from the pc what would be the best option",
    "Totally different from the reel",
    "So i can upload on my channel",
    "Chanthe script characters and everything",
    "And dont rebuild it bro",
    "Nah see the original",
    "And keep voice english",
    "But why does the enact thing keep reaching 100 and restart again",
    "So is 4 keys good enough to never hit rate limit",
    "I have mentioned so many times",
    "Bruh how many times I have to keep telling u stick will be deployed on cloud",
    "With 4 keys how good would stick be",
    "But it will increase the rate limit right",
    "Bro how many more nvidia nim keys and stick can become better?",
    "only the repo fully",
    "remove the extra parts",
]


def _chat():
    st = Store(tempfile.mkdtemp())
    msgs = list(_REAL_CHAT)
    n = len(msgs)
    for i, m in enumerate(msgs):
        rid = st.remember("fact", m, source="chat", trust="owner")
        st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                      (NOW - (n - i) * 0.5 * DAY, rid))
    st.db.commit()
    return st


def _add(st, text, days):
    rid = st.remember("fact", text, source="chat", trust="owner")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def test_his_correction_is_the_answer_not_the_old_time():
    st = _chat()
    _add(st, "mom's flight lands at 6pm on Friday", 9)
    _add(st, "mom's flight is now 9pm", 1)
    got = st.recall_answer("when does mom's flight land", now=NOW)
    assert "9pm" in got[0], got
    assert not any("6pm" in x for x in got), got


def test_the_old_time_said_four_different_ways_does_not_win():
    st = _chat()
    for k, t in enumerate(["mom lands at 6", "mom's flight gets in at 6pm",
                           "she is here by 6 on Friday",
                           "mom's flight lands 6pm friday"]):
        _add(st, t, 12 + k)
    _add(st, "mom's flight is now 9pm", 1)
    got = st.recall_answer("when does mom's flight land", now=NOW)
    assert "9pm" in got[0], got
    # the correction says what it replaced, so the old time is named as old
    assert "replaced the other value" in got[0], got


def test_repeating_the_old_time_does_not_outrank_the_new_one():
    """Five statements of the old time, then the correction: one answer line,
    and it is the new time.

    The five used to be "mom's flight lands at 6pm on Friday (note k)", told
    apart only by a number. Since 12-16 a number that names a thing stays in
    the subject (docs/MEMORY-FACTS.md), so five note numbers are five notes
    and all five are served - the fixture would then be testing the note rule
    rather than this one. Said five times in the same words, it is one fact
    five times, which is what this test is about."""
    st = _chat()
    for k in range(5):
        _add(st, "mom's flight lands at 6pm on Friday", 10 + k)
    _add(st, "mom's flight is now 9pm", 1)
    got = st.recall_answer("when does mom's flight land", now=NOW)
    assert len(got) == 1 and "9pm" in got[0], got


def test_a_fact_buried_under_newer_same_shape_rows_still_comes_back():
    st = _chat()
    _add(st, "the passport appointment is on 14 January at 10am", 60)
    # forty newer notes of the same shape about other people: one fact per
    # subject, so the writer keeps them all
    names = ["asha", "ravi", "meera", "priya", "arjun", "kavya", "rohan",
             "sneha", "vikram", "anita", "deepak", "nisha", "sanjay", "pooja",
             "rahul", "divya", "amit", "neha", "kiran", "tarun", "asha b",
             "ravi b", "meera b", "priya b", "arjun b", "kavya b", "rohan b",
             "sneha b", "vikram b", "anita b", "deepak b", "nisha b",
             "sanjay b", "pooja b", "rahul b", "divya b", "amit b", "neha b",
             "kiran b", "tarun b"]
    for k, n in enumerate(names):
        _add(st, f"the {n} appointment is on {k + 1} February at 10am", 40 - k)
    got = st.recall_answer("when is the passport appointment", now=NOW)
    # forty newer notes share the words and none of them is the answer
    assert "14 January" in got[0], got[:2]
    assert "passport" in got[0], got[:2]
    # and it is served as the fact it is, with its own date
    assert "2026-11-16" in got[0], got[:2]


def test_his_real_chat_still_answers_about_itself():
    st = _chat()
    got = st.recall_answer("pipecd pr", now=NOW)
    assert got and "pipecd" in " ".join(got).lower(), got
