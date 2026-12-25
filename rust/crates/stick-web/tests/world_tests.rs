use chrono::NaiveDate;
use serde_json::json;
use stick_web::world::{
    convert, convert_with_rate, date_math, distance_line, haversine_km, is_currency,
    place_label, place_line, weather_line, weather_words,
};

fn today() -> NaiveDate {
    NaiveDate::from_ymd_opt(2026, 12, 17).unwrap()
}

#[test]
fn the_weekday_of_a_date_and_how_far_off_it_is() {
    assert_eq!(
        date_math("weekday", "2027-02-03", "", 0, today()),
        "2027-02-03 is a Wednesday (in 48 days)."
    );
    assert!(date_math("weekday", "2026-12-17", "", 0, today()).ends_with("(today)."));
    assert!(date_math("weekday", "2026-12-18", "", 0, today()).ends_with("(tomorrow)."));
    assert!(date_math("weekday", "2026-12-16", "", 0, today()).ends_with("(yesterday)."));
}

#[test]
fn days_between_two_dates() {
    assert_eq!(
        date_math("between", "2026-12-17", "2027-02-03", 0, today()),
        "2026-12-17 to 2027-02-03 is 48 days."
    );
    assert_eq!(
        date_math("between", "2027-01-01", "2027-01-02", 0, today()),
        "2027-01-01 to 2027-01-02 is 1 day."
    );
    assert_eq!(
        date_math("between", "2027-01-01", "2027-01-01", 0, today()),
        "2027-01-01 and 2027-01-01 are the same day."
    );
}

#[test]
fn add_days_crosses_a_month_end() {
    assert_eq!(
        date_math("add", "2026-12-31", "", 1, today()),
        "2026-12-31 plus 1 days is 2027-01-01, a Friday."
    );
}

#[test]
fn an_iso_date_without_a_leading_zero_is_read() {
    assert_eq!(
        date_math("weekday", "2027-2-3", "", 0, today()),
        "2027-02-03 is a Wednesday (in 48 days)."
    );
}

#[test]
fn an_unreadable_date_is_an_error_that_teaches_the_shape() {
    let out = date_math("weekday", "next tuesday", "", 0, today());
    assert!(out.starts_with("error:"), "{out}");
    assert!(out.contains("2027-02-03"), "{out}");
}

#[test]
fn an_unknown_operation_names_the_ones_that_work() {
    let out = date_math("guess", "2027-02-03", "", 0, today());
    assert!(out.starts_with("error:"));
    assert!(out.contains("weekday") && out.contains("between") && out.contains("add"));
}

#[test]
fn units_convert_exactly() {
    assert_eq!(convert(12.0, "km", "mi"), "12 km is 7.4565 mi");
    assert_eq!(convert(1.0, "mi", "km"), "1 mi is 1.6093 km");
    assert_eq!(convert(1.0, "kg", "lb"), "1 kg is 2.2046 lb");
    assert_eq!(convert(1.0, "GB", "MB"), "1 gb is 1000 mb");
}

#[test]
fn temperature_uses_an_offset_not_a_factor() {
    assert_eq!(convert(30.0, "C", "F"), "30 C is 86 F");
    assert_eq!(convert(212.0, "F", "C"), "212 F is 100 C");
    assert_eq!(convert(0.0, "C", "K"), "0 C is 273.15 K");
}

#[test]
fn an_unknown_unit_refuses_and_lists_what_works() {
    let out = convert(2.0, "furlong", "mi");
    assert!(out.starts_with("error:"));
    assert!(out.contains("I do not know furlong"));
    assert!(out.contains("length") && out.contains("currency"));
}

#[test]
fn currency_never_uses_a_rate_this_module_invented() {
    let out = convert(20.0, "usd", "inr");
    assert!(out.starts_with("error:"));
}

#[test]
fn currency_with_a_fetched_rate_says_when_it_was_published() {
    let out = convert_with_rate(20.0, "USD", "INR", 88.5, "Sun, 14 Dec 2026 00:02:31 +0000");
    assert!(out.starts_with("20 USD is 1770 INR"), "{out}");
    assert!(out.contains("published Sun, 14 Dec 2026"));
}

#[test]
fn currency_codes_are_recognised_without_mistaking_units() {
    assert!(is_currency("usd"));
    assert!(!is_currency("min"));
    assert!(!is_currency("days"));
}

#[test]
fn the_weather_line_reads_current_and_daily() {
    let payload = json!({
        "current": {"temperature_2m": 24.4, "apparent_temperature": 26.1,
                    "weather_code": 3, "wind_speed_10m": 8.2},
        "daily": {"time": ["2026-12-17", "2026-12-18"],
                  "weather_code": [3, 61],
                  "temperature_2m_max": [29.2, 27.0],
                  "temperature_2m_min": [18.1, 17.4],
                  "precipitation_probability_max": [10, 80]}
    });
    let out = weather_line("Pune (MH, IN)", &payload, 2);
    assert!(
        out.starts_with(
            "now in Pune (MH, IN): 24.4C, feels 26.1C, overcast, wind 8.2 km/h"
        ),
        "{out}"
    );
    assert!(out.contains("today 18.1 to 29.2C, overcast, rain 10%"), "{out}");
    assert!(out.contains("Friday 17.4 to 27C, light rain, rain 80%"), "{out}");
    assert!(out.ends_with('.'), "{out}");
}

#[test]
fn an_empty_forecast_is_an_error_not_an_empty_answer() {
    let out = weather_line("Pune", &json!({}), 1);
    assert!(out.starts_with("error:"));
    assert!(out.contains("Nothing was read"));
}

#[test]
fn an_unlisted_weather_code_says_so() {
    assert_eq!(weather_words(&json!(1234)), "an unlisted condition (1234)");
    assert_eq!(weather_words(&json!(0)), "clear");
}

#[test]
fn a_place_label_carries_the_region() {
    let rows = vec![json!({"name": "Pune", "admin1": "MH", "country_code": "IN"})];
    assert_eq!(place_line(&rows, "Pune"), "Pune (MH, IN)");
    assert_eq!(place_line(&[], "Pune"), "");
    let row = json!({"display_name": "Pune, Maharashtra, India", "lat": "18.52", "lon": "73.85"});
    assert_eq!(place_label(&row, "Pune"), "Pune, Maharashtra, India (18.5, 73.8)");
}

#[test]
fn the_distance_keeps_the_road_and_the_straight_line_apart() {
    let km = haversine_km(18.52, 73.85, 19.07, 72.87);
    assert!((km - 118.0).abs() < 3.0, "{km}");
    let line = distance_line("Pune, MH (18.5, 73.8)", "Mumbai, MH (19.0, 72.8)", km, None);
    assert!(line.contains("as the crow flies"), "{line}");
    assert!(line.contains("road distance could not be read"), "{line}");
    let route = json!({"distance": 150000.0, "duration": 9000.0});
    let line = distance_line("Pune, MH (18.5, 73.8)", "Mumbai, MH (19.0, 72.8)", km, Some(&route));
    assert!(line.contains("150 km by road"), "{line}");
    assert!(line.contains("about 2 h 30 min"), "{line}");
}
