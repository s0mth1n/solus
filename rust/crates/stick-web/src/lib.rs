//! Stick's web features in Rust: the keyless search chain, guarded page
//! reading, the URL policy that fetching obeys, the small world facts
//! (weather wording, unit conversion, date arithmetic), relative-date
//! resolution, and the page-watch rules.
//!
//! The Python source in `backend/stick/` stays the reference. What is ported,
//! what is not, and the test counts are in `NOTES.md`.

#![deny(unsafe_code)]
#![forbid(unsafe_code)]

pub mod dates;
pub mod egress;
pub mod netpolicy;
pub mod pageparse;
pub mod pagewatch;
pub mod rows;
pub mod search;
pub mod webread;
pub mod world;

pub use egress::{
    addr_verdict, plain_url, Egress, EgressRecord, EgressRefused, EgressStats, GetOptions,
    GuardedResponse, Resolver, StaticResolver, SystemResolver,
};
pub use netpolicy::{host_of, Policy};
pub use webread::{Page, ReadOptions};
