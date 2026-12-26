//! Single registration entry point wiring all extended tool modules
//! (`tools_everyday`, `tools_files`, `tools_google`, `tools_money`,
//! `tools_skills`) into `AgentShared` with minimal edits to `lib.rs`.

#![deny(unsafe_code)]

use crate::tools::ApprovalBroker;
use crate::tools_approval::ApprovalNonces;
use crate::tools_everyday::{self, ConfigAccess};
use crate::tools_files;
use crate::tools_google;
use crate::tools_home;
use crate::tools_memory;
use crate::tools_money::{self, ToolRunner};
use crate::tools_skills;
use crate::{AgentShared, WeakAgentOps};
use async_trait::async_trait;
use serde_json::Value;
use std::sync::{Arc, Weak};
use stick_core::{Config, Tool, ToolContext, ToolError, ToolOutput};

struct WeakAgentCfg(Weak<AgentShared>);

impl ConfigAccess for WeakAgentCfg {
    fn get_config(&self) -> Option<Config> {
        let shared = self.0.upgrade()?;
        let g = shared.cfg_snapshot.lock().unwrap_or_else(|e| e.into_inner());
        g.clone()
    }

    fn set_config(&self, cfg: Config) {
        if let Some(shared) = self.0.upgrade() {
            *shared.cfg_snapshot.lock().unwrap_or_else(|e| e.into_inner()) = Some(cfg);
        }
    }
}

struct WeakAgentRunner(Weak<AgentShared>);

#[async_trait]
impl ToolRunner for WeakAgentRunner {
    async fn run_tool(
        &self,
        name: &str,
        args: Value,
        ctx: &ToolContext,
    ) -> Result<ToolOutput, ToolError> {
        let Some(shared) = self.0.upgrade() else {
            return Err(ToolError::Failed("agent is shutting down".to_string()));
        };
        let reg = shared
            .front_tools
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        reg.dispatch(name, args, ctx).await
    }
}

