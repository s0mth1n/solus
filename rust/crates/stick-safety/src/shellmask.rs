//! The shell commands hidden inside another language's code.
//! Ported from `backend/stick/shellmask.py`.

use std::sync::OnceLock;

use regex::Regex;

use crate::shellshape;
use crate::shlexutil;

fn lang_re() -> &'static [(Regex, &'static str)] {
    static V: OnceLock<Vec<(Regex, &'static str)>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            (Regex::new(r"^(?:python[0-9.]*|pypy[0-9.]*)$").unwrap(), "python"),
            (Regex::new(r"^perl[0-9.]*$").unwrap(), "perl"),
            (
                Regex::new(r"^(?:ruby|jruby|truffleruby)[0-9.]*$").unwrap(),
                "ruby",
            ),
            (Regex::new(r"^(?:node|nodejs|deno|bun)$").unwrap(), "js"),
            (Regex::new(r"^php[0-9.]*$").unwrap(), "php"),
            (
                Regex::new(r"^(?:awk|gawk|mawk|nawk)$").unwrap(),
                "awk",
            ),
        ]
    })
}

pub fn lang_of(name: &str) -> &'static str {
    for (rx, lang) in lang_re() {
        if rx.is_match(name) {
            return lang;
        }
    }
    ""
}

/// The option that hands an interpreter its program as the next word.
fn inline_flags(lang: &str) -> &'static [&'static str] {
    match lang {
        "python" => &["-c"],
        "perl" => &["-e", "-E"],
        "ruby" => &["-e"],
        "js" => &["-e", "--eval", "-p", "--print"],
        "php" => &["-r"],
        _ => &[],
    }
}

/// The program text an interpreter is given on its command line, or None.
pub fn inline_code(lang: &str, args: &[String]) -> Option<String> {
    if lang == "awk" {
        let mut i = 0usize;
        while i < args.len() {
            let a = args[i].as_str();
            if a == "--" {
                return args.get(i + 1).cloned();
            }
            if a == "-f" || a == "--file" || a.starts_with("-f") {
                return None;
            }
            if matches!(a, "-F" | "-v" | "--assign" | "--field-separator") {
                i += 2;
                continue;
            }
            if a.starts_with('-') && a.len() > 1 {
                i += 1;
                continue;
            }
            return Some(a.to_string());
        }
        return None;
    }
    let flags = inline_flags(lang);
    static PERL_RUBY_RE: OnceLock<Regex> = OnceLock::new();
    let perl_ruby_re = PERL_RUBY_RE.get_or_init(|| Regex::new(r"^-[A-Za-z]*[eE]$").unwrap());
    for (i, a) in args.iter().enumerate() {
        let a = a.as_str();
        if lang == "js" && i == 0 && a == "eval" && args.len() > 1 {
            return Some(args[1].clone());
        }
        if flags.contains(&a) {
            return args.get(i + 1).cloned();
        }
        if lang == "python" {
            if a.starts_with("-c") && a.len() > 2 {
                return Some(a[2..].to_string());
            }
            if !a.starts_with('-') || a == "-" {
                return None;
            }
        }
        if (lang == "perl" || lang == "ruby") && perl_ruby_re.is_match(a) {
            return args.get(i + 1).cloned();
        }
    }
    None
}

#[derive(Debug, Clone)]
struct StrLit {
    start: usize,
    end: usize,
    quote: char,
    text: String,
    dynamic: bool,
}

fn starts_with_chars(chars: &[char], i: usize, pat: &str) -> bool {
    let p: Vec<char> = pat.chars().collect();
    i + p.len() <= chars.len() && chars[i..i + p.len()] == p[..]
}

fn find_char(chars: &[char], from: usize, target: char) -> Option<usize> {
    (from..chars.len()).find(|&i| chars[i] == target)
}

