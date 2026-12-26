//! "Update yourself": he asks in plain words, taps the card, and a root-owned
//! service installed beside Stick does the upgrade. Stick itself only leaves a
//! request file; it cannot write its own program.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{buildinfo, AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::redact;

use crate::tools::ApprovalBroker;
use crate::tools_approval::{is_worker_ctx, str_arg, ApprovalNonces};

const REQUEST: &str = "update.request";
const RESULT: &str = "update.result";
const BEFORE: &str = "update.before";
/// The service starts within seconds of the request appearing.
const UNANSWERED_SECS: f64 = 120.0;

/// Where the installer left the settings of the update service.
pub(crate) fn settings_dir() -> PathBuf {
    std::env::var_os("STICK_ETC")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/etc/stick"))
}

/// The source folder the update service builds from, when it is installed.
fn source(etc: &Path) -> Option<String> {
    fs::read_to_string(etc.join("update.conf"))
        .ok()?
        .lines()
        .find_map(|l| l.strip_prefix("SOURCE="))
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn running() -> String {
    format!("{} ({})", buildinfo::version(), buildinfo::sha())
}

const BY_HAND: &str = "I cannot update this install from the chat. On the server, in the source folder: \
`git pull` and then `sudo bash deploy/install-rust.sh --upgrade`.";

pub(crate) struct UpdateTool {
    etc: PathBuf,
    nonces: ApprovalNonces,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl UpdateTool {
    pub(crate) fn new(etc: PathBuf, broker: Option<Arc<dyn ApprovalBroker>>) -> Self {
        Self {
            etc,
            nonces: ApprovalNonces::new(),
            broker,
        }
    }
}

#[async_trait]
impl Tool for UpdateTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "update_self".to_string(),
            description: "Your own version and updating yourself. action 'check' says what is running and whether you can update from here; 'now' is for when he asks you to update: it shows him a card and updates only if he taps yes.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"action": {"type": "string", "enum": ["check", "now"]}},
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved = self.nonces.consume_if_valid("update_self", &args);
        let (_, clean) = ApprovalNonces::strip_nonce(&args);
        if is_worker_ctx(ctx) || ctx.role_restricted || ctx.chat_id < 0 {
            return Ok(ToolOutput::err(
                "refused: updating is his to ask for, from his own chat.",
            ));
        }
        let from = source(&self.etc);
        match str_arg(&clean, "action") {
            "check" => Ok(ToolOutput::ok(match from {
                Some(dir) => format!(
                    "Running {}. I can update from the source in {dir}; ask me to and I will show the card first.",
                    running()
                ),
                None => format!("Running {}. {BY_HAND}", running()),
            })),
            "now" => {
                let Some(dir) = from else {
                    return Ok(ToolOutput::err(BY_HAND));
                };
                let command = format!(
                    "git -C {dir} pull --ff-only && bash {dir}/deploy/install-rust.sh --upgrade"
                );
                if approved.is_none() {
                    let summary = format!(
                        "Update myself from the source in {dir} and restart. Running now: {}. The program running now is kept for rollback.",
                        running()
                    );
                    return self
                        .nonces
                        .ask_card(
                            self.broker.as_deref(),
                            ctx,
                            "update_self",
                            clean,
                            summary,
                            command,
                        )
                        .await;
                }
                let write = |name: &str, body: String| {
                    fs::write(ctx.data_dir.join(name), body)
                        .map_err(|e| ToolError::Failed(format!("could not ask for the update: {e}")))
                };
                let _ = fs::remove_file(ctx.data_dir.join(RESULT));
                write(BEFORE, running())?;
                write(REQUEST, format!("{}\n", unix_now()))?;
                Ok(ToolOutput::ok(
                    "Updating now. I will restart, and tell you which version I am on when it is done.",
                ))
            }
            _ => Ok(ToolOutput::err("action is 'check' or 'now'")),
        }
    }
}

