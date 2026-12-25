//! A parse-tree gate over one shell command, feeding `risk::classify_shell`.
//!
//! Shape ported from OpenHands' software-agent-sdk and the known-safe list from
//! OpenAI Codex; see `docs/PROVENANCE.md` and `NOTICE`.
//!
//! `raise_tier` is the entry point `risk.rs` calls: it may raise a tier, and
//! only lowers one when `allow_downgrade` is explicitly true.

pub mod allowlist;
pub mod ast_view;
pub mod policy;
pub mod rails;
pub mod resolve;
pub mod substitute;
pub mod tiers;

pub use policy::{classify, Config, BLIND_SPOTS, MAX_SCRIPT_DEPTH};
pub use rails::{Context, Decision, ALLOW, ASK, RAIL_ORDER, REFUSE};
pub use tiers::{
    decide, explain, raise_tier, raise_tier_opts, tier_for, BLOCK_RULES, CONSENT_RULES,
};