fn python_quote_chars(lang: &str, chars: &[char], i: usize, ch: char) -> Vec<char> {
    if lang == "python" && i + 3 <= chars.len() {
        let three: String = chars[i..i + 3].iter().collect();
        if three == "'''" || three == "\"\"\"" {
            return three.chars().collect();
        }
    }
    vec![ch]
}

fn decode_string(lang: &str, quote: char, body: &str, raw: bool) -> (String, bool) {
    let mut dynamic = false;
    if quote == '\'' && lang != "python" {
        return (
            body.replace("\\'", "'").replace("\\\\", "\\"),
            false,
        );
    }
    if matches!(lang, "perl" | "php") {
        static RE: OnceLock<Regex> = OnceLock::new();
        let re = RE.get_or_init(|| Regex::new(r"[$@][A-Za-z_{]").unwrap());
        if re.is_match(body) {
            dynamic = true;
        }
    }
    if lang == "ruby" && body.contains("#{") {
        dynamic = true;
    }
    if lang == "js" && quote == '`' && body.contains("${") {
        dynamic = true;
    }
    if raw {
        return (body.to_string(), dynamic);
    }
    (shellshape::ansi_unescape(body), dynamic)
}

fn contains_quote(ch: char, quotes: &str) -> bool {
    quotes.contains(ch)
}

fn quote_like_match(lang: &str, chars: &[char], i: usize) -> Option<(usize, char, char)> {
    if !(lang == "perl" || lang == "ruby") {
        return None;
    }
    if i > 0 && (chars[i - 1].is_alphanumeric() || chars[i - 1] == '_') {
        return None;
    }
    if i + 2 >= chars.len() {
        return None;
    }
    let two: String = chars[i..i + 2].iter().collect();
    if two != "qx" && two != "%x" {
        return None;
    }
    let opener = chars[i + 2];
    if !matches!(opener, '(' | '[' | '{' | '<' | '|' | '/' | '!' | '\'') {
        return None;
    }
    let closer = match opener {
        '(' => ')',
        '[' => ']',
        '{' => '}',
        '<' => '>',
        other => other,
    };
    Some((3, opener, closer))
}

/// -> (code with every string body and comment blanked, [string literals]).
fn lex(lang: &str, code: &str) -> (Vec<char>, Vec<StrLit>) {
    let chars: Vec<char> = code.chars().collect();
    let n = chars.len();
    let mut out: Vec<char> = chars.clone();
    let mut strs: Vec<StrLit> = Vec::new();
    let quotes = match lang {
        "python" => "'\"",
        "perl" => "'\"`",
        "ruby" => "'\"`",
        "js" => "'\"`",
        "php" => "'\"`",
        "awk" => "\"",
        _ => "'\"",
    };
    let comments: &[&str] = match lang {
        "python" | "perl" | "ruby" => &["#"],
        "js" => &["//"],
        "php" => &["//", "#"],
        "awk" => &["#"],
        _ => &[],
    };
    let mut i = 0usize;
    while i < n {
        let ch = chars[i];
        if comments.iter().any(|c| starts_with_chars(&chars, i, c)) {
            if !(lang == "perl" && i > 0 && chars[i - 1] == '$') {
                let j = find_char(&chars, i, '\n').unwrap_or(n);
                for k in i..j {
                    out[k] = ' ';
                }
                i = j;
                continue;
            }
        }
        if let Some((mlen, opener, closer)) = quote_like_match(lang, &chars, i) {
            let j = find_char(&chars, i + mlen, closer);
            let Some(j) = j else {
                return (out, strs);
            };
            let body: String = chars[i + mlen..j].iter().collect();
            static DYN_RE: OnceLock<Regex> = OnceLock::new();
            let re = DYN_RE.get_or_init(|| Regex::new(r"[$@][A-Za-z_{]|#\{").unwrap());
            let dyn_ = opener != '\'' && re.is_match(&body);
            strs.push(StrLit {
                start: i,
                end: j + 1,
                quote: '`',
                text: body,
                dynamic: dyn_,
            });
            for k in i..=j {
                out[k] = ' ';
            }
            out[i] = '`';
            i = j + 1;
            continue;
        }
        if contains_quote(ch, quotes) {
            let mut prefix = String::new();
            if lang == "python" {
                let mut k = i;
                while k > 0
                    && "rRbBuUfF".contains(chars[k - 1])
                    && i - k < 2
                {
                    k -= 1;
                }
                if k == 0 || !(chars[k - 1].is_alphanumeric() || chars[k - 1] == '_') {
                    prefix = chars[k..i]
                        .iter()
                        .collect::<String>()
                        .to_lowercase();
                }
            }
            let qchars = python_quote_chars(lang, &chars, i, ch);
            let qlen = qchars.len();
            let mut j = i + qlen;
            while j < n && !(j + qlen <= n && chars[j..j + qlen] == qchars[..]) {
                if chars[j] == '\\' && !prefix.contains('r') {
                    j += 2;
                    continue;
                }
                j += 1;
            }
            if j >= n {
                return (out, strs);
            }
            let body: String = chars[i + qlen..j].iter().collect();
            let (text, mut dyn_) = decode_string(lang, ch, &body, prefix.contains('r'));
            if prefix.contains('f') && body.contains('{') {
                dyn_ = true;
            }
            strs.push(StrLit {
                start: i,
                end: j + qlen,
                quote: ch,
                text,
                dynamic: dyn_,
            });
            let end_mask = j + qlen - 1;
            for k in (i + 1)..end_mask {
                out[k] = ' ';
            }
            i = j + qlen;
            continue;
        }
        i += 1;
    }
    (out, strs)
}

