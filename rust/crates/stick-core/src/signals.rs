//! Soft-interrupt queue and epoch-guarded interrupt signal.
//!
//! Adapted from jcode-agent-runtime (MIT, see docs/PROVENANCE.md): explicit
//! `enable()` registration before checking the atomic flag prevents lost
//! wakeups, and `reset_if_epoch()` ensures a stale reset never erases a newer
//! cancel fire.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use tokio::sync::Notify;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SoftInterruptSource {
    User,
    System,
    BackgroundTask,
    ChildEnd,
    Stop,
}

#[derive(Debug, Clone)]
pub struct SoftInterruptMessage {
    pub content: String,
    /// When true, remaining tools in the current batch may be skipped at point C
    /// (after writing stub tool_results for them).
    pub urgent: bool,
    pub source: SoftInterruptSource,
    pub client_id: Option<String>,
}

pub type SoftInterruptQueue = Arc<Mutex<Vec<SoftInterruptMessage>>>;

pub fn new_soft_interrupt_queue() -> SoftInterruptQueue {
    Arc::new(Mutex::new(Vec::new()))
}

#[derive(Clone)]
pub struct InterruptSignal {
    flag: Arc<AtomicBool>,
    epoch: Arc<AtomicU64>,
    notify: Arc<Notify>,
}

impl InterruptSignal {
    pub fn new() -> Self {
        Self {
            flag: Arc::new(AtomicBool::new(false)),
            epoch: Arc::new(AtomicU64::new(0)),
            notify: Arc::new(Notify::new()),
        }
    }

    pub fn fire(&self) {
        self.epoch.fetch_add(1, Ordering::SeqCst);
        self.flag.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    pub fn is_set(&self) -> bool {
        self.flag.load(Ordering::SeqCst)
    }

    pub fn reset(&self) {
        self.flag.store(false, Ordering::SeqCst);
    }

    pub fn epoch(&self) -> u64 {
        self.epoch.load(Ordering::SeqCst)
    }

    /// Clear the flag only if no newer `fire()` raced after `epoch` was captured.
    pub fn reset_if_epoch(&self, epoch: u64) -> bool {
        if self.epoch.load(Ordering::SeqCst) != epoch {
            return false;
        }
        self.flag.store(false, Ordering::SeqCst);
        if self.epoch.load(Ordering::SeqCst) != epoch {
            self.flag.store(true, Ordering::SeqCst);
            self.notify.notify_waiters();
            return false;
        }
        true
    }

    pub async fn notified(&self) {
        let mut notified = std::pin::pin!(self.notify.notified());
        notified.as_mut().enable();
        if self.is_set() {
            return;
        }
        notified.await;
    }

    pub fn same_instance(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.flag, &other.flag)
    }
}

impl Default for InterruptSignal {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[tokio::test]
    async fn notified_returns_immediately_when_already_fired() {
        let sig = InterruptSignal::new();
        sig.fire();
        tokio::time::timeout(Duration::from_millis(100), sig.notified())
            .await
            .expect("pre-fired signal must resolve immediately");
    }

    #[test]
    fn reset_if_epoch_preserves_newer_fire() {
        let sig = InterruptSignal::new();
        sig.fire();
        let e1 = sig.epoch();
        sig.fire();
        assert!(!sig.reset_if_epoch(e1));
        assert!(sig.is_set());
        let e2 = sig.epoch();
        assert!(sig.reset_if_epoch(e2));
        assert!(!sig.is_set());
    }

    #[tokio::test]
    async fn fire_does_not_lose_wakeup() {
        for _ in 0..500 {
            let sig = InterruptSignal::new();
            let waiter = {
                let s = sig.clone();
                tokio::spawn(async move { s.notified().await })
            };
            sig.fire();
            tokio::time::timeout(Duration::from_secs(1), waiter)
                .await
                .expect("waiter must wake")
                .expect("task ok");
        }
    }
}