/// Register all ported extended tools onto `front_tools` and `worker_tools`.
/// Safe to call from `Agent::new`, `rebind_ops`, and `with_config`.
/// Never holds more than one mutex lock at a time.
pub(crate) fn register(shared: &Arc<AgentShared>) {
    crate::tools_group::register(shared);
    crate::tools_owner::register(shared);
    crate::tools_code::register(shared);
    crate::tools_browser::register(shared);
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(Arc::new(crate::tools::RepeatCommandTool::new(
            shared.shell_config(),
            Arc::clone(&shared.store),
            Arc::new(crate::WeakAgentOps(Arc::downgrade(shared))),
        )));
    let broker: Arc<dyn ApprovalBroker> = Arc::new(WeakAgentOps(Arc::downgrade(shared)));
    let cfg_access: Arc<dyn ConfigAccess> = Arc::new(WeakAgentCfg(Arc::downgrade(shared)));
    let runner: Arc<dyn ToolRunner> = Arc::new(WeakAgentRunner(Arc::downgrade(shared)));
    let nonces = Arc::new(ApprovalNonces::new());
    let sh_cfg = shared.shell_config();
    let cfg_opt = shared
        .cfg_snapshot
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clone();
    let tz = shared.timezone.clone();
    let data_dir = shared.store.data_dir().to_path_buf();
    tools_skills::seed_bundled(&data_dir);

    let google = tools_google::detect_google(&data_dir, cfg_opt.as_ref());
    let mailbox = tools_google::detect_mailbox(&data_dir, cfg_opt.as_ref());

    // His home devices, only when a hub is configured.
    let home = cfg_opt.as_ref().and_then(|cfg| {
        let token = std::env::var(&cfg.home_token_env).unwrap_or_default();
        let policy = stick_web::netpolicy::Policy::new(cfg.net_allow.iter(), cfg.net_deny.iter()).with_env();
        stick_integrations::home::Hub::new(&cfg.home_base_url, &token, cfg.home_entities.clone(), policy)
    });
    if let Some(hub) = home {
        let tools = tools_home::all(Arc::new(hub), &nonces, &broker);
        for registry in [&shared.front_tools, &shared.worker_tools] {
            let mut registry = registry.lock().unwrap_or_else(|e| e.into_inner());
            for tool in &tools {
                registry.register(Arc::clone(tool));
            }
        }
    }

    // Group 1: Everyday
    let date_math: Arc<dyn Tool> = Arc::new(tools_everyday::DateMathTool::new(
        Arc::clone(&shared.clock),
        tz.clone(),
    ));
    let convert: Arc<dyn Tool> =
        Arc::new(tools_everyday::ConvertTool::new(Arc::clone(&shared.web_runtime)));
    let weather: Arc<dyn Tool> =
        Arc::new(tools_everyday::WeatherTool::new(Arc::clone(&shared.web_runtime)));
    let maps: Arc<dyn Tool> =
        Arc::new(tools_everyday::MapsTool::new(Arc::clone(&shared.web_runtime)));
    let day_view = Arc::new(tools_everyday::DayViewTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        tz.clone(),
        if google.is_connected {
            Some(google.auth.clone())
        } else {
            None
        },
    ));
    let schedule_task: Arc<dyn Tool> = Arc::new(tools_everyday::ScheduleTaskTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        tz.clone(),
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let manage_schedule = Arc::new(tools_everyday::ManageScheduleTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        tz.clone(),
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let set_setting = Arc::new(tools_everyday::SetSettingTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&cfg_access),
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let agent_settings = Arc::new(tools_everyday::AgentSettingsTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&cfg_access),
    ));
    let goal: Arc<dyn Tool> = Arc::new(tools_everyday::GoalTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    let react: Arc<dyn Tool> = Arc::new(tools_everyday::ReactTool::new(Arc::clone(&shared.channel)));

    // Group 2: Files & Documents
    let read_document: Arc<dyn Tool> =
        Arc::new(tools_files::ReadDocumentTool::new(shared.deny_cfg.clone()));
    let search_files: Arc<dyn Tool> =
        Arc::new(tools_files::SearchFilesTool::new(shared.deny_cfg.clone()));
    let documents: Arc<dyn Tool> =
        Arc::new(tools_files::DocumentsTool::new(Arc::clone(&shared.store)));
    let edit_document: Arc<dyn Tool> =
        Arc::new(tools_files::EditDocumentTool::new(shared.deny_cfg.clone()));
    let restore_file: Arc<dyn Tool> = Arc::new(tools_files::RestoreFileTool::new(tz.clone()));
    let send_download: Arc<dyn Tool> = Arc::new(tools_files::SendDownloadTool);

    // Group 4: Money & Plans
    let read_receipt: Arc<dyn Tool> = Arc::new(tools_money::ReadReceiptTool(
        tools_money::ExpenseSheetTool::new(
            Arc::clone(&shared.store),
            Arc::clone(&shared.provider),
            shared.deny_cfg.clone(),
        ),
    ));
    let expense_sheet: Arc<dyn Tool> = Arc::new(tools_money::ExpenseSheetTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.provider),
        shared.deny_cfg.clone(),
    ));
    let expense_total: Arc<dyn Tool> =
        Arc::new(tools_money::ExpenseTotalTool::new(shared.deny_cfg.clone()));
    let receipt_currency: Arc<dyn Tool> = Arc::new(tools_money::ReceiptCurrencyTool::new(
        Arc::clone(&shared.store),
        shared.deny_cfg.clone(),
    ));
    let commitment = Arc::new(tools_money::CommitmentTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        tz.clone(),
    ));
    let constraint = Arc::new(tools_money::ConstraintTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    let plan_update: Arc<dyn Tool> =
        Arc::new(tools_money::PlanUpdateTool::new(Arc::clone(&shared.store)));
    let recipe_save = Arc::new(tools_money::RecipeSaveTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    let recipe_run = Arc::new(tools_money::RecipeRunTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        runner,
    ));
    let recipe_list = Arc::new(tools_money::RecipeListTool::new(Arc::clone(&shared.store)));

    // Group 5: Skills & Code Help
    let skill_read: Arc<dyn Tool> =
        Arc::new(tools_skills::SkillReadTool::new(Arc::clone(&shared.store)));
    let skill_save: Arc<dyn Tool> = Arc::new(tools_skills::SkillSaveTool);
    let skill_manage: Arc<dyn Tool> = Arc::new(tools_skills::SkillManageTool::new(
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let edit_code: Arc<dyn Tool> = Arc::new(tools_skills::EditCodeTool::new(
        sh_cfg.clone(),
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let edit_code_set: Arc<dyn Tool> = Arc::new(tools_skills::EditCodeSetTool::new(
        sh_cfg.clone(),
        Arc::clone(&nonces),
        Some(Arc::clone(&broker)),
    ));
    let verify: Arc<dyn Tool> = Arc::new(tools_skills::VerifyTool::new(
        sh_cfg,
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    let command_history: Arc<dyn Tool> = Arc::new(tools_skills::CommandHistoryTool::new(
        Arc::clone(&shared.store),
        tz.clone(),
    ));

    let todo: Arc<dyn Tool> = Arc::new(crate::tools_todo::TodoTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    shared.front_tools.lock().unwrap_or_else(|e| e.into_inner()).register(todo);
    let update: Arc<dyn Tool> = Arc::new(crate::tools_update::UpdateTool::new(
        crate::tools_update::settings_dir(),
        Some(Arc::clone(&broker)),
    ));
    shared.front_tools.lock().unwrap_or_else(|e| e.into_inner()).register(update);

    // Register on front_tools.
    {
        let mut front = shared.front_tools.lock().unwrap_or_else(|e| e.into_inner());
        front.register(Arc::clone(&date_math));
        front.register(Arc::clone(&convert));
        front.register(Arc::clone(&weather));
        front.register(Arc::clone(&maps));
        front.register(day_view);
        front.register(Arc::clone(&schedule_task));
        front.register(manage_schedule);
        front.register(set_setting);
        front.register(agent_settings);
        front.register(goal);
        front.register(Arc::clone(&react));

        front.register(Arc::clone(&read_document));
        front.register(Arc::clone(&search_files));
        front.register(Arc::clone(&documents));
        front.register(Arc::clone(&edit_document));
        front.register(Arc::clone(&restore_file));
        front.register(Arc::clone(&send_download));

        front.register(Arc::clone(&read_receipt));
        front.register(Arc::clone(&expense_sheet));
        front.register(Arc::clone(&expense_total));
        front.register(Arc::clone(&receipt_currency));
        front.register(commitment);
        front.register(constraint);
        front.register(Arc::clone(&plan_update));
        front.register(recipe_save);
        front.register(recipe_run);
        front.register(recipe_list);

        front.register(Arc::clone(&skill_read));
        front.register(Arc::clone(&skill_save));
        front.register(Arc::clone(&skill_manage));
        front.register(Arc::clone(&edit_code));
        front.register(Arc::clone(&edit_code_set));
        front.register(Arc::clone(&verify));
        front.register(Arc::clone(&command_history));

        // Group 3: Google Workspace (ONLY when connected / client configured)
        if google.has_client {
            front.register(Arc::new(tools_google::GoogleConnectTool::new(
                google.auth.clone(),
            )));
        }
        if google.is_connected {
            let auth = google.auth;
            front.register(Arc::new(tools_google::MailSearchTool::new(auth.clone())));
            front.register(Arc::new(tools_google::MailReadTool::new(auth.clone())));
            front.register(Arc::new(tools_google::MailAttachmentTool::new(auth.clone())));
            front.register(Arc::new(tools_google::MailDraftTool::new(
                auth.clone(),
                shared.deny_cfg.clone(),
            )));
            front.register(Arc::new(tools_google::MailSendTool::new(
                auth.clone(),
                Arc::clone(&shared.store),
                Arc::clone(&shared.clock),
                shared.deny_cfg.clone(),
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
            front.register(Arc::new(tools_google::CalendarListTool::new(
                auth.clone(),
                Arc::clone(&shared.clock),
                tz.clone(),
            )));
            front.register(Arc::new(tools_google::CalendarFreebusyTool::new(
                auth.clone(),
                tz.clone(),
            )));
            front.register(Arc::new(tools_google::CalendarManageTool::new(
                auth.clone(),
                tz,
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
            front.register(Arc::new(tools_google::DriveSearchTool::new(auth.clone())));
            front.register(Arc::new(tools_google::DriveListTool::new(auth.clone())));
            front.register(Arc::new(tools_google::DriveReadTool::new(auth.clone())));
            front.register(Arc::new(tools_google::DriveUploadTool::new(
                auth.clone(),
                shared.deny_cfg.clone(),
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
            front.register(Arc::new(tools_google::DocsReadTool::new(auth.clone())));
            front.register(Arc::new(tools_google::DocsStructureTool::new(auth.clone())));
            front.register(Arc::new(tools_google::DocsCreateTool::new(
                auth.clone(),
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
            front.register(Arc::new(tools_google::SheetReadTool::new(auth.clone())));
            front.register(Arc::new(tools_google::SheetCreateTool::new(
                auth.clone(),
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
            front.register(Arc::new(tools_google::SheetUpdateTool::new(
                auth,
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
        }
        // Group 3: Loopback IMAP/SMTP mailbox (ONLY when configured & loopback)
        if let Some(acct) = mailbox {
            front.register(Arc::new(tools_google::MailboxSearchTool::new(acct.clone())));
            front.register(Arc::new(tools_google::MailboxReadTool::new(acct.clone())));
            front.register(Arc::new(tools_google::MailboxSendTool::new(
                acct,
                Arc::clone(&shared.store),
                Arc::clone(&shared.clock),
                nonces,
                Some(broker),
            )));
        }
    }

    // Register worker-eligible tools on worker_tools.
    {
        let mut worker = shared.worker_tools.lock().unwrap_or_else(|e| e.into_inner());
        worker.register(date_math);
        worker.register(convert);
        worker.register(weather);
        worker.register(maps);
        worker.register(schedule_task);
        worker.register(react);

        worker.register(read_document);
        worker.register(search_files);
        worker.register(documents);
        worker.register(edit_document);
        worker.register(restore_file);
        worker.register(send_download);

        worker.register(read_receipt);
        worker.register(expense_sheet);
        worker.register(expense_total);
        worker.register(receipt_currency);
        worker.register(plan_update);

        worker.register(skill_read);
        worker.register(skill_save);
        worker.register(skill_manage);
        worker.register(edit_code);
        worker.register(edit_code_set);
        worker.register(verify);
        worker.register(command_history);
    }

    tools_memory::register(shared);
    crate::tools_send::register(shared);
    crate::tables::register(shared);
    crate::tools_search::register(shared);
    crate::tools_import::register(shared);
    crate::groupchat::register(shared);
}
