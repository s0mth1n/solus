//! What the front model is offered. It dispatches: shell, file, document and
//! code work belong to the workers, who have those tools. Every schema here is
//! paid for on every message, on a free tier (VISION V94).

const FRONT: &[&str] = &[
    // Python's front list
    "agent_settings", "change", "commitment", "constraint", "convert", "date_math", "day_view",
    "delegate_group", "delegate_task", "device_status", "documents", "fact_history", "forget",
    "goal", "group_digest", "group_memory", "group_state", "his_things", "history_search", "list_schedules",
    "list_tasks", "manage_schedule", "maps", "mark_new_topic", "memory_age", "memory_export",
    "memory_file", "memory_pin", "memory_refresh", "memory_timeline", "memory_update", "note_task",
    "people_audit", "person", "recall", "recall_why", "recipe_list", "recipe_run", "recipe_save",
    "remember", "schedule_task", "send_person", "service_set", "set_reminder", "skills_admin",
    "speak", "stop_task", "task_status", "todo", "tool_search", "update_self", "watch", "watch_stop", "weather", "web_search",
    "work_state",
    // only here: no other route to these
    "chat_import", "group_chats", "decisions", "generate_password", "incident_ack", "list_reminders", "record_decision",
    "redirect_task", "request_secret", "resume_task", "standing_rules",
    // registered only when a home hub is configured
    "home_devices", "home_set_temperature", "home_state", "home_turn_off", "home_turn_on",
];

pub(crate) fn offered(name: &str) -> bool {
    name.starts_with("mcp__") || name.starts_with("plugin__") || FRONT.contains(&name)
}

#[cfg(test)]
mod tests {
    use super::offered;

    #[test]
    fn the_front_dispatches_and_the_workers_do_the_work() {
        for name in ["delegate_task", "remember", "web_search", "mcp__notes__add"] {
            assert!(offered(name), "{name}");
        }
        for name in ["shell", "pdf", "edit_code", "set_setting", "watch_add"] {
            assert!(!offered(name), "{name}");
        }
    }
}