fn call_re(lang: &str) -> Option<&'static Regex> {
    static PY: OnceLock<Regex> = OnceLock::new();
    static PERL: OnceLock<Regex> = OnceLock::new();
    static RUBY: OnceLock<Regex> = OnceLock::new();
    static JS: OnceLock<Regex> = OnceLock::new();
    static PHP: OnceLock<Regex> = OnceLock::new();
    static AWK: OnceLock<Regex> = OnceLock::new();
    match lang {
        "python" => Some(PY.get_or_init(|| {
            Regex::new(
                r"(?:\b(?:system|popen[0-9]?|getoutput|getstatusoutput|check_output|check_call|Popen|exec[lv]p?e?|spawn[lv]p?e?|create_subprocess_(?:shell|exec))|\bsubprocess\s*\.\s*(?:run|call)|\bpty\s*\.\s*spawn)\s*\(",
            )
            .unwrap()
        })),
        "perl" => Some(PERL.get_or_init(|| {
            Regex::new(r"\b(?:system|exec|readpipe)\b\s*\(?").unwrap()
        })),
        "ruby" => Some(RUBY.get_or_init(|| {
            Regex::new(r"(?:\b(?:system|exec|spawn)\b|\bIO\s*\.\s*popen|\bOpen3\s*\.\s*\w+)\s*\(?")
                .unwrap()
        })),
        "js" => Some(JS.get_or_init(|| {
            // Python has a negative lookbehind before the bare exec/spawn
            // alternative; Rust's regex does not, so it is filtered below.
            Regex::new(
                r"(?:\b(?:execSync|execFileSync|execFile|spawnSync)|\.\s*(?:exec|spawn)|\bDeno\s*\.\s*(?:run|Command)|\bBun\s*\.\s*spawn(?:Sync)?|(?:exec|spawn))\s*\(",
            )
            .unwrap()
        })),
        "php" => Some(PHP.get_or_init(|| {
            Regex::new(
                r"\b(?:system|exec|shell_exec|passthru|popen|proc_open|pcntl_exec)\s*\(",
            )
            .unwrap()
        })),
        "awk" => Some(AWK.get_or_init(|| Regex::new(r"\bsystem\s*\(").unwrap())),
        _ => None,
    }
}

