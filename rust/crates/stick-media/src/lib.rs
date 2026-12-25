//! Media, document, vision, receipt, and voice primitives for Stick.
//!
//! Pure safe Rust implementations with no external ZIP/PDF/Office crates so
//! builds stay offline-safe and lean on a 1 core / 2 GB VPS.

#![deny(unsafe_code)]

pub mod asr;
pub mod docanswer;
pub mod docedit;
pub mod docgen;
pub mod docindex;
pub mod docread;
pub mod photo_doc;
pub mod photo_pdf;
pub mod photocache;
pub mod receipt;
pub mod sheetwrite;
pub mod slidewrite;
pub mod translit;
pub mod tts;
pub mod unreadable;
pub mod vision;
pub mod zip_pure;
