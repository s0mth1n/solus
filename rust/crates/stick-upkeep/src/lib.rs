//! Stick daemon upkeep and operational guards ported from `backend/stick/`.
//!
//! Includes `providerenv`, `pricing`, `dirlock`, `diskguard`, `diskfull`,
//! `receipts`, `unitrecord`, `hygiene`, `hygienegate` (with per-file `review`
//! checks), plus small boot-time helpers (`configguard`, `crashnote`, `modes`,
//! `windowcheck`, `contextfiles`). Only `dirlock` contains a tiny `#[cfg(unix)]`
//! FFI block for POSIX `flock`/`fcntl`/`kill`.

pub mod configguard;
pub mod contextfiles;
pub mod crashnote;
pub mod dirlock;
pub mod diskfull;
pub mod diskguard;
pub mod hygiene;
pub mod hygienegate;
pub mod modes;
pub mod pricing;
pub mod providerenv;
pub mod receipts;
pub mod review;
pub mod unitrecord;
pub mod windowcheck;