fn span(masked: &[char], start: usize, paren: bool) -> usize {
    let mut depth: i32 = 0;
    let mut i = start;
    let n = masked.len();
    while i < n {
        let ch = masked[i];
        if matches!(ch, '(' | '[' | '{') {
            depth += 1;
        } else if matches!(ch, ')' | ']' | '}') {
            depth -= 1;
            if depth < 0 {
                return i;
            }
        } else if !paren && depth == 0 && matches!(ch, ';' | '\n') {
            return i;
        }
        i += 1;
    }
    n
}

fn keyword_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b\w+\s*=>?\s*[\w.]+").unwrap())
}

fn split_strip_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\.\s*(?:split|strip)\s*\(\s*\)").unwrap())
}

fn kw_end_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b\w+\s*=>?\s*$").unwrap())
}

fn js_kw_end_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b\w+\s*:\s*$").unwrap())
}

fn rest_has_substance_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"[\s,\[\]{}()]").unwrap())
}

fn exec_l_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^(?:.*\.)?(?:exec|spawn)l").unwrap())
}

fn from_args(
    lang: &str,
    name: &str,
    masked: &[char],
    a: usize,
    b: usize,
    strs: &[StrLit],
) -> (Option<String>, bool) {
    let inside: Vec<&StrLit> = strs
        .iter()
        .filter(|s| a <= s.start && s.start < b)
        .collect();
    let mut rest_chars: Vec<char> = masked[a.min(masked.len())..b.min(masked.len())].to_vec();
    for s in &inside {
        let rel_start = s.start.saturating_sub(a);
        let rel_end = s.end.saturating_sub(a);
        let fill = " ".repeat(s.end.saturating_sub(s.start));
        let mut replaced = String::new();
        let prefix_len = rel_start.min(rest_chars.len());
        replaced.extend(rest_chars[..prefix_len].iter());
        replaced.push_str(&fill);
        if rel_end < rest_chars.len() {
            replaced.extend(rest_chars[rel_end..].iter());
        }
        rest_chars = replaced.chars().collect();
    }
    let rest: String = rest_chars.into_iter().collect();
    let rest = keyword_re().replace_all(&rest, " ");
    let rest = split_strip_re().replace_all(&rest, " ");
    let dynamic = !rest_has_substance_re().replace_all(&rest, "").is_empty()
        || inside.iter().any(|s| s.dynamic);
    let mut positional: Vec<&StrLit> = inside
        .iter()
        .copied()
        .filter(|s| {
            let pre: String = masked[a.min(masked.len())..s.start.min(masked.len())]
                .iter()
                .collect();
            !kw_end_re().is_match(&pre)
        })
        .collect();
    if lang == "js" {
        positional = positional
            .into_iter()
            .filter(|s| {
                let pre: String = masked[a.min(masked.len())..s.start.min(masked.len())]
                    .iter()
                    .collect();
                !js_kw_end_re().is_match(&pre)
            })
            .collect();
    }
    if positional.is_empty() {
        return (None, true);
    }
    let first_listed = positional
        .iter()
        .position(|s| {
            let pre: String = masked[a.min(masked.len())..s.start.min(masked.len())]
                .iter()
                .collect();
            pre.matches('[').count() > pre.matches(']').count()
        });
    if let Some(fl_idx) = first_listed {
        let first_listed_start = positional[fl_idx].start;
        let listed: Vec<&StrLit> = positional
            .iter()
            .copied()
            .filter(|s| {
                let pre: String = masked[a.min(masked.len())..s.start.min(masked.len())]
                    .iter()
                    .collect();
                pre.matches('[').count() > pre.matches(']').count()
            })
            .collect();
        let lead: Vec<&StrLit> = positional
            .iter()
            .copied()
            .filter(|s| {
                !listed.iter().any(|l| std::ptr::eq(*l, *s))
                    && s.start < first_listed_start
            })
            .collect();
        let mut argv: Vec<String> = listed.iter().map(|s| s.text.clone()).collect();
        let base = |x: &str| x.rsplit('/').next().unwrap_or("").to_string();
        if !lead.is_empty()
            && !argv.is_empty()
            && base(&argv[0]) != base(&lead[0].text)
        {
            let mut v = vec![lead[0].text.clone()];
            v.extend(argv);
            argv = v;
        }
        return (Some(shlexutil::join(argv.iter())), dynamic);
    }
    let mut texts: Vec<String> = positional.iter().map(|s| s.text.clone()).collect();
    if exec_l_re().is_match(name) {
        if texts.len() > 1 {
            texts.remove(0);
        }
    }
    if texts.len() == 1 {
        return (Some(texts[0].clone()), dynamic);
    }
    (Some(shlexutil::join(texts.iter())), dynamic)
}