fn unix_now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// What he should hear about an update he asked for, once there is something
/// to say. Says it once.
pub(crate) fn outcome(data_dir: &Path, now: f64) -> Option<String> {
    let result = data_dir.join(RESULT);
    let request = data_dir.join(REQUEST);
    let before_file = data_dir.join(BEFORE);
    let Ok(said) = fs::read_to_string(&result) else {
        let asked: f64 = fs::read_to_string(&request).ok()?.trim().parse().ok()?;
        if now - asked < UNANSWERED_SECS {
            return None;
        }
        fs::remove_file(&request).ok()?;
        let _ = fs::remove_file(&before_file);
        return Some(format!(
            "Nothing picked up the update, so nothing changed: the update service is not running on the server. I am on {}.",
            running()
        ));
    };
    let (first, rest) = said.split_once('\n').unwrap_or((said.as_str(), ""));
    // The script writes the first line last of all; wait for a whole answer.
    if first != "ok" && first != "failed" {
        return None;
    }
    fs::remove_file(&result).ok()?;
    let before = fs::read_to_string(&before_file).unwrap_or_default();
    let _ = fs::remove_file(&before_file);
    let now_on = running();
    Some(if first == "ok" && before.trim() != now_on {
        format!("Updated. I am now on {now_on}, from {}.", before.trim())
    } else if first == "ok" {
        format!("The update ran, and I am still on {now_on}: there was nothing newer.")
    } else {
        let tail: String = redact::redact(rest.trim()).chars().take(700).collect();
        format!("The update did not finish, and I am still on {now_on}. The end of what it said:\n{tail}")
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct NoCard;

    #[async_trait]
    impl ApprovalBroker for NoCard {
        async fn ask_approval(&self, req: crate::tools::ApprovalRequest) -> Result<String, String> {
            Ok(format!("CARD {} {}", req.summary, req.command))
        }
    }

    fn dir(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("stick-up-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[tokio::test]
    async fn nothing_is_asked_of_the_server_until_the_card_is_tapped() {
        let d = dir("card");
        let ctx = ToolContext::front(d.clone(), 7, None, None);
        let tool = UpdateTool::new(d.clone(), Some(Arc::new(NoCard)));

        let by_hand = tool.call(json!({"action": "now"}), &ctx).await.unwrap();
        assert!(by_hand.text.contains("cannot update"), "{}", by_hand.text);

        fs::write(d.join("update.conf"), "SOURCE=/root/stick\n").unwrap();
        let card = tool.call(json!({"action": "now"}), &ctx).await.unwrap();
        assert!(card.text.starts_with("CARD") && card.text.contains("/root/stick"));
        assert!(!d.join(REQUEST).exists());

        let made_up = json!({"action": "now", "__stick_approved_nonce": "abc"});
        tool.call(made_up, &ctx).await.unwrap();
        assert!(!d.join(REQUEST).exists(), "a token the model made up was taken");

        let mut group = ctx.clone();
        group.chat_id = -100;
        let refused = tool.call(json!({"action": "now"}), &group).await.unwrap();
        assert!(refused.text.contains("refused"));
        let _ = fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn a_link_cannot_carry_a_file_tool_to_the_request() {
        use crate::tools::confine_to_work_dir;
        let d = dir("link");
        let work = d.join("jobs/1");
        fs::create_dir_all(&work).unwrap();
        fs::write(d.join("secrets.txt"), "his").unwrap();
        std::os::unix::fs::symlink(d.join(REQUEST), work.join("ask")).unwrap();
        std::os::unix::fs::symlink(d.join("secrets.txt"), work.join("peek")).unwrap();
        std::os::unix::fs::symlink(&d, work.join("up")).unwrap();
        for raw in ["ask", "peek", "up/update.request", "up/new/file"] {
            assert!(confine_to_work_dir(&work, raw).is_err(), "{raw}");
            let absolute = work.join(raw).to_string_lossy().into_owned();
            assert!(confine_to_work_dir(&work, &absolute).is_err(), "{absolute}");
        }
        assert!(confine_to_work_dir(&work, "plain/new.txt").is_ok());

        // inside the data folder, the front turn may still not name it
        let ctx = ToolContext::front(d.clone(), 7, None, None);
        fs::create_dir_all(d.join("out")).unwrap();
        std::os::unix::fs::symlink(d.join(REQUEST), d.join("out/ask")).unwrap();
        fs::write(d.join(REQUEST), "1").unwrap();
        for raw in [REQUEST, "out/ask"] {
            let got = crate::tools_files::resolve_tool_path(raw, &ctx, None, true);
            assert!(got.is_err(), "{raw}: {got:?}");
        }
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn the_outcome_is_told_once() {
        let d = dir("outcome");
        assert_eq!(outcome(&d, 1000.0), None);

        fs::write(d.join(REQUEST), "1000\n").unwrap();
        assert_eq!(outcome(&d, 1060.0), None);
        assert!(outcome(&d, 1200.0).unwrap().contains("Nothing picked up"));
        assert_eq!(outcome(&d, 1300.0), None);

        fs::write(d.join(BEFORE), "0.1.0 (old)").unwrap();
        fs::write(d.join(RESULT), "ok\n").unwrap();
        assert!(outcome(&d, 0.0).unwrap().starts_with("Updated."));
        assert_eq!(outcome(&d, 0.0), None);

        fs::write(d.join(BEFORE), running()).unwrap();
        fs::write(d.join(RESULT), "ok\n").unwrap();
        assert!(outcome(&d, 0.0).unwrap().contains("nothing newer"));

        fs::write(d.join(RESULT), "failed\nerror: could not compile\n").unwrap();
        let said = outcome(&d, 0.0).unwrap();
        assert!(said.contains("did not finish") && said.contains("could not compile"));
        let _ = fs::remove_dir_all(&d);
    }
}
