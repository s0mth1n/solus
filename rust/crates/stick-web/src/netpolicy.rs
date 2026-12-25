//! Domain allow/deny policy for everything the agent fetches or opens.
//!
//! Ported from `backend/stick/netpolicy.py`. Deny wins. If an allow list
//! exists, only matching hosts pass. A rule matches the host itself and every
//! subdomain (`example.com` covers `www.example.com`). Rules come from the
//! config (`net.allow` / `net.deny`) and the `STICK_NET_ALLOW` /
//! `STICK_NET_DENY` environment lists.

/// How the policy is configured, as normalised rules.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Policy {
    allow: Vec<String>,
    deny: Vec<String>,
}

fn norm_rule(rule: &str) -> String {
    rule.trim()
        .trim_start_matches(|c| c == '*' || c == '.')
        .trim_end_matches('.')
        .to_lowercase()
}

fn norm_rules<I, S>(rules: I) -> Vec<String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    rules
        .into_iter()
        .filter_map(|r| {
            let n = norm_rule(r.as_ref());
            if n.is_empty() {
                None
            } else {
                Some(n)
            }
        })
        .collect()
}

fn matches(host: &str, rules: &[String]) -> bool {
    let h = host.trim_end_matches('.');
    rules
        .iter()
        .any(|r| h == r.as_str() || h.ends_with(&format!(".{r}")))
}

/// The host of a URL, lowercased and without its trailing dot.
///
/// This follows Python's `urllib.parse.urlsplit(...).hostname`: a URL with no
/// scheme has no host, a scheme-relative URL (`//host/path`) does have one,
/// userinfo and the port are dropped, and an IPv6 literal in brackets is
/// returned without them.
pub fn host_of(url: &str) -> String {
    let u = url.trim();
    let after = if let Some(rest) = u.strip_prefix("//") {
        rest
    } else {
        let Some(idx) = u.find("://") else {
            return String::new();
        };
        &u[idx + 3..]
    };
    let end = after
        .find(|c| c == '/' || c == '?' || c == '#')
        .unwrap_or(after.len());
    let authority = &after[..end];
    let host_port = match authority.rfind('@') {
        Some(at) => &authority[at + 1..],
        None => authority,
    };
    let host = if let Some(rest) = host_port.strip_prefix('[') {
        match rest.find(']') {
            Some(close) => &rest[..close],
            None => rest,
        }
    } else {
        match host_port.find(':') {
            Some(colon) => &host_port[..colon],
            None => host_port,
        }
    };
    host.to_lowercase().trim_end_matches('.').to_string()
}

impl Policy {
    /// A policy from the config lists alone.
    pub fn new<I, S, J, T>(allow: I, deny: J) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
        J: IntoIterator<Item = T>,
        T: AsRef<str>,
    {
        Self {
            allow: norm_rules(allow),
            deny: norm_rules(deny),
        }
    }

    /// The same policy with `STICK_NET_ALLOW` / `STICK_NET_DENY` added.
    pub fn with_env(mut self) -> Self {
        if let Ok(v) = std::env::var("STICK_NET_ALLOW") {
            self.allow.extend(norm_rules(v.split(',')));
        }
        if let Ok(v) = std::env::var("STICK_NET_DENY") {
            self.deny.extend(norm_rules(v.split(',')));
        }
        self
    }

    /// A policy from the environment lists alone.
    pub fn from_env() -> Self {
        Self::default().with_env()
    }

    /// Replace the rules, as `netpolicy.configure` does.
    pub fn configure<I, S, J, T>(&mut self, allow: I, deny: J)
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
        J: IntoIterator<Item = T>,
        T: AsRef<str>,
    {
        *self = Self::new(allow, deny);
    }

    pub fn allow(&self) -> &[String] {
        &self.allow
    }

    pub fn deny(&self) -> &[String] {
        &self.deny
    }

    /// `""` when the URL may be used, else a short plain reason.
    pub fn blocked(&self, url: &str) -> String {
        let host = host_of(url);
        if host.is_empty() {
            return String::new();
        }
        if matches(&host, &self.deny) {
            return format!("{host} is on the blocked list");
        }
        if !self.allow.is_empty() && !matches(&host, &self.allow) {
            return format!("{host} is not on the allowed list");
        }
        String::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deny_wins_and_covers_subdomains() {
        let p = Policy::new(["example.com"], ["bad.example.com"]);
        assert_eq!(p.blocked("https://www.example.com/x"), "");
        assert!(p.blocked("https://bad.example.com/").contains("blocked"));
        assert!(p.blocked("https://other.org/").contains("not on the allowed"));
    }

    #[test]
    fn an_empty_allow_list_lets_everything_else_through() {
        let p = Policy::new(Vec::<String>::new(), ["ads.net"]);
        assert!(!p.blocked("https://cdn.ads.net/a").is_empty());
        assert_eq!(p.blocked("https://fine.org/"), "");
    }

    #[test]
    fn rules_are_normalised() {
        let p = Policy::new(["*.Example.COM."], [" Ads.NET "]);
        assert_eq!(p.allow(), ["example.com"]);
        assert_eq!(p.deny(), ["ads.net"]);
        assert!(!p.blocked("http://deep.sub.example.com/").contains("allowed"));
        assert!(!p.blocked("https://www.ads.net/").is_empty());
    }

    #[test]
    fn a_url_with_no_scheme_has_no_host() {
        assert_eq!(host_of("example.com/x"), "");
        // Python's urlsplit reads a scheme-relative URL's authority.
        assert_eq!(host_of("//Example.com/x"), "example.com");
        assert_eq!(host_of("///x"), "");
        assert_eq!(host_of("https://user:pw@Shop.Example.:8443/a?b#c"),
                   "shop.example");
        assert_eq!(host_of("http://[::1]:8080/x"), "::1");
        assert_eq!(host_of("  https://x.test/path  "), "x.test");
        assert_eq!(Policy::new(Vec::<String>::new(), Vec::<String>::new())
                       .blocked("example.com/x"), "");
    }

    #[test]
    fn env_lists_are_read() {
        // The variables are per-process; this test owns them for its length.
        std::env::set_var("STICK_NET_DENY", "envdeny.test, other.test");
        let p = Policy::from_env();
        assert!(!p.blocked("https://envdeny.test/").is_empty());
        std::env::remove_var("STICK_NET_DENY");
    }
}
