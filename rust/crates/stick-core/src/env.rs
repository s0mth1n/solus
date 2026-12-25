//! Environment lookup and `SOLUS_* -> STICK_*` legacy variable carry-over.

use std::collections::BTreeMap;

/// Abstraction over environment reads so config loading stays testable without
/// mutating process-global env vars in parallel tests.
pub trait EnvSource: Send + Sync {
    fn get(&self, key: &str) -> Option<String>;
}

#[derive(Debug, Default, Clone, Copy)]
pub struct OsEnv;

impl EnvSource for OsEnv {
    fn get(&self, key: &str) -> Option<String> {
        std::env::var(key).ok()
    }
}

#[derive(Debug, Default, Clone)]
pub struct MapEnv(pub BTreeMap<String, String>);

impl MapEnv {
    pub fn from_pairs<K: Into<String>, V: Into<String>>(
        pairs: impl IntoIterator<Item = (K, V)>,
    ) -> Self {
        Self(
            pairs
                .into_iter()
                .map(|(k, v)| (k.into(), v.into()))
                .collect(),
        )
    }
}

impl EnvSource for MapEnv {
    fn get(&self, key: &str) -> Option<String> {
        self.0.get(key).cloned()
    }
}

/// Move every `SOLUS_*` variable to `STICK_*` (the new name wins if already set),
/// and remove the old name so child processes do not inherit it under the old prefix.
/// Returns the names newly populated. Call only at single-threaded process startup.
pub fn carry_old_env() -> Vec<String> {
    let old_keys: Vec<(String, String)> = std::env::vars()
        .filter(|(k, _)| k.starts_with("SOLUS_"))
        .collect();
    let mut moved = Vec::new();
    for (old, val) in old_keys {
        let new = format!("STICK_{}", &old["SOLUS_".len()..]);
        if std::env::var_os(&new).is_none() {
            std::env::set_var(&new, val);
            moved.push(new);
        }
        std::env::remove_var(&old);
    }
    moved
}

/// Carry over legacy `SOLUS_*` keys inside an in-memory map (testable helper).
pub fn carry_old_env_map(map: &mut BTreeMap<String, String>) -> Vec<String> {
    let old_keys: Vec<(String, String)> = map
        .iter()
        .filter(|(k, _)| k.starts_with("SOLUS_"))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    let mut moved = Vec::new();
    for (old, val) in old_keys {
        let new = format!("STICK_{}", &old["SOLUS_".len()..]);
        if !map.contains_key(&new) {
            map.insert(new.clone(), val);
            moved.push(new);
        }
        map.remove(&old);
    }
    moved
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn carries_solus_vars_without_clobbering_stick() {
        let mut m = BTreeMap::new();
        m.insert("SOLUS_TG_TOKEN".into(), "old-tok".into());
        m.insert("SOLUS_FOO".into(), "old-foo".into());
        m.insert("STICK_FOO".into(), "new-foo".into());
        let moved = carry_old_env_map(&mut m);
        assert_eq!(moved, vec!["STICK_TG_TOKEN"]);
        assert_eq!(m.get("STICK_TG_TOKEN").map(String::as_str), Some("old-tok"));
        assert_eq!(m.get("STICK_FOO").map(String::as_str), Some("new-foo"));
        assert!(!m.contains_key("SOLUS_TG_TOKEN"));
        assert!(!m.contains_key("SOLUS_FOO"));
    }
}
