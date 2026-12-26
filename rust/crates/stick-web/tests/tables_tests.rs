//! Behavior tests ported from `_ref/tables/tests/test_rows.py` plus parser
//! verification tests covering `_ref/tables/pageparse.py`.

use serde_json::json;
use std::fs;
use stick_web::pageparse::{self, check_row, locate, page_text, parse_page, re_extract, reader_sentence};
use stick_web::rows::{self, Row};

// ---------------- rows behavior (from test_rows.py) ----------------

#[test]
fn document_is_rendered_from_rows_we_hold() {
    let raws = vec![
        json!({
            "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
            "airline": "IndiGo", "fare": "6,965", "fare_source": "ixigo"
        }),
        json!({
            "dep": "08:50", "arr": "11:15", "flight": "QP 1802",
            "airline": "Akasa Air", "fare": "9,454"
        }),
    ];
    let cited = vec!["https://www.ixigo.com/flights".to_string()];
    let (accepted, rejected) = rows::accept_all(&raws, Some(&cited), None);
    assert!(rejected.is_empty(), "{rejected:?}");
    let body = rows::render_body(&accepted, &[]);
    // Duration is computed from the row's own times: 07:25 to 09:35 is 2h 10m.
    assert!(body.contains("2h 10m") && !body.contains("2h 05m"), "{body}");
    // Unattributed fare says so in its own cell.
    assert!(body.contains("Rs 9,454 (not confirmed)"), "{body}");
    let cov = rows::cover(&accepted, "", "");
    assert!(cov.starts_with("2 flights,"), "{cov}");
    assert_eq!(cov.matches("Rs ").count(), 1, "{cov}");
}

#[test]
fn row_cannot_carry_two_values_in_one_cell() {
    let (row, problems) = rows::accept(
        &json!({"dep": "07:25/07:30", "arr": "09:35", "flight": "6E 2375"}),
        None,
        None,
        None,
    );
    assert!(row.is_none());
    assert!(problems.iter().any(|p| p.text.contains("holds two values")), "{problems:?}");
}

#[test]
fn span_over_12h_is_not_a_row() {
    let (row, problems) = rows::accept(
        &json!({"dep": "00:15", "arr": "22:00", "flight": "6E 6671"}),
        None,
        None,
        None,
    );
    assert!(row.is_none());
    assert!(problems.iter().any(|p| p.text.contains("not a flight")), "{problems:?}");
}

#[test]
fn invented_designator_is_refused() {
    for code in ["AKJ620C", "AKJ1802", "ZZ9999"] {
        let (row, problems) = rows::accept(
            &json!({"dep": "09:10", "arr": "11:00", "flight": code}),
            None,
            None,
            None,
        );
        assert!(row.is_none(), "{code}");
        assert!(
            problems.iter().any(|p| p.text.contains("not an airline code")),
            "{problems:?}"
        );
    }
}

#[test]
fn fare_must_cite_a_source_the_document_cites() {
    let cited = vec!["https://www.ixigo.com/flights/pnq-del".to_string()];
    let (row, problems) = rows::accept(
        &json!({
            "dep": "08:50", "arr": "11:15",
            "fare": "10,579", "fare_source": "makemytrip.com",
            "airline": "Akasa Air"
        }),
        Some(&cited),
        None,
        None,
    );
    assert!(row.is_none());
    assert!(problems.iter().any(|p| p.text.contains("does not cite")), "{problems:?}");
}

#[test]
fn row_crossing_midnight_keeps_duration_and_marks_arrival() {
    let cited = vec!["https://www.ixigo.com/flights".to_string()];
    let (accepted, rejected) = rows::accept_all(
        &[
            json!({"dep": "23:50", "arr": "01:20", "flight": "AI 1838", "airline": "Air India"}),
            json!({"dep": "08:50", "arr": "11:15", "flight": "QP 1802", "airline": "Akasa Air"}),
        ],
        Some(&cited),
        None,
    );
    assert!(rejected.is_empty(), "{rejected:?}");
    assert_eq!(accepted[0].duration(), Some(90));
    assert!(accepted[0].overnight());
    let body = rows::render_body(&accepted, &[]);
    assert!(body.contains("01:20 +1"), "{body}");
    assert!(!body.contains("11:15 +1"), "{body}");
    assert!(body.contains("| 1h 30m |"), "{body}");
}

