use stick_web::pagewatch::{
    describe, diff, fingerprint, judge, lines, mask, phrases, phrases_str, rule, view, Rule,
    FOCUS_MAX, IGNORE_MAX,
};

#[test]
fn news_that_looks_like_noise_is_kept() {
    for kept in [
        "Departs 14:05",
        "Concert moved to 5 Jan 2027",
        "Only 2 left in stock",
        "Price Rs. 1,999",
    ] {
        assert_eq!(mask(kept), kept, "{kept}");
    }
    for gone in [
        "Last updated: 19 Dec 2026 14:05",
        "as of 10:31 am",
        "posted 3 hours ago",
        "12:00:59",
        "1,234 people are viewing",
        "Views: 5,120",
        "(c) 2026",
    ] {
        assert!(mask(gone).contains('\u{2026}'), "{gone} -> {}", mask(gone));
    }
}

#[test]
fn a_noise_free_page_keeps_the_text_an_older_build_hashed() {
    assert_eq!(fingerprint("price 100 rupees"), "price 100 rupees");
    // Whitespace and noise collapse, so a rewritten clock is not a change.
    assert_eq!(
        fingerprint("Price 10\nUpdated at 10:00:01"),
        fingerprint("Price   10   Updated at 11:00:01")
    );
    assert_eq!(mask("Price 10\nUpdated at 10:00:01"), "Price 10\n\u{2026}");
}

#[test]
fn page_lines_are_one_per_block_and_a_row_stays_one_line() {
    let body = "<table><tr><td>A2</td><td>5,999</td></tr></table>\
                <p>Hello <b>there</b></p><script>x()</script>";
    assert_eq!(lines(body), vec!["A2 5,999", "Hello there"]);
}

#[test]
fn ignored_phrases_and_a_focus_phrase_keep_only_the_watched_part() {
    let body = "<h1>Flat 4B</h1><div>Sponsored: sofas</div>\
                <div>Rent</div><div>30,000 per month</div>\
                <p>Neighbourhood news: fair</p>";
    let got = view(body, &["sponsored".into()], "Rent");
    assert_eq!(got, vec!["Rent", "30,000 per month"]);
    // No match is an empty view, not the whole page.
    assert!(view(body, &[], "Tickets").is_empty());
}

#[test]
fn a_moved_number_is_one_change_and_a_clock_is_not_reported() {
    let said = diff("Model\nA1 4,999\nA2 6,499", "Model\nA1 4,999\nA2 5,999", 2);
    assert!(said.contains("A2 6,499"), "{said}");
    assert!(said.contains("A2 5,999"), "{said}");
    assert!(!said.contains("A1"), "{said}");
    assert_eq!(
        diff("Price 10\nUpdated at 10:00:01", "Price 10\nUpdated at 11:00:01", 2),
        ""
    );
}

#[test]
fn the_diff_limits_what_it_quotes_and_counts_the_rest() {
    let said = diff("a one\nb two\nc three", "a one 1\nb two 2\nc three 3\nd four", 2);
    assert!(said.contains("more line"), "{said}");
}

#[test]
fn his_words_become_a_rule() {
    let cases: Vec<(&str, Option<Rule>)> = vec![
        (
            "tell me when it drops below 2000",
            Some(Rule::Num {
                op: "<",
                limit: 2000.0,
                subject: String::new(),
            }),
        ),
        (
            "price is under 5000",
            Some(Rule::Num {
                op: "<",
                limit: 5000.0,
                subject: "price".into(),
            }),
        ),
        (
            "rent drops to 25,000",
            Some(Rule::Num {
                op: "<=",
                limit: 25000.0,
                subject: "rent".into(),
            }),
        ),
        (
            "rating goes over 4.5",
            Some(Rule::Num {
                op: ">",
                limit: 4.5,
                subject: "rating".into(),
            }),
        ),
        (
            "iphone under rs 60k",
            Some(Rule::Num {
                op: "<",
                limit: 60000.0,
                subject: String::new(),
            }),
        ),
        (
            "when \"Sold out\" disappears",
            Some(Rule::Text {
                want: false,
                text: "Sold out".into(),
            }),
        ),
        (
            "no longer says Out of stock",
            Some(Rule::Text {
                want: false,
                text: "Out of stock".into(),
            }),
        ),
        (
            "back in stock appears",
            Some(Rule::Text {
                want: true,
                text: "back in stock".into(),
            }),
        ),
        ("the page says registration open", Some(Rule::Text {
            want: true,
            text: "registration open".into(),
        })),
        ("the tickets are on sale", None),
        ("the sale has started", None),
    ];
    for (words, want) in cases {
        assert_eq!(rule(words), want, "{words}");
    }
}

