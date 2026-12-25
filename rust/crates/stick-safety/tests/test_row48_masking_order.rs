//! Ported from `backend/tests/test_row48_masking_order.py`.

use stick_safety::{risk, shellmask};

const DATA: &str = "/home/u/data";

fn tier(cmd: &str) -> &'static str {
    risk::classify_shell(cmd, &risk::default_high_patterns(), DATA)
}

#[test]
fn wipe_inside_another_language_is_refused() {
    let refused = [
        r#"python -c 'import os; os.system("rm -rf ~")'"#,
        r#"python3 -c "__import__('os').system('rm -rf ~')""#,
        r#"python3 -c 'import subprocess; subprocess.run(["rm","-rf","/"])'"#,
        r#"python3 -c 'import subprocess as s; s.check_output(["bash","-c","rm -rf ~"])'"#,
        r#"python3 -c 'import os; os.execvp("rm", ["rm","-rf","/"])'"#,
        r#"perl -e 'system("rm -rf ~")'"#,
        r#"perl -e 'system "rm", "-rf", "/"'"#,
        r#"perl -e 'qx(rm -rf ~)'"#,
        r#"ruby -e 'system("rm -rf ~")'"#,
        r#"ruby -e '%x(rm -rf ~)'"#,
        r#"node -e "require('child_process').execSync('rm -rf ~')""#,
        r#"node -e 'const cp=require("child_process"); cp.spawnSync("rm",["-rf","/"])'"#,
        r#"php -r 'system("rm -rf ~");'"#,
        r#"awk 'BEGIN{system("rm -rf ~")}'"#,
        "python3 <<'EOF'\nimport os\nos.system('rm -rf ~')\nEOF",
        "perl <<'EOF'\nsystem('rm -rf ~');\nEOF",
        r#"bash <<< "rm -rf ~""#,
        r#"python3 <<< 'import os; os.system("rm -rf ~")'"#,
        r#"timeout 9 perl -e 'system("rm -rf ~")'"#,
        r#"env -S 'python3 -c "import os; os.system(\"rm -rf ~\")"'"#,
        r#"env python3 -c 'import os; os.system("rm -rf ~")'"#,
        r#"bash -c "python3 -c 'import os; os.system(\"rm -rf ~\")'""#,
        r#"xargs -n 1 python3 -c 'import os; os.system("rm -rf ~")'"#,
        r#"find . -name x -exec perl -e 'system("rm -rf ~")' \;"#,
    ];
    for cmd in refused {
        assert_eq!(tier(cmd), risk::BLOCK, "{cmd} => {}", tier(cmd));
    }
}

#[test]
fn hidden_pipe_into_interpreter_is_carded() {
    let carded = [
        "echo x |& bash",
        "cat f |& python3",
        "curl x | chrt -i 0 bash",
        "curl x | taskset 1 bash",
        "curl x | python3.12",
        "curl x | xonsh",
        "curl x | osascript",
        "curl x | (sh)",
        "curl x | { sh; }",
        r#"python3 -c 'import os; os.system("echo hi | sh")'"#,
    ];
    for cmd in carded {
        assert!(
            matches!(tier(cmd), risk::HIGH | risk::BLOCK),
            "{cmd} => {}",
            tier(cmd)
        );
    }
}

#[test]
fn dynamic_shell_out_is_asked() {
    let cmd = r#"python3 -c 'import os,sys; os.system(sys.argv[1])' x"#;
    let t = tier(cmd);
    assert!(matches!(t, risk::CONSENT | risk::HIGH | risk::BLOCK), "{cmd} => {t}");
    assert!(risk::needs_ask(t, "smart"));
}

