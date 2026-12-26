//! The five home tools. Reads answer at once; every change waits for his tap
//! on a card that names the device and the change (`backend/stick/home.py`).

use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_integrations::home::Hub;

use crate::tools::ApprovalBroker;
use crate::tools_approval::ApprovalNonces;

#[derive(Clone, Copy)]
enum Act {
    List,
    State,
    On,
    Off,
    Temperature,
}

struct HomeTool {
    act: Act,
    hub: Arc<Hub>,
    nonces: Arc<ApprovalNonces>,
    broker: Arc<dyn ApprovalBroker>,
}

pub(crate) fn all(hub: Arc<Hub>, nonces: &Arc<ApprovalNonces>, broker: &Arc<dyn ApprovalBroker>) -> Vec<Arc<dyn Tool>> {
    [Act::List, Act::State, Act::On, Act::Off, Act::Temperature]
        .into_iter()
        .map(|act| {
            Arc::new(HomeTool { act, hub: Arc::clone(&hub), nonces: Arc::clone(nonces), broker: Arc::clone(broker) })
                as Arc<dyn Tool>
        })
        .collect()
}

#[async_trait]
impl Tool for HomeTool {
    fn spec(&self) -> ToolSpec {
        let (name, description) = match self.act {
            Act::List => ("home_devices", "List his configured home devices (lights, plugs, sensors, thermostat): the only ones the home tools can reach."),
            Act::State => ("home_state", "Read one of his configured home devices: on/off, temperature, a sensor value. device is its name or entity id."),
            Act::On => ("home_turn_on", "Turn one of his configured home devices on. He is shown an approval card first."),
            Act::Off => ("home_turn_off", "Turn one of his configured home devices off. He is shown an approval card first."),
            Act::Temperature => ("home_set_temperature", "Set his configured thermostat to a temperature. He is shown an approval card first."),
        };
        let parameters = match self.act {
            Act::List => json!({"type": "object", "properties": {}}),
            Act::Temperature => json!({"type": "object", "properties": {"device": {"type": "string"}, "temperature": {"type": "number"}}, "required": ["device", "temperature"]}),
            _ => json!({"type": "object", "properties": {"device": {"type": "string"}}, "required": ["device"]}),
        };
        ToolSpec { name: name.to_string(), description: description.to_string(), parameters }
    }

    fn access_mode(&self) -> AccessMode {
        match self.act {
            Act::List | Act::State => AccessMode::ReadOnly,
            _ => AccessMode::Write,
        }
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let device = args.get("device").and_then(Value::as_str).unwrap_or("");
        let said = |r: Result<String, String>| Ok(r.map_or_else(ToolOutput::err, ToolOutput::ok));
        match self.act {
            Act::List => said(Ok(self.hub.list())),
            Act::State => said(self.hub.state(device).await),
            act => {
                let degrees = match act {
                    Act::Temperature => match args.get("temperature").and_then(Value::as_f64) {
                        Some(t) => Some(t),
                        None => return Ok(ToolOutput::err("error: a temperature is needed. Nothing changed.")),
                    },
                    _ => None,
                };
                let change = match self.hub.change(device, matches!(act, Act::On), degrees) {
                    Ok(change) => change,
                    Err(why) => return Ok(ToolOutput::err(why)),
                };
                let name = self.spec().name;
                let approved = self.nonces.consume_if_valid(&name, &args);
                let (_, clean) = ApprovalNonces::strip_nonce(&args);
                if approved.is_none() {
                    return self
                        .nonces
                        .ask_card(Some(self.broker.as_ref()), ctx, &name, clean, format!("{}?", change.says), change.says.clone())
                        .await;
                }
                said(self.hub.send(&change).await)
            }
        }
    }
}
