use chrono::NaiveDate;
use stick_web::dates::{annotate, clock, dur, fmt, hint, resolve, when};

fn wed() -> NaiveDate {
    NaiveDate::from_ymd_opt(2026, 12, 9).unwrap()
}

fn got(text: &str) -> std::collections::HashMap<String, String> {
    resolve(text, wed())
        .into_iter()
        .map(|(p, d)| (p, fmt(d)))
        .collect()
}

#[test]
fn the_dates_a_message_names_are_worked_out() {
    let cases = [
        ("remind me next monday", "next monday", "Monday 2026-12-14"),
        ("friday 8am", "friday", "Friday 2026-12-11"),
        ("this wednesday", "this wednesday", "Wednesday 2026-12-09"),
        ("next wednesday", "next wednesday", "Wednesday 2026-12-16"),
        ("last friday", "last friday", "Friday 2026-12-04"),
        ("in 3 weeks", "in 3 weeks", "Wednesday 2026-12-30"),
        ("2 days ago", "2 days ago", "Monday 2026-12-07"),
        ("due 22 dec", "22 dec", "Tuesday 2026-12-22"),
        ("dec 22nd", "dec 22nd", "Tuesday 2026-12-22"),
        ("day after tomorrow", "day after tomorrow", "Friday 2026-12-11"),
        ("in 2 months", "in 2 months", "Tuesday 2027-02-09"),
    ];
    for (text, phrase, want) in cases {
        let all = got(text);
        assert_eq!(all.get(phrase).map(|s| s.as_str()), Some(want), "{text}: {all:?}");
    }
}

#[test]
fn a_past_day_rolls_to_next_year() {
    assert_eq!(resolve("on 3 jan", wed())[0].1, NaiveDate::from_ymd_opt(2027, 1, 3).unwrap());
}

#[test]
fn a_month_with_no_day_is_the_first_of_that_month() {
    let today = NaiveDate::from_ymd_opt(2026, 12, 19).unwrap();
    let rs = resolve("we're going to goa in march", today);
    assert_eq!(rs[0].1, NaiveDate::from_ymd_opt(2027, 3, 1).unwrap());
    assert!(annotate("we're going to goa in march", today).contains("2027-03-01"));
    let rs = resolve("the shoot is in february", NaiveDate::from_ymd_opt(2027, 1, 5).unwrap());
    assert_eq!(rs[0].1, NaiveDate::from_ymd_opt(2027, 2, 1).unwrap());
}

#[test]
fn the_front_prompt_carries_the_resolved_date() {
    let block = hint("remind me next monday at 9", wed());
    assert!(block.contains("do not recount"), "{block}");
    assert!(block.contains("\"next monday\" = Monday 2026-12-14"), "{block}");
    assert!(block.contains("(in 5 days)"), "{block}");
    assert!(block.contains("Wednesday 2026-12-09"), "{block}");
    assert_eq!(hint("just a chat", wed()), "");
}

#[test]
fn a_hinglish_day_word_has_no_hour_of_its_own() {
    assert_eq!(
        when("kal", wed()).unwrap(),
        (Some(NaiveDate::from_ymd_opt(2026, 12, 10).unwrap()), None, None)
    );
}

#[test]
fn hinglish_day_and_clock_words_are_read_in_latin() {
    let all = got("kal shaam paanch baje Suresh ko phone karna hai");
    assert_eq!(all.get("kal").map(|s| s.as_str()), Some("Thursday 2026-12-10"));
    let all = got("aaj shaam");
    assert_eq!(all.get("aaj").map(|s| s.as_str()), Some("Wednesday 2026-12-09"));
    let all = got("parso subah");
    assert_eq!(all.get("parso").map(|s| s.as_str()), Some("Friday 2026-12-11"));
}

#[test]
fn the_hour_comes_from_the_part_of_day() {
    assert_eq!(clock("kal shaam paanch baje"), Some((17, 0)));
    assert_eq!(clock("kal dopahar teen baje"), Some((15, 0)));
    assert_eq!(clock("kal subah nau baje"), Some((9, 0)));
    assert_eq!(clock("kal raat do baje"), Some((2, 0)));
    assert_eq!(clock("kal raat das baje"), Some((22, 0)));
    assert_eq!(clock("teen baje"), Some((15, 0)));
    assert_eq!(clock("kal dopahar"), Some((14, 0)));
    assert_eq!(clock("kal subah"), Some((9, 0)));
    assert_eq!(clock("nothing to see"), None);
}

#[test]
fn a_hinglish_when_carries_the_day_and_the_hour() {
    assert_eq!(
        when("kal shaam paanch baje", wed()).unwrap(),
        (
            Some(NaiveDate::from_ymd_opt(2026, 12, 10).unwrap()),
            Some(17),
            Some(0)
        )
    );
    assert_eq!(when("nothing at all", wed()), None);
}

#[test]
fn a_hinglish_phrase_in_the_prompt_carries_its_clock() {
    let block = hint("kal shaam paanch baje", wed());
    assert!(block.contains("\"kal\" = Thursday 2026-12-10 17:00"), "{block}");
}

#[test]
fn a_stored_fact_keeps_the_words_and_gains_the_date() {
    assert_eq!(
        annotate("dentist next monday", wed()),
        "dentist next monday (resolved: next monday = Monday 2026-12-14)"
    );
    // Already annotated, or nothing relative: unchanged.
    let once = annotate("dentist next monday", wed());
    assert_eq!(annotate(&once, wed()), once);
    assert_eq!(annotate("buy milk", wed()), "buy milk");
    assert_eq!(annotate("", wed()), "");
}

#[test]
fn a_duration_shrinks_to_the_unit_that_carries_what_is_left() {
    assert_eq!(dur(45.0), "45s");
    assert_eq!(dur(0.0), "1s");
    assert_eq!(dur(1800.0), "30min");
    assert_eq!(dur(7200.0), "2h");
    assert_eq!(dur(259200.0), "3d");
    assert_eq!(dur(-5.0), "1s");
}
