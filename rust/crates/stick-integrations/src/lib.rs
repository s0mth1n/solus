//! External service integrations for Stick: headless browser over CDP,
//! Google Workspace (OAuth/Gmail/Calendar/Drive/Docs/Sheets), generic IMAP/SMTP
//! mailbox, and MCP client (stdio + HTTP with egress pinning and config pins).

#![deny(unsafe_code)]

pub mod appapi;
pub mod base64;
pub mod browser;
pub mod filelinks;
pub mod google;
pub mod hook;
pub mod home;
pub mod imap;
pub mod mcp;
pub mod mcp_auth;
pub mod mcpserve;
pub mod otlp;
