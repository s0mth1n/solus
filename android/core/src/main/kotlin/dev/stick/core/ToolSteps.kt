package dev.stick.core

/**
 * The tools one turn used, folded from its tool_call events into steps the
 * chat shows as collapsible bubbles (milestone 5.2).
 *
 * The agent sends a started event (ok null, call_id, args) before a tool runs
 * and a completed event (ok true/false, the same call_id, result) after it
 * (docs/APP_INTERFACE.md, tool_call extras). Older servers send only the
 * completed event, with no call_id. The rules:
 *
 * - a started event opens a running step; its completed event closes that
 *   step in place, so one tool is one bubble, never two;
 * - a completed event with no call_id, or one whose start was never seen
 *   (a reconnect past it), is a step of its own, already finished;
 * - "skill_load" reads as loading that skill, by its title;
 * - turn_start begins a fresh list; a step still running at turn_end is
 *   shown as not finished, never as done.
 *
 * The header is the tool in plain words with what it worked on; the preview
 * is the first line of its result, short. Both come from the redacted
 * summaries the server already made; nothing here widens them.
 *
 * The bubble shape follows Hermes Mobile's ToolBubble (header plus preview,
 * collapsed by default; Hy4ri/hermes-mobile, Apache-2.0); the folding is ours.
 */
class ToolSteps {
    enum class State { RUNNING, OK, FAILED, UNFINISHED }

    data class Step(
        val key: String,
        val tool: String,
        val header: String,
        val preview: String,
        val state: State,
        val exitCode: Int? = null,
        val truncated: Boolean = false,
    )

    private val steps = mutableListOf<Step>()
    private var anon = 0

    val all: List<Step> get() = steps.toList()

    /** Folds one event in. Returns true when the visible steps changed. */
    fun apply(e: AgentEvent): Boolean {
        when (e.type) {
            "turn_start" -> {
                val had = steps.isNotEmpty()
                steps.clear()
                return had
            }
            "turn_end" -> {
                var changed = false
                for (i in steps.indices) {
                    if (steps[i].state == State.RUNNING) {
                        steps[i] = steps[i].copy(state = State.UNFINISHED)
                        changed = true
                    }
                }
                return changed
            }
            "tool_call" -> return fold(e)
        }
        return false
    }

    private fun fold(e: AgentEvent): Boolean {
        val tool = e.name?.takeIf { it.isNotBlank() } ?: return false
        val state = when (e.ok) {
            null -> State.RUNNING
            true -> State.OK
            false -> State.FAILED
        }
        val id = e.callId?.takeIf { it.isNotBlank() }
        val at = if (id != null) steps.indexOfFirst { it.key == id } else -1
        if (at >= 0) {
            val old = steps[at]
            steps[at] = old.copy(
                state = state,
                header = header(tool, e.args, e.title).ifBlank { old.header },
                preview = preview(e.result).ifBlank { old.preview },
                exitCode = e.exitCode ?: old.exitCode,
                truncated = e.truncated ?: old.truncated,
            )
            return true
        }
        steps += Step(
            key = id ?: "step-${++anon}",
            tool = tool,
            header = header(tool, e.args, e.title),
            preview = preview(e.result),
            state = state,
            exitCode = e.exitCode,
            truncated = e.truncated ?: false,
        )
        return true
    }

    companion object {
        const val PREVIEW_CHARS = 120
        const val WHAT_CHARS = 60

        /** "Ran shell: ls -la", "Loaded the skill: invoice", "web search: flights to Pune". */
        fun header(tool: String, args: String?, title: String?): String {
            if (tool == "skill_load") {
                val t = title?.trim().orEmpty()
                return if (t.isEmpty()) "Loaded a skill" else "Loaded the skill: $t"
            }
            val name = tool.replace('_', ' ')
            val what = args?.lineSequence()?.firstOrNull()?.trim().orEmpty()
            return if (what.isEmpty()) name else "$name: ${cut(what, WHAT_CHARS)}"
        }

        fun preview(result: String?): String =
            cut(result?.lineSequence()?.firstOrNull { it.isNotBlank() }?.trim().orEmpty(), PREVIEW_CHARS)

        private fun cut(s: String, n: Int): String =
            if (s.length <= n) s else s.take(n - 1).trimEnd() + "…"
    }
}
