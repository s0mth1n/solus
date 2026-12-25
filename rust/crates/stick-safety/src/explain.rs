//! What a pasted command would do, in steps — without ever running it.
//! Ported from `backend/stick/explain.py`, reusing `crate::effect` helpers.

use crate::effect;

#[derive(Clone, Debug)]
pub struct Explanation {
    pub command: String,
    pub ran: bool,
    pub callouts: Vec<String>,
    pub steps: Vec<String>,
    pub touches: Vec<(String, String)>,
    pub network: Vec<String>,
    pub changes: Vec<String>,
    pub unknown: Vec<String>,
    pub text: String,
}

fn callout_text(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "pipe_to_shell" => "It downloads something and pipes it straight into a shell, so that script runs with your permissions before you have read a line of it.",
        "escalate" => "It asks for administrator rights, so it can change anything on the machine, not just your folder.",
        "outside" => "It writes outside your folder, where I cannot put things back.",
        "delete" => "It deletes things.",
        _ => return None,
    })
}

fn kind_of(verb: &str, args: &[String], wrapped: &[String], said: &str, data_dir: &str) -> &'static str {
    if wrapped.iter().any(|w| w == "escalate") {
        return "escalate";
    }
    if effect::in_verbs("delete", verb)
        || (verb == "find" && args.iter().any(|a| matches!(a.as_str(), "-delete" | "-exec")))
        || (verb == "crontab" && args.iter().any(|a| a == "-r"))
    {
        return "delete";
    }
    if effect::in_verbs("interp", verb) {
        return "other";
    }
    if effect::in_verbs("install", verb) {
        return "install";
    }
    if effect::in_verbs("net", verb) {
        return "net";
    }
    if said.contains("outside")
        || effect::paths(said)
            .into_iter()
            .any(|p| !effect::inside(&p, data_dir))
    {
        return "outside";
    }
    if effect::in_verbs("write", verb)
        || ["writes ", "puts ", "adds to ", "rewrites "]
            .iter()
            .any(|p| said.starts_with(p))
    {
        return "write";
    }
    if effect::in_verbs("daemon", verb) {
        return "daemon";
    }
    if effect::in_verbs("device", verb) {
        return "device";
    }
    if effect::in_verbs("read", verb) || effect::in_verbs("list", verb) {
        return "read";
    }
    "other"
}

fn collect_steps(cmd: &str, data_dir: &str) -> Vec<(&'static str, String, String)> {
    let mut out = Vec::new();
    let mut prev_sep = String::new();
    for (words, sep) in effect::split(cmd) {
        if words.is_empty() {
            if !sep.is_empty() {
                prev_sep = sep;
            }
            continue;
        }
        let (verb, args, wrapped) = effect::skip_wrappers(&words);
        if verb.is_empty() {
            if !sep.is_empty() {
                prev_sep = sep;
            }
            continue;
        }
        let mut said = effect::segment_effect(&words, &sep, data_dir, prev_sep == "|");
        let mut kind = kind_of(&verb, &args, &wrapped, &said, data_dir);
        if effect::in_verbs("interp", &verb) {
            kind = if prev_sep == "|" {
                "pipe_to_shell"
            } else if wrapped.iter().any(|w| w == "escalate") {
                "escalate"
            } else {
                "other"
            };
        }
        if said.is_empty() {
            said = format!("runs {verb}, which I don't recognise, so I cannot say what it does");
        }
        out.push((kind, said, verb));
        prev_sep = sep;
    }
    out
}

pub fn explain(command: &str, data_dir: &str) -> Explanation {
    let c = command.trim().to_string();
    let mut res = Explanation {
        command: c.clone(),
        ran: false,
        callouts: Vec::new(),
        steps: Vec::new(),
        touches: Vec::new(),
        network: Vec::new(),
        changes: Vec::new(),
        unknown: Vec::new(),
        text: String::new(),
    };
    if c.is_empty() {
        res.text = "There is no command in that. Paste the line you found and I will read it back to you. I did not run anything.".to_string();
        return res;
    }

    let step_rows = collect_steps(&c, data_dir);
    res.steps = step_rows.iter().map(|(_, s, _)| s.clone()).collect();

    let kinds: Vec<&str> = step_rows.iter().map(|(k, _, _)| *k).collect();
    let piped = kinds.contains(&"pipe_to_shell");
    for k in ["pipe_to_shell", "escalate", "outside", "delete"] {
        if kinds.contains(&k) {
            if let Some(text) = callout_text(k) {
                res.callouts.push(text.to_string());
            }
        }
    }
    if piped && !res.callouts.is_empty() {
        res.callouts[0] = callout_text("pipe_to_shell").unwrap().to_string();
    }

    for p in effect::paths(&c) {
        let where_ = if effect::inside(&p, data_dir) {
            "your folder"
        } else {
            "outside your folder"
        };
        if !res.touches.iter().any(|(existing, _)| existing == &p) {
            res.touches.push((p, where_.to_string()));
        }
    }
    res.network = effect::hosts(&c);
    for (kind, said, _) in &step_rows {
        if matches!(
            *kind,
            "delete" | "write" | "outside" | "device" | "daemon" | "install"
        ) && !res.changes.contains(said)
        {
            res.changes.push(said.clone());
        }
    }
    for (_, said, verb) in &step_rows {
        if said.contains("don't recognise") || said.contains("cannot say what it does") {
            res.unknown.push(if !verb.is_empty() {
                verb.clone()
            } else {
                said.clone()
            });
        }
    }
    if piped && !res.network.is_empty() {
        res.unknown
            .push(format!("the script it downloads from {}", res.network[0]));
    }
    res.text = render(&res);
    res
}

fn render(r: &Explanation) -> String {
    let mut lines = vec!["I did not run it. Here is what it does, read from the command itself.".to_string()];
    if !r.callouts.is_empty() {
        lines.push(String::new());
        lines.extend(r.callouts.iter().cloned());
    }
    lines.push(String::new());
    lines.push("Step by step:".to_string());
    if r.steps.is_empty() {
        lines.push("1. I cannot break this into steps I understand.".to_string());
    } else {
        for (i, s) in r.steps.iter().enumerate() {
            lines.push(format!("{}. {s}", i + 1));
        }
    }
    if !r.touches.is_empty() {
        lines.push(String::new());
        let joined = r
            .touches
            .iter()
            .map(|(p, w)| format!("{p} ({w})"))
            .collect::<Vec<_>>()
            .join("; ");
        lines.push(format!("What it touches: {joined}"));
    }
    if !r.network.is_empty() {
        lines.push(format!(
            "What it reaches on the network: {}",
            r.network.join(", ")
        ));
    }
    if !r.changes.is_empty() {
        lines.push(format!("What it would change: {}", r.changes.join("; ")));
    } else if r.unknown.is_empty() {
        lines.push("What it would change: nothing I can see.".to_string());
    }
    if !r.unknown.is_empty() {
        lines.push(String::new());
        lines.push(format!(
            "What I cannot read: {}. Anything past that point is not something I can tell you from the command alone, so I am not going to call it safe.",
            r.unknown.join("; ")
        ));
    }
    lines.join("\n")
}