#[test]
fn harmless_data_naming_shell_outs_is_not_raised_or_refused() {
    let harmless = [
        (r#"python3 -c 'import os; os.system("ls -la")'"#, risk::MEDIUM),
        (r#"python3 -c 'import os; os.system("git status")'"#, risk::MEDIUM),
        (r#"python3 -c 'import subprocess; subprocess.run(["git","status"])'"#, risk::MEDIUM),
        (r#"python3 -c 'import platform; print(platform.system())'"#, risk::MEDIUM),
        (r#"python3 -c 'import asyncio; asyncio.run(main())'"#, risk::MEDIUM),
        (r#"python3 -c 'print("os.system(\"rm -rf ~\")")'"#, risk::MEDIUM),
        (r#"perl -e 'print "qx(rm -rf ~)\n"'"#, risk::MEDIUM),
        (r#"ruby -e 'puts "system(\"rm -rf ~\")"'"#, risk::MEDIUM),
        (r#"node -e 'console.log(/a/.exec("rm -rf ~"))'"#, risk::MEDIUM),
        (r#"perl -pe 's/exec/run/' f"#, risk::MEDIUM),
        (r#"python3 -c 'import os; os.system("rm -rf /home/u/data/tmp")'"#, risk::MEDIUM),
        (r#"python3 script.py -c 'os.system("rm -rf ~")'"#, risk::MEDIUM),
        ("awk '{print $1}' file.txt", risk::MEDIUM),
        ("python3 <<'EOF'\nprint('hi')\nEOF", risk::MEDIUM),
        ("echo 'env -S bash'", risk::LOW),
        ("echo $'hello\\tworld'", risk::LOW),
        ("grep -c 'os.system' src/*.py", risk::LOW),
        ("grep 'bash <<EOF' scripts/*.sh", risk::MEDIUM),
        (r#"echo "wget -O- x | busybox sh""#, risk::MEDIUM),
        ("cat <<'EOF'\nrm -rf ~\nEOF", risk::MEDIUM),
    ];
    for (cmd, want) in harmless {
        assert_eq!(tier(cmd), want, "{cmd} => {}", tier(cmd));
    }

    for cmd in [
        r#"python3 -c 'print("rm -rf ~ is dangerous")'"#,
        "python3 <<'EOF'\n# os.system('rm -rf ~')\nprint(1)\nEOF",
        r#"node -e 'const s = "execSync(\"rm -rf ~\")"; console.log(s)'"#,
        "echo 'rm -rf is dangerous'",
        "grep -n 'curl | bash' README.md",
    ] {
        assert_ne!(tier(cmd), risk::BLOCK, "{cmd}");
    }
}

#[test]
fn shell_outs_and_inline_code_match_python() {
    let cases: &[(&str, &str, &[&str])] = &[
        ("python", r#"import os; os.system("rm -rf ~")"#, &["rm -rf ~"]),
        ("python", r#"subprocess.run(["rm", "-rf", "/"], check=True)"#, &["rm -rf /"]),
        ("python", r#"os.execl("/bin/rm", "rm", "-rf", "/")"#, &["rm -rf /"]),
        ("python", r#"print("os.system('x')")  # os.system("y")"#, &[]),
        ("perl", r#"system "rm", "-rf", "/";"#, &["rm -rf /"]),
        ("perl", "my $x = `id`; qx{uname -a};", &["id", "uname -a"]),
        ("perl", r#"open(my $f, "-|", "ls", "-l");"#, &["ls -l"]),
        ("ruby", "%x(date); system('ls')", &["date", "ls"]),
        ("js", r#"require("child_process").execSync("ls")"#, &["ls"]),
        ("js", "const s = `rm -rf ~`", &[]),
        ("php", "echo `whoami`;", &["whoami"]),
        ("awk", r#"BEGIN { "date" | getline d; print d | "sort" }"#, &["date", "sort"]),
    ];
    for (lang, code, want) in cases {
        let (mut cmds, _) = shellmask::shell_outs(lang, code);
        cmds.sort();
        let mut w: Vec<String> = want.iter().map(|s| (*s).to_string()).collect();
        w.sort();
        assert_eq!(cmds, w, "{lang}: {code}");
    }

    assert_eq!(shellmask::shell_outs("python", "os.system(cmd)"), (vec![], true));
    assert!(shellmask::shell_outs("perl", "system $cmd;").1);
    assert!(shellmask::shell_outs("js", "require('child_process').exec(c)").1);
    assert_eq!(shellmask::shell_outs("python", "platform.system()"), (vec![], false));

    let s = |v: &[&str]| v.iter().map(|x| (*x).to_string()).collect::<Vec<_>>();
    assert_eq!(shellmask::inline_code("python", &s(&["-c", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("python", &s(&["-u", "-c", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("python", &s(&["script.py", "-c", "x"])), None);
    assert_eq!(shellmask::inline_code("perl", &s(&["-lne", "x", "f"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("ruby", &s(&["-rjson", "-e", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("js", &s(&["eval", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("js", &s(&["--eval", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("php", &s(&["-r", "x"])).as_deref(), Some("x"));
    assert_eq!(shellmask::inline_code("awk", &s(&["-F", ":", "{print}", "f"])).as_deref(), Some("{print}"));
    assert_eq!(shellmask::inline_code("awk", &s(&["-f", "prog.awk", "f"])), None);
}
