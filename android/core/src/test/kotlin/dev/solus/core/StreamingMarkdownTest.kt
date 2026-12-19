package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals

class StreamingMarkdownTest {
    @Test fun aThrowingPreviewShowsTheDraftPlain() {
        // preview ran outside MarkdownModel.parse's try/catch: a slip would crash the chat mid-answer.
        val draft = "**half [link](http"
        assertEquals(draft, StreamingMarkdown.safePreview(draft) { throw IllegalStateException("scanner slip") })
        assertEquals(draft, StreamingMarkdown.safePreview(draft) { throw StackOverflowError() })
    }

    @Test fun safePreviewIsPreviewWhenNothingGoesWrong() {
        assertEquals(StreamingMarkdown.preview("a **b"), StreamingMarkdown.safePreview("a **b"))
    }

    @Test fun anUnclosedBoldIsClosedForTheDraftOnly() {
        assertEquals("a **bold**", StreamingMarkdown.preview("a **bold"))
    }

    @Test fun anUnfinishedLinkShowsItsLabelNotTheUrl() {
        assertEquals("see docs", StreamingMarkdown.preview("see [docs](https://exa"))
    }

    @Test fun textInsideAnOpenFenceIsLeftAlone() {
        val draft = "```kotlin\nval x = a **b [c](d"
        assertEquals(draft, StreamingMarkdown.preview(draft))
    }

    @Test fun everyPrefixOfARealReplyPreviewsWithoutThrowing() {
        // The draft bubble re-renders on each delta, so preview sees every cut point of a reply.
        val reply = """
            # Plan
            Here is **what I found** and a [link](https://example.com/a_b) with `code *x*`.

            | name | price |
            |------|------:|
            | tea  | 3 |

            1. first _step_
            2. ~~second~~ step \\

            ```py
            print("**not bold**")
            ```
            > quoted *end*
        """.trimIndent()
        for (i in 0..reply.length) StreamingMarkdown.preview(reply.substring(0, i))
    }
}
