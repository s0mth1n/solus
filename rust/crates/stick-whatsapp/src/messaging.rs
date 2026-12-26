//! Minimal read/write access to `<data_dir>/messaging.json` (mode 0600),
//! matching the WhatsApp entry stored by `backend/stick/messaging.py`.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use stick_core::atomicwrite::atomic_write_bytes_mode;

const FILE_NAME: &str = "messaging.json";

pub fn load_whatsapp_fields(data_dir: &Path) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    let Ok(raw) = fs::read_to_string(data_dir.join(FILE_NAME)) else {
        return out;
    };
    let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&raw) else {
        return out;
    };
    let Some(fields) = root
        .get("whatsapp")
        .and_then(Value::as_object)
        .and_then(|wa| wa.get("fields"))
        .and_then(Value::as_object)
    else {
        return out;
    };
    for (k, v) in fields {
        if let Some(s) = v.as_str() {
            out.insert(k.clone(), s.to_string());
        }
    }
    out
}

pub fn save_whatsapp_fields(
    data_dir: &Path,
    enabled: bool,
    fields: &Map<String, Value>,
) -> std::io::Result<()> {
    let path = data_dir.join(FILE_NAME);
    let mut root = fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    let entry = root
        .entry("whatsapp".to_string())
        .or_insert_with(|| json!({"enabled": false, "fields": {}}));
    if !entry.is_object() {
        *entry = json!({"enabled": false, "fields": {}});
    }
    let wa_obj = entry.as_object_mut().unwrap();
    wa_obj.insert("enabled".to_string(), Value::Bool(enabled));
    let target_fields = wa_obj
        .entry("fields".to_string())
        .or_insert_with(|| Value::Object(Map::new()));
    if !target_fields.is_object() {
        *target_fields = Value::Object(Map::new());
    }
    let f_map = target_fields.as_object_mut().unwrap();
    for (k, v) in fields {
        if let Some(s) = v.as_str() {
            let trimmed = s.trim();
            if !trimmed.is_empty() {
                f_map.insert(k.clone(), Value::String(trimmed.to_string()));
            }
        }
    }
    let body = serde_json::to_vec(&Value::Object(root)).unwrap_or_else(|_| b"{}".to_vec());
    atomic_write_bytes_mode(&path, &body, Some(0o600))
}
