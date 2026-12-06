//! An explore map's workers (src/adhocdocs/worker.py, docs/WORKERS.md):
//! host processes the user starts by clicking on a map, each doing one small
//! job for one room (Claude Haiku looking for the documents that mention a
//! person). The viewer starts them with the host tool (`adhoc worker`),
//! passes their progress (JSON lines on stdout) to the pane showing the map,
//! and stops them when the user asks.
//!
//! One job per room and task at a time, and at most `MAX` at once. The job
//! itself records its state in the map, so Claude sees it too.

use std::collections::HashMap;
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};
use tao::event_loop::EventLoopProxy;

use crate::UserEvent;

pub const MAX: usize = 3;
const TASKS: &[&str] = &["mentions", "related", "bears", "near"];

/// key ("map/room/task") -> the worker's process ID
#[derive(Clone, Default)]
pub struct Workers(Arc<Mutex<HashMap<String, u32>>>);

fn arg(v: &Value, k: &str) -> Option<String> {
    // names from the map: no leading '-', so none is read as an option
    v[k].as_str().filter(|s| !s.is_empty() && !s.starts_with('-') && s.len() < 300).map(String::from)
}

impl Workers {
    /// Start a job, or say it's running already. `req`: {pane, task, map, room, path: [titles]}.
    pub fn start(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        let (Some(pane), Some(task), Some(map), Some(room)) = (arg(req, "pane"), arg(req, "task"), arg(req, "map"), arg(req, "room"))
        else { return json!({"error": "a worker needs a pane, task, map and room"}) };
        if !TASKS.contains(&task.as_str()) {
            return json!({"error": format!("no worker task {}", task)});
        }
        // near: the day on the room's timeline (YYYY-MM-DD), and the last of a range
        let day = |k: &str| arg(req, k).filter(|s| s.len() == 10 && s.chars().all(|c| c.is_ascii_digit() || c == '-'));
        let (date, until) = (day("date"), day("until"));
        if (task == "near") != date.is_some() {
            return json!({"error": "a date is for the near task, and it needs one"});
        }
        let dates: Vec<String> = date.iter().map(|d| vec!["--date".to_string(), d.clone()])
            .chain(until.iter().map(|u| vec!["--until".to_string(), u.clone()])).flatten().collect();
        let key = format!("{}/{}/{}", map, room, task);
        let mut running = self.0.lock().unwrap();
        if running.contains_key(&key) {
            return json!({"running": key});
        }
        if running.len() >= MAX {
            return json!({"error": format!("{} workers are at work already: wait for one to finish", MAX)});
        }
        let parts = crate::matter::command_parts(cmd.unwrap_or("adhoc"));
        let Some((prog, rest)) = parts.split_first() else { return json!({"error": "no adhoc command"}) };
        let path: Vec<String> = req["path"].as_array().into_iter().flatten()
            .filter_map(|x| x.as_str()).map(|s| s.chars().take(200).collect()).take(10).collect();
        let mut command = Command::new(prog);
        // the worker redraws the map through this viewer's socket, which isn't the matter's default
        // when the viewer was given one (--socket: `adhoc open` puts it in the session's run dir)
        if let Some(s) = crate::SOCKET.get() {
            command.env("ADHOC_VIEW_SOCKET", s);
        }
        let child = command
            .args(rest)
            .args(["--matter", &root.to_string_lossy(), "worker", &task, &map, &room])
            .args(&dates)
            .arg("--path")
            .args(&path)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn();
        let mut child = match child {
            Ok(c) => c,
            Err(e) => return json!({"error": format!("can't run {}: {}", prog, e)}),
        };
        running.insert(key.clone(), child.id());
        drop(running);
        let (stdout, mut stderr) = (child.stdout.take().unwrap(), child.stderr.take().unwrap());
        let me = self.clone();
        let k = key.clone();
        std::thread::spawn(move || {
            let mut err = String::new();
            // the worker's stderr to ours (run/viewer.log) as it comes, and its tail to the pane if it fails
            let err_thread = std::thread::spawn(move || {
                for line in BufReader::new(&mut stderr).lines().map_while(Result::ok) {
                    eprintln!("{}", line);
                    err.push_str(&line);
                    err.push('\n');
                }
                err
            });
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(ev) = serde_json::from_str::<Value>(&line) {
                    let _ = proxy.send_event(UserEvent::Worker(pane.clone(), k.clone(), ev));
                }
            }
            let code = child.wait().ok().and_then(|s| s.code());
            let err = err_thread.join().unwrap_or_default();
            me.0.lock().unwrap().remove(&k);
            let tail: String = err.trim().lines().rev().take(3).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join("\n");
            let _ = proxy.send_event(UserEvent::Worker(pane, k, json!({"type": "exit", "code": code,
                "stderr": if code == Some(0) { String::new() } else { tail }})));
        });
        json!({"started": key})
    }

    /// Ask a job to stop: it records what it found so far and ends.
    pub fn stop(&self, key: &str) -> Value {
        let Some(pid) = self.0.lock().unwrap().get(key).copied() else { return json!({"error": "not running"}) };
        #[cfg(unix)]
        unsafe { libc::kill(pid as i32, libc::SIGTERM); }
        #[cfg(windows)]
        { let _ = Command::new("taskkill").args(["/PID", &pid.to_string()]).status(); }
        json!({"stopping": key})
    }

    /// The jobs at work, for a pane loaded after they started.
    pub fn list(&self) -> Vec<String> {
        self.0.lock().unwrap().keys().cloned().collect()
    }
}
