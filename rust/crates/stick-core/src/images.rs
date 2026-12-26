//! Inline-image token accounting and wire-message image recovery, shared by
//! the agent compaction layer and the provider chain (adapted from
//! jcode-compaction-core).

/// Flat estimated token cost per inline image (prevents base64 byte length from
/// triggering spurious triple compactions on free tiers).
pub const IMAGE_TOKEN_COST: usize = 1600;
/// VPS-sized tool-image decay bounds (scaled down from jcode's 48 MiB / 24 MiB).
pub const TOOL_IMAGE_DECAY_TRIGGER_BYTES: usize = 4 * 1024 * 1024;
pub const TOOL_IMAGE_DECAY_KEEP_BYTES: usize = 2 * 1024 * 1024;

/// Detect provider HTTP 400 errors caused by rejecting inline images so Stick
/// can strip images cleanly instead of poisoning the chat session.
pub fn is_image_rejection_error(err: &str) -> bool {
    let low = err.to_ascii_lowercase();
    let mentions_img = low.contains("image") || low.contains("vision") || low.contains("multimodal");
    let mentions_bad = low.contains("invalid")
        || low.contains("unsupported")
        || low.contains("does not support")
        || low.contains("could not process")
        || low.contains("cannot read")
        || low.contains("bad format")
        || low.contains("too large");
    mentions_img && mentions_bad
}

fn is_image_part(part: &serde_json::Value) -> bool {
    let kind = part.get("type").and_then(serde_json::Value::as_str).unwrap_or("");
    matches!(kind, "image_url" | "image" | "input_image")
}

fn image_part_bytes(part: &serde_json::Value) -> usize {
    part.get("image_url")
        .and_then(|u| u.get("url"))
        .and_then(serde_json::Value::as_str)
        .map(str::len)
        .or_else(|| {
            part.get("source")
                .and_then(|s| s.get("data"))
                .and_then(serde_json::Value::as_str)
                .map(str::len)
        })
        .unwrap_or_else(|| part.to_string().len())
}

fn strip_image_placeholder(note: &str) -> serde_json::Value {
    serde_json::json!({ "type": "text", "text": note })
}

/// Replace all inline image blocks across `messages` (used on HTTP 400 image rejection).
pub fn strip_all_images_in_values(messages: &mut [serde_json::Value]) -> usize {
    let mut stripped = 0usize;
    for msg in messages.iter_mut() {
        if let Some(arr) = msg.get_mut("content").and_then(serde_json::Value::as_array_mut) {
            for part in arr.iter_mut() {
                if is_image_part(part) {
                    *part = strip_image_placeholder("[image omitted after provider rejected it]");
                    stripped += 1;
                }
            }
        }
    }
    stripped
}

/// Strip oldest inline images first until total image payload bytes <= `budget_chars`
/// (HTTP 413 recovery keeping the newest photo).
pub fn emergency_strip_large_images(
    messages: &mut [serde_json::Value],
    budget_chars: usize,
) -> usize {
    let mut locs: Vec<(usize, usize, usize)> = Vec::new();
    let mut total = 0usize;
    for (mi, msg) in messages.iter().enumerate() {
        if let Some(arr) = msg.get("content").and_then(serde_json::Value::as_array) {
            for (pi, part) in arr.iter().enumerate() {
                if is_image_part(part) {
                    let sz = image_part_bytes(part);
                    total = total.saturating_add(sz);
                    locs.push((mi, pi, sz));
                }
            }
        }
    }
    let mut stripped = 0usize;
    for (mi, pi, sz) in locs {
        if total <= budget_chars {
            break;
        }
        if let Some(arr) = messages[mi]
            .get_mut("content")
            .and_then(serde_json::Value::as_array_mut)
        {
            arr[pi] = strip_image_placeholder("[older image omitted to fit request size limit]");
            total = total.saturating_sub(sz);
            stripped += 1;
        }
    }
    stripped
}

/// Decay oldest tool/history images once total image bytes exceed `trigger_bytes`,
/// stopping at `keep_bytes` while always preserving the single newest image.
pub fn decay_old_tool_images(
    messages: &mut [serde_json::Value],
    trigger_bytes: usize,
    keep_bytes: usize,
) -> usize {
    let mut locs: Vec<(usize, usize, usize)> = Vec::new();
    let mut total = 0usize;
    for (mi, msg) in messages.iter().enumerate() {
        if let Some(arr) = msg.get("content").and_then(serde_json::Value::as_array) {
            for (pi, part) in arr.iter().enumerate() {
                if is_image_part(part) {
                    let sz = image_part_bytes(part);
                    total = total.saturating_add(sz);
                    locs.push((mi, pi, sz));
                }
            }
        }
    }
    if total <= trigger_bytes || locs.len() <= 1 {
        return 0;
    }
    let mut stripped = 0usize;
    let last_idx = locs.len() - 1;
    for (idx, (mi, pi, sz)) in locs.into_iter().enumerate() {
        if idx == last_idx || total <= keep_bytes {
            break;
        }
        if let Some(arr) = messages[mi]
            .get_mut("content")
            .and_then(serde_json::Value::as_array_mut)
        {
            arr[pi] = strip_image_placeholder("[older image trimmed to save memory]");
            total = total.saturating_sub(sz);
            stripped += 1;
        }
    }
    stripped
}