fn awk_pipe_dynamic_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r#"[^"\s|]\s*\|\s*getline|\bprint[^;\n}]*\|\s*[^"\s&|]"#).unwrap()
    })
}

fn open_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\bopen\s*\(?").unwrap())
}

fn byte_to_char(s: &str, b: usize) -> usize {
    s[..b.min(s.len())].chars().count()
}

/// -> (the shell command lines this code runs, whether any is dynamic).
pub fn shell_outs(lang: &str, code: &str) -> (Vec<String>, bool) {
    if code.is_empty() || lang.is_empty() {
        return (Vec::new(), false);
    }
    let (masked_chars, strs) = lex(lang, code);
    let masked: String = masked_chars.iter().collect();
    let mut cmds: Vec<String> = Vec::new();
    let mut dynamic = false;
    if matches!(lang, "perl" | "ruby" | "php") {
        for s in &strs {
            if s.quote == '`' {
                cmds.push(s.text.clone());
                dynamic = dynamic || s.dynamic;
            }
        }
    }
    if let Some(rx) = call_re(lang) {
        for m in rx.find_iter(&masked) {
            let whole = m.as_str();
            if lang == "js" {
                static JS_EDGE_RE: OnceLock<Regex> = OnceLock::new();
                let edge = JS_EDGE_RE.get_or_init(|| Regex::new(r"^\.?\s*(?:exec|spawn)\s*\(").unwrap());
                if edge.is_match(whole) && !code.contains("child_process") {
                    continue;
                }
            }
            if lang == "js" {
                // Only bare `exec(` / `spawn(` needs the `(?<![.\w])` lookbehind;
                // `execSync`, `execFile`, `execFileSync`, `spawnSync`, `Deno.*`,
                // and `Bun.*` are legitimately called as methods after `.`.
                let is_bare = (whole.starts_with("exec")
                    && !whole.starts_with("execSync")
                    && !whole.starts_with("execFile"))
                    || (whole.starts_with("spawn") && !whole.starts_with("spawnSync"));
                if is_bare {
                    let prev_char = masked[..m.start()].chars().last();
                    if let Some(p) = prev_char {
                        if p == '.' || p.is_alphanumeric() || p == '_' {
                            continue;
                        }
                    }
                }
            }
            let m_start = byte_to_char(&masked, m.start());
            let m_end = byte_to_char(&masked, m.end());
            let paren = m_end > 0 && masked_chars.get(m_end - 1) == Some(&'(');
            if !paren {
                let tail: String = masked_chars[m_end.min(masked_chars.len())..]
                    .iter()
                    .collect();
                let first = tail.trim_start().chars().next();
                if !matches!(first, Some('\'') | Some('"') | Some('`') | Some('$') | Some('@') | Some('[')) {
                    continue;
                }
            }
            let end = span(&masked_chars, m_end, paren);
            let arg_span: String = masked_chars[m_end.min(masked_chars.len())..end.min(masked_chars.len())]
                .iter()
                .collect();
            if arg_span.trim().is_empty() {
                continue;
            }
            let (cmd, dyn_) = from_args(lang, whole, &masked_chars, m_end, end, &strs);
            if let Some(c) = cmd {
                cmds.push(c);
            }
            dynamic = dynamic || dyn_;
        }
    }
    if lang == "awk" {
        for s in &strs {
            let after: String = masked_chars[s.end.min(masked_chars.len())..(s.end + 12).min(masked_chars.len())]
                .iter()
                .collect();
            let before_start = s.start.saturating_sub(3);
            let before: String = masked_chars[before_start.min(masked_chars.len())..s.start.min(masked_chars.len())]
                .iter()
                .collect();
            if after.trim_start().starts_with('|') || before.trim_end().ends_with('|') {
                cmds.push(s.text.clone());
                dynamic = dynamic || s.dynamic;
            }
        }
        if awk_pipe_dynamic_re().is_match(&masked) {
            dynamic = true;
        }
    }
    if matches!(lang, "perl" | "ruby") {
        for m in open_re().find_iter(&masked) {
            let m_start = byte_to_char(&masked, m.start());
            let m_end = byte_to_char(&masked, m.end());
            let _ = m_start;
            let paren = m_end > 0 && masked_chars.get(m_end - 1) == Some(&'(');
            let end = span(&masked_chars, m_end, paren);
            let args: Vec<&StrLit> = strs
                .iter()
                .filter(|s| m_end <= s.start && s.start < end)
                .collect();
            let texts: Vec<String> = args
                .iter()
                .map(|s| s.text.trim().to_string())
                .collect();
            if texts.iter().any(|t| t == "-|" || t == "|-") {
                let k = texts
                    .iter()
                    .position(|t| t == "-|" || t == "|-")
                    .unwrap_or(0);
                if k + 1 < texts.len() {
                    if texts.len() > k + 2 {
                        cmds.push(shlexutil::join(&texts[k + 1..]));
                    } else {
                        cmds.push(texts[k + 1].clone());
                    }
                }
                continue;
            }
            for (s, t) in args.iter().zip(texts.iter()) {
                if t.starts_with('|') || t.ends_with('|') {
                    cmds.push(t.trim_matches('|').trim().to_string());
                    dynamic = dynamic || s.dynamic;
                }
            }
        }
    }
    (cmds, dynamic)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn language_names() {
        assert_eq!(lang_of("python3.12"), "python");
        assert_eq!(lang_of("node"), "js");
        assert_eq!(lang_of("gawk"), "awk");
        assert_eq!(lang_of("bash"), "");
    }

    #[test]
    fn inline_operands() {
        assert_eq!(
            inline_code("python", &["-c".into(), "print(1)".into()]),
            Some("print(1)".into())
        );
        assert_eq!(
            inline_code("python", &["-cprint(1)".into()]),
            Some("print(1)".into())
        );
        assert_eq!(inline_code("awk", &["-f".into(), "x.awk".into()]), None);
        assert_eq!(
            inline_code("js", &["eval".into(), "1+1".into()]),
            Some("1+1".into())
        );
    }

    #[test]
    fn python_shell_out() {
        let (cmds, dyn_) = shell_outs("python", "import os\nos.system(\"rm -rf ~\")");
        assert_eq!(cmds, vec!["rm -rf ~".to_string()]);
        assert!(!dyn_);
        let (cmds, dyn_) = shell_outs("python", "print(\"os.system('rm -rf ~')\")");
        assert!(cmds.is_empty());
        assert!(!dyn_);
        let (cmds, dyn_) = shell_outs("python", "os.system(cmd)");
        assert!(cmds.is_empty());
        assert!(dyn_);
    }

    #[test]
    fn perl_and_awk_pipes() {
        let (cmds, _) = shell_outs("perl", "open(F, \"rm -rf ~ |\");");
        assert_eq!(cmds, vec!["rm -rf ~".to_string()]);
        let (cmds, _) = shell_outs("awk", "BEGIN { system(\"rm -rf ~\") }");
        assert_eq!(cmds, vec!["rm -rf ~".to_string()]);
    }
}
