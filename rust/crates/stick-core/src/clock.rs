//! Injectable clock trait for deterministic scheduling, cooldowns, and tests.

use async_trait::async_trait;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[async_trait]
pub trait Clock: Send + Sync {
    fn now_unix(&self) -> f64;

    fn now_unix_secs(&self) -> i64 {
        self.now_unix() as i64
    }

    async fn sleep(&self, duration: Duration);
}

#[derive(Debug, Default, Clone, Copy)]
pub struct SystemClock;

#[async_trait]
impl Clock for SystemClock {
    fn now_unix(&self) -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }

    async fn sleep(&self, duration: Duration) {
        if !duration.is_zero() {
            tokio::time::sleep(duration).await;
        }
    }
}

/// Deterministic clock for unit and integration tests.
/// `sleep()` advances the recorded timestamp immediately instead of blocking.
#[derive(Debug, Clone)]
pub struct FakeClock {
    now: Arc<Mutex<f64>>,
    sleeps: Arc<Mutex<Vec<Duration>>>,
}

impl FakeClock {
    pub fn new(initial_unix: f64) -> Self {
        Self {
            now: Arc::new(Mutex::new(initial_unix)),
            sleeps: Arc::new(Mutex::new(Vec::new())),
        }
    }

    pub fn advance(&self, duration: Duration) {
        let mut g = self.now.lock().unwrap_or_else(|e| e.into_inner());
        *g += duration.as_secs_f64();
    }

    pub fn set(&self, unix: f64) {
        let mut g = self.now.lock().unwrap_or_else(|e| e.into_inner());
        *g = unix;
    }

    pub fn recorded_sleeps(&self) -> Vec<Duration> {
        self.sleeps
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
}

#[async_trait]
impl Clock for FakeClock {
    fn now_unix(&self) -> f64 {
        *self.now.lock().unwrap_or_else(|e| e.into_inner())
    }

    async fn sleep(&self, duration: Duration) {
        self.sleeps
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .push(duration);
        self.advance(duration);
    }
}
