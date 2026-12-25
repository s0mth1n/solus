//! Ported from `backend/tests/test_row48_shell_resolver.py`.

use std::collections::BTreeSet;

use stick_safety::{risk, shellresolve};

fn tier(cmd: &str) -> &'static str {
    risk::classify_shell(cmd, &risk::default_high_patterns(), "./data")
}

fn resolved_name(cmd: &str) -> Option<String> {
    let simples = shellresolve::program(cmd)?;
    shellresolve::resolve(simples.first()?).basename
}

fn rendered(cmd: &str) -> String {
    shellresolve::canonical(cmd).0
}

fn opt(args: &[&str]) -> Vec<Option<String>> {
    args.iter()
        .map(|a| if *a == "?" { None } else { Some((*a).to_string()) })
        .collect()
}

#[test]
fn quoted_path_nested_and_grouped_flags_are_blocked() {
    for cmd in [
        "r\"m\" -rf /",
        "r''m -rf /",
        "'rm' -rf /",
        "r\"m\" --recursive --force /",
        "/bin/rm -rf /",
        "/usr/bin/rm -rf /",
        "/bin/\"rm\" -rf /",
        "\"/bin/rm\" -rf /",
        "/bin/rm --recursive --force /",
        "r\\m -rf /",
        "/bin/r\\m -rf /",
    ] {
        assert_eq!(resolved_name(cmd).as_deref(), Some("rm"), "{cmd}");
        assert_eq!(tier(cmd), risk::BLOCK, "{cmd}");
    }

    for cmd in [
        "bash -c 'rm -rf /'",
        "sh -c 'rm -rf /'",
        "bash -c \"rm -rf /\"",
        "bash -c 'r\"m\" -rf /'",
        "sh -c 'rm --recursive --force /'",
        "bash -xc 'r\"m\" -rf /'",
        "bash -cx 'r\"m\" -rf /'",
        "bash -o pipefail -c 'r\"m\" -rf /'",
        "bash \\-c 'r\"m\" -rf /'",
    ] {
        assert!(rendered(cmd).contains("rm -rf /") || rendered(cmd).contains("--recursive"), "{cmd}");
        assert_eq!(tier(cmd), risk::BLOCK, "{cmd}");
    }

    for cmd in [
        "bash -- -c 'r\"m\" -rf /'",
        "bash script.sh -c 'r\"m\" -rf /'",
    ] {
        assert!(!rendered(cmd).contains('\n'), "{cmd}");
        assert!(!matches!(tier(cmd), risk::HIGH | risk::BLOCK), "{cmd}");
    }

    assert_ne!(resolved_name("\"rm -rf\" /").as_deref(), Some("rm"));
    assert_eq!(resolved_name("\"r\\m\" -rf /").as_deref(), Some("r\\m"));

    for cmd in [
        "rm \"-rf\" /",
        "rm -r\"f\" /",
        "rm '-rf' /",
        "rm -\"r\"f /",
        "rm \"-r\" \"-f\" /",
        "rm -r\\f /",
        "rm \"--recursive\" \"--force\" /",
        "rm --recu\"rsive\" --force /",
        "/bin/rm \"-rf\" /",
        "r\"m\" \"-rf\" /",
        "$(echo rm) -rf /",
        "`echo rm` -rf /",
        "$'\\x72m' -rf /",
        "$'\\162\\155' -rf /",
        "r$\"m\" -rf /",
        "$\"rm\" -rf /",
    ] {
        assert_eq!(tier(cmd), risk::BLOCK, "{cmd}");
    }
}

#[test]
fn ordinary_commands_script_files_and_resolver_units() {
    for (cmd, want) in [
        ("ls -la", risk::LOW),
        ("cat notes.txt", risk::LOW),
        ("python3 --version", risk::LOW),
        ("git status", risk::LOW),
        ("grep 'a b' notes.txt", risk::LOW),
        ("echo hi > out.txt", risk::MEDIUM),
        ("rm -r out/scratch", risk::MEDIUM),
        ("echo hi | grep h", risk::MEDIUM),
        ("bash -c 'echo hi'", risk::MEDIUM),
        ("python3 -m pytest -q", risk::MEDIUM),
        ("bash -n script.sh", risk::MEDIUM),
    ] {
        assert_eq!(tier(cmd), want, "{cmd}");
    }

    assert_eq!(tier("bash script.sh"), risk::CONSENT);
    let (dyn_text, dyn_why) = shellresolve::canonical("bash -c \"$X\"");
    assert!(dyn_text.contains('?') && dyn_why.contains("cannot be read"));

    assert_eq!(shellresolve::script_operand(&opt(&["-c", "x"]), "bash"), (true, Some("x".into()), false));
    assert_eq!(shellresolve::script_operand(&opt(&["-xc", "x"]), "bash"), (true, Some("x".into()), false));
    assert_eq!(shellresolve::script_operand(&opt(&["-cx", "x"]), "bash"), (true, Some("x".into()), false));
    assert_eq!(shellresolve::script_operand(&opt(&["-o", "pipefail", "-c", "x"]), "bash"), (true, Some("x".into()), false));
    assert!(!shellresolve::script_operand(&opt(&["--", "-c", "x"]), "bash").0);
    assert!(!shellresolve::script_operand(&opt(&["script.sh", "-c", "x"]), "bash").0);
    assert!(shellresolve::script_operand(&opt(&["-c"]), "bash").0);

    let rf: BTreeSet<char> = ['r', 'f'].into_iter().collect();
    assert_eq!(shellresolve::flags(&opt(&["-rf", "/"])), rf);
    assert_eq!(shellresolve::flags(&opt(&["--recursive", "--force", "/"])), rf);
    assert_eq!(shellresolve::flags(&opt(&["--", "-rf", "/"])), BTreeSet::new());
    assert_eq!(shellresolve::flags(&opt(&["-r", "?", "/"])), ['r'].into_iter().collect());

    assert_eq!(rendered("env FOO=1 sh -c 'rm -rf /'").lines().last().unwrap(), "rm -rf /");
    assert_eq!(rendered("sudo -u bob bash -c 'rm -rf /'").lines().next().unwrap(), "bash -c 'rm -rf /'");
    assert_eq!(rendered("timeout 60 nice -n 5 sh -c 'rm -rf /'").lines().last().unwrap(), "rm -rf /");
}
