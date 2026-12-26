//! Traces out of the process, as OTLP/HTTP JSON, when `telemetry.otlp_endpoint`
//! is set. A collector that is down or slow never costs him a turn.

use std::time::Duration;

use serde_json::{json, Value};

/// The body for these spans.
pub fn payload(spans: &[Value]) -> Value {
    json!({"resourceSpans": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": "stick"}},
            {"key": "service.version", "value": {"stringValue": env!("CARGO_PKG_VERSION")}},
        ]},
        "scopeSpans": [{"scope": {"name": "stick.trace", "version": "1"}, "spans": spans}],
    }]})
}

/// One POST to `<endpoint>/v1/traces`; false is "keep them for next time".
pub async fn send(endpoint: &str, spans: &[Value]) -> bool {
    let Ok(client) = reqwest::Client::builder().timeout(Duration::from_secs(5)).build() else {
        return false;
    };
    let url = format!("{}/v1/traces", endpoint.trim_end_matches('/'));
    client.post(url).json(&payload(spans)).send().await.is_ok_and(|r| r.status().is_success())
}
