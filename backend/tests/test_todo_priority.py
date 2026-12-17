"""Todos carry a priority (COMPARISON row 121).

The row's gap column: "their tasks carry priorities, ours order by what is
due. That is a Tie on this row's subject with a smaller gap than the row used
to imply, and the priority field is the only thing left to port".

Ported from Iva agent/tools/tasks.ts: a Task carries `priority` of low, med or
high, and an add without one gets "med". Ours orders high, then med, then low,
newest first inside a band, and a trailing !high / !low / !med sets it in the
same breath as the words.
"""

from solus.store import Store


def test_high_comes_first_and_med_is_the_default(tmp_path):
    st = Store(str(tmp_path))
    st.todo_add("water the plants", priority="low")
    st.todo_add("renew the insurance", priority="high")
    st.todo_add("call the bank")
    got = [r["text"] for r in st.todo_list()]
    assert got == ["renew the insurance", "call the bank", "water the plants"], got


def test_an_unknown_priority_is_med_not_an_error(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("something", priority="urgent!!")
    assert st.todo_get(tid)["priority"] == "med"


def test_the_chat_tag_sets_it_and_leaves_the_words_alone():
    from solus.agent import Solus
    assert Solus._todo_priority("call the bank !high") == ("call the bank", "high")
    assert Solus._todo_priority("call the bank") == ("call the bank", "med")
    assert Solus._todo_priority("fix boiler !medium") == ("fix boiler", "med")
    # a bang inside the sentence is not a tag
    assert Solus._todo_priority("email him! high priority") == \
        ("email him! high priority", "med")


def test_an_existing_database_gains_the_column(tmp_path):
    """The migration is the risky half: an install that already has todos
    must gain priority without losing the rows it has."""
    import sqlite3
    d = str(tmp_path)
    c = sqlite3.connect(f"{d}/solus.db")
    c.execute("CREATE TABLE todos (id INTEGER PRIMARY KEY AUTOINCREMENT, "
              "text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, "
              "created REAL NOT NULL, done_at REAL, task_id INTEGER, "
              "project_id INTEGER)")
    c.execute("INSERT INTO todos(text, created) VALUES ('old row', 1.0)")
    c.commit()
    c.close()
    st = Store(d)
    row = st.db.execute("SELECT text, priority FROM todos").fetchone()
    assert row["text"] == "old row" and row["priority"] == "med", dict(row)