#[test]
fn renderer_prints_every_declared_field() {
    let (accepted, _) = rows::accept_all(&[json!({"dep": "08:50", "flight": "QP 1802"})], None, None);
    let body = rows::render_body(&accepted, &[]);
    let lines: Vec<&str> = body.lines().collect();
    assert_eq!(lines[0].matches('|').count(), rows::FIELDS.len() + 1, "{}", lines[0]);
    assert_eq!(lines[2].matches('|').count(), rows::FIELDS.len() + 1, "{}", lines[2]);
    assert!(lines[2].contains("not stated"), "{}", lines[2]);
}

#[test]
fn money_keeps_paise_and_omits_zero_decimals() {
    let cited = vec!["https://www.ixigo.com/x".to_string()];
    let (accepted, rejected) = rows::accept_all(
        &[
            json!({
                "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
                "airline": "IndiGo", "fare": "6,965.50", "fare_source": "ixigo"
            }),
            json!({
                "dep": "06:00", "arr": "08:10", "flight": "QP 1802",
                "airline": "Akasa Air", "fare": "15,625.00", "fare_source": "ixigo"
            }),
        ],
        Some(&cited),
        None,
    );
    assert!(rejected.is_empty(), "{rejected:?}");
    let body = rows::render_body(&accepted, &[]);
    assert!(body.contains("Rs 6,965.50") && body.contains("Rs 15,625"), "{body}");
    assert!(!body.contains("15,625.00"), "{body}");
}

