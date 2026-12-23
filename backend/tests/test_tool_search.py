"""Search over the tools a turn was not offered (row 61, main 12-17).

Ported from NousResearch/hermes-agent tools/tool_search_catalog.py (495 lines)
at HEAD: field weights 1/2/3, coverage tiers 0.34/0.60, the short-query rule at
three terms, IDF term weighting, the action groups, the stop list, Snowball
stemming and the 80-char listing line. Their tools/deferral.py (1,075 lines) -
the three bridge tools that replace deferrable tools in the array - is NOT
ported: the search here is additive, so a search that finds nothing changes
nothing.

Every case drives tools._tool_search, not the module under it: a search that
the tool never reaches is a search nobody has.
"""
import types

import pytest

from stick import tools, toolsearch

CTX = types.SimpleNamespace(cfg=None, is_worker=False, task_id=None, store=None)


def _search(query, **kw):
    return tools._tool_search(dict({"query": query}, **kw), CTX, None)


def test_a_natural_sentence_finds_the_tool_by_its_hint():
    """send_person's own description never says WhatsApp. The per-tool search
    hint - the peer's weight-2 field - is what carries the words a person
    actually uses."""
    said = _search("send a message to someone on whatsapp")
    assert "send_person" in said, said


def test_a_conditional_list_tool_is_in_the_catalog():
    """Mail, calendar, Drive, Sheets and Docs are schemas of their own, added
    to a turn only when the ask matches. A catalog of the front and worker
    lists alone contains no calendar tool at all, which is the tool a search is
    most likely to be asked for."""
    said = _search("what is on my calendar")
    assert "calendar_list" in said, said


def test_the_answer_names_the_group_to_switch_on():
    said = _search("make a spreadsheet")
    assert "spreadsheet" in said, said
    assert "use_toolsets" in said and "[files]" in said, said


def test_nothing_matched_says_so_and_changes_nothing():
    """The answer main asked for: not an empty list, not silence. It says
    nothing matched, how much there was to search, and that nothing changed."""
    said = _search("quantum flux capacitor")
    assert "Nothing in the tool list matches" in said, said
    assert "122 tools" in said or "tools in" in said, said
    assert "Nothing changed" in said, said


def test_a_partial_answer_is_labelled_a_closest_match():
    """A weak hit must not be presented as a hit. The peer's coverage tiers
    return the nearest entries when nothing covers the whole ask; the label is
    what stops that reading as an exact answer."""
    said = _search("turn my slides into a pdf deck with a chart on page three")
    assert "(closest matches)" in said, said
    assert "slides" in said, said


def test_a_partial_answer_names_the_words_that_matched_nothing():
    """The honest half: "deck" found slides, "pdf" and "chart" found nothing,
    and the answer says so rather than implying the whole ask was served."""
    said = _search("turn my slides into a pdf deck with a chart on page three")
    assert "Words that matched no tool:" in said, said
    assert "pdf" in said and "chart" in said, said


def test_the_search_never_answers_with_itself():
    said = _search("search for a tool")
    assert "[ungrouped] - Find a tool this build has" not in said, said


def test_an_exact_name_wins_over_everything_else():
    def group_of(name):
        for group, names in tools.TOOLSETS.items():
            if name in names:
                return group
        return ""

    catalog = toolsearch.build_catalog(
        list(tools.FRONT_TOOLS) + list(tools.WORKER_TOOLS),
        group_of=group_of, hints=tools.TOOL_SEARCH_HINTS)
    got = toolsearch.resolve(catalog, "pdf", limit=3)
    assert got["outcome"] == "found", got
    assert got["entries"][0].name == "pdf", [e.name for e in got["entries"]]


def test_a_name_word_outranks_a_description_word():
    """The peer's weights, pinned: the name is 3, the description 1, so a tool
    named for the thing beats one that merely mentions it."""
    catalog = toolsearch.build_catalog([
        {"function": {"name": "calendar_list",
                      "description": "Lists events.", "parameters": {}}},
        {"function": {"name": "note",
                      "description": "Write a calendar reminder down.",
                      "parameters": {}}},
    ])
    hits = toolsearch.rank(catalog, "calendar")
    assert hits and hits[0].entry.name == "calendar_list", \
        [(h.entry.name, h.tier, h.coverage) for h in hits]


def test_the_stemmer_is_not_imported_until_a_search_runs():
    """Measured: importing snowballstemmer costs 0.067 s on this box, and every
    turn imports the tools module. The import is inside the stemmer factory, so
    a turn that never searches never pays it."""
    import pathlib
    import subprocess
    import sys
    # THE ROOT COMES FROM THIS FILE, NOT FROM ONE MACHINE'S PATH (main 12-18):
    # a hardcoded /workspace/solus/backend passed only in the clone it was
    # written in, so the test was green for its author and red everywhere else.
    root = str(pathlib.Path(__file__).resolve().parents[1])
    code = ("import sys; sys.path.insert(0, %r);"
            "from solus import toolsearch;"
            "print('snowballstemmer' in sys.modules);"
            "toolsearch._tokenize('list the tools');"
            "print('snowballstemmer' in sys.modules)"
            % (root,))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, timeout=120).stdout.split()
    assert out == ["False", "True"], out


def test_the_front_is_actually_offered_tool_search():
    """THE OFFERING, NOT THE LIST (main 12-18). tool_search sat in FRONT_TOOLS
    and was in no group, so tool_allowed let it through only while nothing was
    enabled - and the front loop pins enabled_toolsets to front_default_toolsets
    on every turn, so the pin was always on and the tool was always out. The
    deployed box measured 34 tools with no tool_search in them while every test
    over the module was green.

    So this builds the schema the way the loop builds it - the front's default
    groups pinned, the admin gate on - and asks the two questions that matter:
    is it in the schema, and does the door agree. A test over FRONT_TOOLS alone
    is not evidence for this row."""
    from test_prompt_registry import _cfg

    class Front:
        cfg = _cfg()
        is_worker = False
        # what agent.py:27089 pins on every front turn
        enabled_toolsets = tools.front_default_toolsets()
        disabled_toolsets = None
        front_admin_gate = True
        offered = None
        toolset_ceiling = None
        read_only_task = False
        no_screen = False
        scheduled_reduced = False

    ctx = Front()
    names = [t["function"]["name"] for t in tools.filter_tools(tools.FRONT_TOOLS,
                                                              ctx)]
    assert "tool_search" in names, sorted(names)
    assert tools.tool_offered("tool_search", ctx) is True
    # and it is offered for the reason it should be: it is ungrouped and
    # always allowed, like the other switch tools, not smuggled in by a group
    assert tools._toolset_of("tool_search") is None
    assert "tool_search" in tools.UNGROUPED_OK
