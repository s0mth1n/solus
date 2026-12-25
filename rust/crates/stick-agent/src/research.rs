//! Research presentation and single-source/figure claim checking mirroring
//! `backend/stick/research.py` (VISION V47).
//!
//! Presents what was actually read, ONE pick, why, and the quoted source URLs —
//! never an unfiltered dump of every search hit.

use crate::figures;
use std::collections::HashSet;

#[derive(Debug, Clone)]
pub struct ResearchSource {
    pub sid: String,
    pub url: String,
    pub title: String,
    pub ok: bool,
    pub reason: String,
}

#[derive(Debug, Clone)]
pub struct ResearchExcerpt {
    pub sid: String,
    pub url: String,
    pub text: String,
}

#[derive(Debug, Clone, Default)]
pub struct ResearchBrief {
    pub question: String,
    pub sources: Vec<ResearchSource>,
    pub excerpts: Vec<ResearchExcerpt>,
    pub pick: Option<String>,
    pub why: Option<String>,
}

impl ResearchBrief {
    pub fn read_sources(&self) -> Vec<&ResearchSource> {
        self.sources.iter().filter(|s| s.ok).collect()
    }

    pub fn failed_sources(&self) -> Vec<&ResearchSource> {
        self.sources.iter().filter(|s| !s.ok).collect()
    }

    pub fn used_urls(&self) -> Vec<String> {
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        for e in &self.excerpts {
            if seen.insert(e.url.clone()) {
                out.push(e.url.clone());
            }
        }
        out
    }
}

/// Render research output strictly per VISION V47:
/// what was actually read, one pick, why, and the quoted source URLs.
pub fn format_research_answer(brief: &ResearchBrief) -> String {
    let read = brief.read_sources();
    if read.is_empty() {
        let mut lines = vec!["Nothing was read: no page gave usable text.".to_string()];
        for f in brief.failed_sources() {
            let reason = if f.reason.is_empty() {
                "nothing usable"
            } else {
                &f.reason
            };
            lines.push(format!("Could not read {}: {reason}.", f.url));
        }
        return lines.join("\n");
    }

    let mut out = Vec::new();
    let names: Vec<String> = read
        .iter()
        .map(|s| {
            if s.title.is_empty() {
                s.url.clone()
            } else {
                s.title.clone()
            }
        })
        .collect();
    out.push(format!("What I read ({}): {}.", read.len(), names.join("; ")));

    if let Some(ref pick) = brief.pick {
        out.push(format!("Pick: {pick}."));
    }
    if let Some(ref why) = brief.why {
        out.push(format!("Why: {why}."));
    }
    let failed = brief.failed_sources();
    if !failed.is_empty() {
        let notes: Vec<String> = failed
            .iter()
            .map(|f| {
                let r = if f.reason.is_empty() {
                    "unusable"
                } else {
                    &f.reason
                };
                format!("{} ({r})", f.url)
            })
            .collect();
        out.push(format!("Could not read: {}.", notes.join(", ")));
    }
    let urls = brief.used_urls();
    if !urls.is_empty() {
        out.push("Sources:".to_string());
        for u in urls {
            out.push(format!("- {u}"));
        }
    }
    out.join("\n")
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroundedClaim {
    pub claim: String,
    pub sids: Vec<String>,
    pub single: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RefusedClaim {
    pub claim: String,
    pub why: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ClaimCheckResult {
    pub grounded: Vec<GroundedClaim>,
    pub refused: Vec<RefusedClaim>,
}

const STOP: &[&str] = &[
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "with", "is", "are", "was",
    "were", "be", "that", "this", "it", "its", "by", "from", "as",
];

fn content_words(text: &str) -> HashSet<String> {
    let mut out = HashSet::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_alphabetic() {
            for lc in ch.to_lowercase() {
                cur.push(lc);
            }
        } else if !cur.is_empty() {
            if cur.chars().count() >= 2 && !STOP.contains(&cur.as_str()) {
                out.insert(std::mem::take(&mut cur));
            } else {
                cur.clear();
            }
        }
    }
    if cur.chars().count() >= 2 && !STOP.contains(&cur.as_str()) {
        out.insert(cur);
    }
    out
}

/// Check each claim against excerpts actually read, comparing figures by value
/// and unit (`figures.rs`). Claims carried by only one page are flagged
/// `single = true`; mismatched figures are refused with both figures named.
pub fn check_research_claims(brief: &ResearchBrief, claims: &[&str]) -> ClaimCheckResult {
    let unit_words = figures::unit_word_set();
    let ex_figs: Vec<Vec<figures::Figure>> = brief
        .excerpts
        .iter()
        .map(|e| figures::figures(&e.text))
        .collect();
    let ex_words: Vec<HashSet<String>> = brief
        .excerpts
        .iter()
        .map(|e| content_words(&e.text))
        .collect();
    let mut result = ClaimCheckResult::default();

    for raw_claim in claims {
        let claim = raw_claim.split_whitespace().collect::<Vec<_>>().join(" ");
        if claim.is_empty() {
            continue;
        }
        let mine = figures::figures(&claim);
        let mut want = content_words(&claim);
        for f in &mine {
            for uw in content_words(&f.text) {
                if unit_words.contains(uw.as_str()) {
                    want.remove(&uw);
                }
            }
        }
        if want.is_empty() && mine.is_empty() {
            result.refused.push(RefusedClaim {
                claim,
                why: "no words or figures to check against the pages read".to_string(),
            });
            continue;
        }

        let mut hit_sids = Vec::new();
        let mut hit_idxs = Vec::new();
        for (idx, ex) in brief.excerpts.iter().enumerate() {
            let matched = if !want.is_empty() {
                want.is_subset(&ex_words[idx])
            } else {
                mine.iter()
                    .all(|f| ex_figs[idx].iter().any(|g| figures::same(f, g)))
            };
            if matched {
                hit_idxs.push(idx);
                if !hit_sids.contains(&ex.sid) {
                    hit_sids.push(ex.sid.clone());
                }
            }
        }

        if hit_sids.is_empty() {
            result.refused.push(RefusedClaim {
                claim,
                why: "none of the pages read supports that claim".to_string(),
            });
            continue;
        }

        let owned_pool: Vec<figures::Figure> = hit_idxs
            .iter()
            .flat_map(|&idx| ex_figs[idx].iter().cloned())
            .collect();
        let bad: Vec<&figures::Figure> = mine
            .iter()
            .filter(|f| !owned_pool.iter().any(|g| figures::same(f, g)))
            .collect();
        if !bad.is_empty() {
            let where_s = hit_sids.join(", ");
            let why = match figures::nearest(bad[0], &owned_pool) {
                Some(near) => format!(
                    "the claim states {}, but the page cited ({where_s}) says {}",
                    bad[0].text, near.text
                ),
                None => format!(
                    "the claim states {}, and the page cited ({where_s}) states no figure of that kind",
                    bad[0].text
                ),
            };
            result.refused.push(RefusedClaim { claim, why });
            continue;
        }

        result.grounded.push(GroundedClaim {
            claim,
            single: hit_sids.len() == 1,
            sids: hit_sids,
        });
    }

    result
}
