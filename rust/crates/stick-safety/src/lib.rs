//! Safety primitives ported from the Python Stick backend.
//!
//! `redact` and `secrets` were ported first; Phase 4 declares and finishes
//! `effect`, `risk`, `shellgate`, the shell projection helpers, and the
//! policy/consent/egress/display/audit modules beside them.

pub mod approvals;
pub mod audit;
pub mod carddisplay;
pub mod consent;
pub mod crypto;
pub mod deny;
pub mod effect;
pub mod egress;
pub mod explain;
pub mod leakguard;
pub mod mcpshape;
pub mod netpolicy;
pub mod pathutil;
pub mod phone;
pub mod privatefs;
pub mod protect;
pub mod redact;
pub mod risk;
pub mod safegit;
pub mod secondfactor;
pub mod secretpaths;
pub mod secrets;
pub mod shellgate;
pub mod shellheredoc;
pub mod shelllex;
pub mod shellmask;
pub mod shellresolve;
pub mod shellshape;
pub mod shlexutil;
pub mod tooltokens;
pub mod untrusted;
pub mod vaultgate;
pub mod fernet;
pub mod visible;