#[test]
fn an_operator_word_with_no_number_does_not_end_the_search() {
    // "under" has no number after it; the rule is the "below 100" that follows,
    // as the Python pattern reads it in the same pass.
    assert_eq!(
        rule("price under review, price below 100"),
        Some(Rule::Num {
            op: "<",
            limit: 100.0,
            subject: "price".into(),
        })
    );
    assert_eq!(
        rule("price or lower than 10"),
        Some(Rule::Num {
            op: "<",
            limit: 10.0,
            subject: "price".into(),
        })
    );
}

#[test]
fn a_rule_is_described_in_plain_words() {
    assert_eq!(
        describe(&rule("rent drops to 25,000").unwrap()),
        "rent <= 25000"
    );
    assert_eq!(
        describe(&rule("tell me when it drops below 2000").unwrap()),
        "the price < 2000"
    );
    assert_eq!(
        describe(&rule("\"Sold out\" disappears").unwrap()),
        "\"Sold out\" disappears"
    );
}

#[test]
fn a_model_number_is_not_read_as_the_price() {
    let r = rule("iphone under rs 60k").unwrap();
    let judged = judge(&r, "iPhone 15 Pro\nRs. 59,999").unwrap();
    assert_eq!(judged.value, "59,999");
    assert!(judged.met);
}

#[test]
fn two_candidates_go_to_the_model_instead_of_a_guess() {
    let r = rule("it drops below 2000").unwrap();
    assert_eq!(judge(&r, "Was Rs. 2,999\nNow Rs. 2,499"), None);
    // One candidate: judged by rule.
    let judged = judge(&r, "Now Rs. 1,999").unwrap();
    assert!(judged.met);
    assert_eq!(judged.value, "1,999");
}

#[test]
fn text_rules_judge_appearing_and_disappearing() {
    let gone = rule("\"Sold out\" disappears").unwrap();
    assert!(!judge(&gone, "Blue kettle\nSold out").unwrap().met);
    assert!(judge(&gone, "Blue kettle\nAdd to cart").unwrap().met);
    let comes = rule("the page says registration open").unwrap();
    assert!(!judge(&comes, "Registration closed").unwrap().met);
    assert!(judge(&comes, "Registration open").unwrap().met);
}

#[test]
fn a_named_number_above_a_threshold() {
    let r = rule("temperature above 35").unwrap();
    assert!(!judge(&r, "Temperature 31 C\nHumidity 70%").unwrap().met);
    let judged = judge(&r, "Temperature 36 C\nHumidity 70%").unwrap();
    assert!(judged.met);
    assert_eq!(judged.value, "36");
}

#[test]
fn ignore_phrases_are_bounded() {
    let many: Vec<String> = (0..40).map(|_| "p".repeat(300)).collect();
    let got = phrases(many, IGNORE_MAX);
    let used: usize = got.iter().map(|p| p.chars().count() + 1).sum();
    assert!(used <= IGNORE_MAX, "{used}");
    assert_eq!(phrases_str("Sponsored;Ad", IGNORE_MAX), vec!["sponsored", "ad"]);
    assert_eq!(phrases_str("Sponsored;sponsored", IGNORE_MAX), vec!["sponsored"]);
    assert_eq!(FOCUS_MAX, 120);
    assert_eq!(IGNORE_MAX, 600);
}