#[test]
fn deployment_can_extend_designator_set() {
    let dir = std::env::temp_dir().join(format!("stick-codes-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    fs::write(
        dir.join("airline_codes.json"),
        json!({"codes": {"XX": "Test Air"}}).to_string(),
    )
    .unwrap();
    let codes = rows::load_codes(Some(&dir));
    let (row, probs) = rows::accept(
        &json!({"dep": "09:10", "arr": "11:00", "flight": "XX1234"}),
        None,
        Some(&codes),
        None,
    );
    assert!(row.is_some() && probs.is_empty(), "{probs:?}");

    let base_codes = rows::load_codes(None);
    let (row2, probs2) = rows::accept(
        &json!({"dep": "09:10", "arr": "11:00", "flight": "XX1234"}),
        None,
        Some(&base_codes),
        None,
    );
    assert!(row2.is_none());
    assert!(probs2[0].text.contains("XX1234"), "{probs2:?}");
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn note_in_internal_register_never_reaches_document() {
    let (accepted, _) = rows::accept_all(
        &[json!({"dep": "08:50", "arr": "11:15", "flight": "QP 1802"})],
        None,
        None,
    );
    let body = rows::render_body(
        &accepted,
        &[
            "A row was removed because the guard refused it.",
            "",
            "Fares are from ixigo on 10 December 2026.",
        ],
    );
    assert!(!body.contains("removed") && !body.contains("guard"), "{body}");
    assert!(body.contains("Fares are from ixigo"), "{body}");
    assert!(!body.contains("\n\n\n"), "{body}");
    assert!(!rows::register_ok("the parser dropped it"));
    assert!(rows::register_ok("Fares are from ixigo on 10 December 2026."));
}

#[test]
fn designator_outside_domestic_core_leaves_trace() {
    let cited = vec!["https://www.ixigo.com/flights".to_string()];
    let (accepted, rejected) = rows::accept_all(
        &[
            json!({"dep": "07:25", "arr": "09:35", "flight": "EK 500", "airline": "Emirates"}),
            json!({"dep": "08:50", "arr": "11:15", "flight": "QP 1802", "airline": "Akasa Air"}),
        ],
        Some(&cited),
        None,
    );
    assert!(rejected.is_empty(), "{rejected:?}");
    assert_eq!(rows::rare_designators(&accepted), vec!["EK 500"]);
}

#[test]
fn row_is_checked_against_its_single_span() {
    let span = "IndiGo 6E 2375 07:25 09:35 6,965.50";
    let (row, probs) = rows::accept(
        &json!({
            "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
            "airline": "IndiGo", "fare": "6,965.50", "span": span
        }),
        None,
        None,
        None,
    );
    let row = row.expect("valid row");
    assert!(probs.is_empty());
    assert_eq!(row.span, span);
    assert!(!row.unverified);

    let (bad, why) = rows::accept(
        &json!({
            "dep": "07:25", "arr": "09:35", "flight": "QP 1802",
            "airline": "IndiGo", "fare": "6,965.50", "span": span
        }),
        None,
        None,
        None,
    );
    assert!(bad.is_none());
    assert!(why[0].text.contains("not in the span this row quoted"), "{why:?}");

    let (bad2, why2) = rows::accept(
        &json!({
            "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
            "airline": "IndiGo", "fare": "9,454", "span": span
        }),
        None,
        None,
        None,
    );
    assert!(bad2.is_none());
    assert!(why2[0].text.contains("not in the span this row quoted"), "{why2:?}");
}

#[test]
fn row_without_span_is_unverified_and_round_trips() {
    let (row, probs) = rows::accept(
        &json!({"dep": "07:25", "arr": "09:35", "flight": "6E 2375", "airline": "IndiGo"}),
        None,
        None,
        None,
    );
    let row = row.expect("row accepted");
    assert!(probs.is_empty());
    assert!(row.unverified);
    let back = Row::from_dict(&row.to_dict());
    assert!(back.unverified && back.span.is_empty());
}

#[test]
fn span_must_be_in_stored_page_text_and_widening_is_recorded() {
    let page = "IndiGo 6E 2375 07:25 09:35 Rs 6,965.50 base Rs 6,465.50 discounted";
    let raw = json!({
        "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
        "airline": "IndiGo", "fare": "6,965.50",
        "span": page,
        "source_url": "https://www.ixigo.com/f",
        "source_hash": "abc"
    });
    let (row, probs) = rows::accept(&raw, None, None, Some(page));
    let row = row.expect("exact span accepted");
    assert!(probs.is_empty());
    assert_eq!(row.source_hash, "abc");

    // Wrong transcription whose row values all exist on the page line widens to the page line.
    let mut bad = raw.clone();
    bad["span"] = json!("IndiGo 6E 2375 07:25 09:35 Rs 5,999");
    let (got, why) = rows::accept(&bad, None, None, Some(page));
    let got = got.expect("widened row");
    assert!(why.is_empty());
    assert_eq!(got.span, page);
    assert!(got.span_widened.contains("5,999"), "{}", got.span_widened);

    // A fare not on the page is refused.
    let mut worse = raw.clone();
    worse["fare"] = json!("5,999");
    worse["span"] = json!("IndiGo 6E 2375 07:25 09:35 Rs 5,999");
    let (gone, why2) = rows::accept(&worse, None, None, Some(page));
    assert!(gone.is_none());
    assert!(why2.iter().any(|w| w.text.contains("not in the page it cites")), "{why2:?}");

    // Empty stored page cannot verify any span.
    let (got2, why3) = rows::accept(&raw, None, None, Some(""));
    assert!(got2.is_none());
    assert!(why3.iter().any(|w| w.text.contains("cannot be checked")), "{why3:?}");
}

#[test]
fn two_fare_cell_is_accepted_and_prints_both() {
    let cited = vec!["https://www.ixigo.com/flights".to_string()];
    let (accepted, rejected) = rows::accept_all(
        &[json!({
            "dep": "07:25", "arr": "09:35", "flight": "6E 2375",
            "airline": "IndiGo", "fare": "Rs 11,346 (Rs 10,746)",
            "fare_source": "ixigo"
        })],
        Some(&cited),
        None,
    );
    assert!(rejected.is_empty(), "{rejected:?}");
    let cells = rows::cell_values(&accepted[0]);
    assert!(cells["fare"].contains("11,346") && cells["fare"].contains("10,746"), "{cells:?}");
}

#[test]
fn title_with_window_rewrites_unmatched_time_in_any_notation() {
    let (accepted, _) = rows::accept_all(
        &[
            json!({"dep": "00:10", "arr": "02:20", "flight": "6E 521", "airline": "IndiGo"}),
            json!({"dep": "05:10", "arr": "07:20", "flight": "AI 2470", "airline": "Air India"}),
        ],
        None,
        None,
    );
    let out12 = rows::title_with_window(
        "Flights Pune to Delhi, 10 December 2026 - 9am IST Departure",
        &accepted,
        90,
    );
    assert!(out12.contains("nothing at 09:00") && out12.contains("00:10 to 05:10"), "{out12}");
    assert!(!out12.contains("9am"), "{out12}");
    assert!(out12.starts_with("Flights Pune to Delhi, 10 December 2026"), "{out12}");

    let same12 = "Flights Pune to Delhi - 5am";
    assert_eq!(rows::title_with_window(same12, &accepted, 90), same12);

    let plain = "Flights Pune to Delhi, 10 December 2026";
    assert_eq!(rows::title_with_window(plain, &accepted, 90), plain);

    let out24 = rows::title_with_window("Flights Pune to Delhi - 18:00 Departure", &accepted, 90);
    assert!(out24.contains("nothing at 18:00") && out24.contains("00:10 to 05:10"), "{out24}");
    assert!(!out24.contains("- 18:00 Departure"), "{out24}");

    let same24 = "Flights Pune to Delhi - 00:10 Departure";
    assert_eq!(rows::title_with_window(same24, &accepted, 90), same24);

    let at_nine = rows::title_with_window("Flights Pune to Delhi - departure at nine", &accepted, 90);
    assert!(at_nine.contains("nothing at 09:00"), "{at_nine}");
}

#[test]
fn set_checks_scope_and_checked_close_behave() {
    let dup_rows = vec![
        Row {
            dep: Some(70), arr: Some(200), flight: "6E 819".into(), airline: "IndiGo".into(),
            stops: Some(0), ..Default::default()
        },
        Row {
            dep: Some(70), arr: Some(240), flight: "6E 819".into(), airline: "IndiGo".into(),
            stops: Some(0), ..Default::default()
        },
    ];
    let set_probs = rows::check_set(&dup_rows);
    assert!(!set_probs.is_empty());
    assert!(set_probs[0].text.contains("different times"), "{set_probs:?}");

    let speed_rows = vec![
        Row {
            dep: Some(60), arr: Some(300), flight: "6E 101".into(), airline: "IndiGo".into(),
            stops: Some(0), ..Default::default()
        },
        Row {
            dep: Some(60), arr: Some(200), flight: "AI 202".into(), airline: "Air India".into(),
            stops: Some(1), ..Default::default()
        },
    ];
    let sp = rows::check_set(&speed_rows);
    assert!(sp.iter().any(|p| p.text.contains("labelled non-stop")), "{sp:?}");

    let (scope, _) = rows::page_scope("Flights Pune to Delhi\nShowing Air India only\n07:25 09:35");
    assert_eq!(scope, "Air India");
    let (both, _) = rows::page_scope("Showing Air India and IndiGo flights");
    assert_eq!(both, "");

    let mut derived = Row {
        dep: Some(445), arr: Some(575), flight: "6E 2375".into(), airline: "IndiGo".into(),
        fare: Some(696500), fare_source: "ixigo".into(), ..Default::default()
    };
    derived.mark_derived("airline");
    let close = rows::checked_close(&[derived], true);
    assert!(close.contains("from") || close.contains("flight code 6E"), "{close}");
}

// ---------------- pageparse behavior ----------------

#[test]
fn page_text_preserves_blocks_and_strips_scripts() {
    let html = "<html><head><title>Flights</title></head><body>\
        <script>var x = 1;</script><!-- hidden -->\
        <div>6E 2375 IndiGo</div><div>07:25</div><div>09:35</div><div>&#8377;6,965</div>\
        </body></html>";
    let txt = page_text(html);
    assert!(!txt.contains("var x") && !txt.contains("hidden") && !txt.contains("Flights"));
    assert_eq!(txt.lines().count(), 4, "{txt}");
    assert!(txt.contains("₹6,965"), "{txt}");
}

#[test]
fn parse_page_extracts_verifies_and_catches_arithmetic_errors() {
    let page = "2 flights found\n\
        6E 2375 IndiGo 07:25 09:35 2h 10m Non-stop ₹6,965\n\
        QP 1802 Akasa Air 08:50 11:15 2h 25m 1 stop ₹9,454 ₹8,954\n\
        6E 2375 IndiGo 07:25 09:35 2h 10m Non-stop ₹6,965\n\
        See AI 999 for baggage rules.\n";
    let res = parse_page(page);
    assert_eq!(res.claimed, Some(2));
    assert_eq!(res.claimed_text, "2 flights found");
    assert_eq!(res.rows.len(), 2, "{res:?}");
    assert_eq!(res.repeats.len(), 1);
    assert_eq!(res.loose.len(), 1);
    assert_eq!(res.loose[0].1, "AI 999");

    // Both rows pass locate + re_extract + arithmetic.
    for row in &res.rows {
        let probs = check_row(row, page);
        assert!(probs.is_empty(), "{probs:?}");
        for cell in row.cells.values() {
            assert_eq!(locate(page, cell, row), "");
            assert_eq!(re_extract(page, row, &cell.field), "");
        }
    }
    assert_eq!(res.rows[1].prices.len(), 2);
    assert_eq!(res.rows[1].pair.len(), 1);

    // Mismatched duration fails arithmetic check.
    let bad_dur = "6E 2375 IndiGo 07:25 09:35 4h 10m ₹6,965";
    let r2 = parse_page(bad_dur);
    assert_eq!(r2.rows.len(), 1);
    let probs = check_row(&r2.rows[0], bad_dur);
    assert!(probs.iter().any(|p| p.contains("wrong columns")), "{probs:?}");
    let sent = reader_sentence(&r2, Some(0), &probs);
    assert!(sent.contains("disagree"), "{sent}");
}

#[test]
fn parse_page_handles_left_side_times_ambiguous_and_overnight() {
    let left_page = "IndiGo leaves at 00:10 arrives 02:20 (6E 6671) ₹5,100.";
    let res = parse_page(left_page);
    assert_eq!(res.rows.len(), 1, "{res:?}");
    assert_eq!(res.rows[0].cells["dep"].text, "00:10");
    assert_eq!(res.rows[0].cells["arr"].text, "02:20");
    assert!(check_row(&res.rows[0], left_page).is_empty());

    let amb_page = "Departs 06:00 for 6E 521 arriving 08:10.";
    let amb = parse_page(amb_page);
    assert!(amb.rows.is_empty());
    assert_eq!(amb.ambiguous.len(), 1);
    let msg = reader_sentence(&amb, Some(0), &[]);
    assert!(msg.contains("cannot be told from the page"), "{msg}");

    let overnight = "AI 1838 Air India 08:10 09:15 25h 5m ₹12,500";
    let ov = parse_page(overnight);
    assert_eq!(ov.rows.len(), 1);
    assert!(check_row(&ov.rows[0], overnight).is_empty());

    // Decimal duration "2.1h" = 126 minutes; 07:00 to 09:05 = 125 min (within 5 min tolerance).
    let dec = "6E 100 IndiGo 07:00 09:05 2.1h ₹4,999";
    let dr = parse_page(dec);
    assert_eq!(dr.rows.len(), 1);
    assert!(check_row(&dr.rows[0], dec).is_empty());
}

#[test]
fn parse_page_handles_airline_only_rows_and_cuts_discounts() {
    let page = "IndiGo\n07:25\nPNQ\n2h 10m\nNon-stop\n09:35\nDEL\n₹6,965\nRs 215 OFF using code FLY\n";
    let res = parse_page(page);
    assert_eq!(res.rows.len(), 1, "{res:?}");
    let row = &res.rows[0];
    assert_eq!(row.cells["airline"].text, "IndiGo");
    assert_eq!(row.cells["dep"].text, "07:25");
    assert_eq!(row.cells["arr"].text, "09:35");
    assert_eq!(row.prices.len(), 1);
    assert_eq!(row.prices[0].text, "6,965");
    assert!(check_row(row, page).is_empty());
}

#[test]
fn parse_page_joins_connecting_designators_and_refuses_too_many_prices() {
    let conn = "6E 6117, 6E 521 07:00 11:30 4h 30m 1 stop ₹8,200";
    let res = parse_page(conn);
    assert_eq!(res.rows.len(), 1, "{res:?}");
    assert_eq!(res.rows[0].flight(), "6E 6117, 6E 521");
    assert!(check_row(&res.rows[0], conn).is_empty());

    let many_prices = "6E 2375 07:25 09:35 ₹5,000 ₹6,000 ₹7,000";
    let mp = parse_page(many_prices);
    assert_eq!(mp.rows.len(), 1);
    let probs = check_row(&mp.rows[0], many_prices);
    assert!(probs.iter().any(|p| p.contains("prints 3 prices")), "{probs:?}");
    let _ = pageparse::VERSION;
}
