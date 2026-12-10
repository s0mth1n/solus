## Close-out: the ask that points back at the delivered document (2026-12-10)

The class: a message a minute after a document is delivered, which points back
at that document, must be answered from its rows and must never ask him for
something the document already holds.

Fixed at three sites, each with a pin that fails on revert:
- the front door: the flight-ask-with-no-origin guard stands down when the ask
  points back at the delivered document (14c036b)
- the delegate refusal: the delegation is still refused, and the turn is told
  to answer from the document's rows instead of asking for the city (6f681b7)
- the search refusal: same, on the search path (415fa1f)

One helper decides all three, `_ask_refers_to_delivered`, over the same word
list the rows guard uses, so there is one answer to "is this ask about the
delivered task" rather than three heuristics.

Two sites were examined and left alone, on purpose:
- the referent shrug (agent.py ~4003) fires on a WORKER's text during
  delivery. A follow-up about the delivered document can no longer reach a
  worker at all: the front door stands down, and if the model delegates anyway
  the delegate refusal sends the turn to the rows and starts no task (pinned).
  A second stand-down there would be a guard with no failing test behind it.
- the park lane (agent.py ~5889/5967/5987) asks which of several RUNNING tasks
  to park, or says nothing matches. Neither is about the delivered document,
  and "which one should I park" needs a name only he can supply, so it is a
  legitimate question under the marker criterion.

If this class is reopened, the first question is which site asked him for
something he had already given, and the second is whether that site is
reachable for this class at all.

## Close-out: refusals and reports that named the wrong condition (2026-12-10)

The class: a refusal or a tool report asserts a condition it did not test, so
the worker (or he) is sent to fix the one thing that is right.

Fixed, each with a pin that fails on revert:
- file_done reports the path in the worker's own namespace, not a bare
  filename its own tools cannot open (b362d72, REG-218)
- the emptiness refusal names what was tested - a body of claims with no
  figures, and "a table with no rows" only when the kind really was a table
  (b362d72, REG-219)
- a path-scope failure is classified as one instead of being reported through
  the numeric wrapper (b362d72)

One deliberate deviation from the register's own wording, recorded so nobody
"fixes" it back: the register asked for "a table with no rows" in the
sentence. A call with no kind, or kind='prose', has no rows for a different
reason, and printing "table with no rows" there would commit the same fault
one level down. The phrase is conditional on the kind.

The general rule this class leaves behind: a sentence about a condition must
be composed from the value that was tested, never from the argument name or
the exception type that happened to be nearby.
