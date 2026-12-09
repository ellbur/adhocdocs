//! An explore map's workers (src/adhocdocs/worker.py, docs/WORKERS.md):
//! host processes the user starts by clicking on a map, each doing one small
//! job for one room (Claude Haiku looking for the documents that mention a
//! person). The viewer starts them with the host tool (`adhoc worker`),
//! passes their progress (JSON lines on stdout) to the pane showing the map,
//! and stops them when the user asks.
//!
//! One job per room and task at a time (a date's job is one per day: #136),
//! and at most `MAX` at once: the rest wait their turn, in the order they were
//! started. The job itself records its state in the map, so Claude sees it too.
//!
//! The jobs the user waits on (a name looked up for its card, a document's
//! outline: keys starting with '@') have `MAX` places of their own, so a
//! timeline's worth of dates handed to agents doesn't hold them up.

use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};
use tao::event_loop::EventLoopProxy;

use crate::UserEvent;

pub const MAX: usize = 4;

/// A job the user waits on, not a map's: its key starts with '@' (no map's name does).
fn asked(key: &str) -> bool { key.starts_with('@') }
const TASKS: &[&str] = &["mentions", "related", "bears", "near"];

/// A job waiting for one of the `MAX` to finish.
struct Waiting {
    key: String,
    pane: String,
    cmd: Option<String>,
    args: Vec<String>,
    proxy: EventLoopProxy<UserEvent>,
}

#[derive(Default)]
struct Pool {
    running: HashMap<String, u32>,   // key ("map/room/task", "map/room/near:2026-02-24") -> process ID
    waiting: VecDeque<Waiting>,
}

impl Pool {
    /// Whether a job of this kind (asked for, or a map's) can start now.
    fn room_for(&self, key: &str) -> bool {
        self.running.keys().filter(|k| asked(k) == asked(key)).count() < MAX
    }
}

#[derive(Clone, Default)]
pub struct Workers(Arc<Mutex<Pool>>);

fn arg(v: &Value, k: &str) -> Option<String> {
    // names from the map: no leading '-', so none is read as an option
    v[k].as_str().filter(|s| !s.is_empty() && !s.starts_with('-') && s.len() < 300).map(String::from)
}

impl Workers {
    /// Start a job, queue it, or say it's at work already. `req`: {pane, task, map, room, path: [titles]},
    /// and for "near" {date, until}.
    pub fn start(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        if req["task"] == "lookup" {
            return self.lookup(cmd, root, req, proxy);
        }
        if req["task"] == "outline" || req["task"] == "find" {
            return self.reading(cmd, root, req, proxy);
        }
        if req["task"] == "suggest" {
            return self.suggest(cmd, root, req, proxy);
        }
        if req["task"] == "otherwise" {
            return self.otherwise(cmd, root, req, proxy);
        }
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
        let path: Vec<String> = req["path"].as_array().into_iter().flatten()
            .filter_map(|x| x.as_str()).map(|s| s.chars().take(200).collect()).take(10).collect();
        let mut args: Vec<String> = vec!["--matter".into(), root.to_string_lossy().into(), "worker".into(),
                                         task.clone(), map.clone(), room.clone()];
        for (k, v) in [("--date", &date), ("--until", &until)] {
            if let Some(v) = v { args.extend([k.to_string(), v.clone()]); }
        }
        args.push("--path".into());
        args.extend(path);
        // explore.work_key: where the room keeps the job's record
        let key = match &date { Some(d) => format!("{}/{}/{}:{}", map, room, task, d), None => format!("{}/{}/{}", map, room, task) };
        self.enqueue(Waiting { key, pane, cmd: cmd.map(String::from), args, proxy })
    }

    /// An entity looked up for its card (#135): `req` {pane, entity: "e_…", doc: "sha256:…", user}.
    /// Keyed "@entity/ID/lookup" ('@' starts no map's name), one at a time for an entity.
    fn lookup(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        let ok = |s: &str, pre: &str| s.starts_with(pre) && s.len() < 100 && s[pre.len()..].chars().all(|c| c.is_ascii_alphanumeric());
        let (Some(pane), Some(entity)) = (arg(req, "pane"), arg(req, "entity").filter(|e| ok(e, "e_")))
        else { return json!({"error": "a lookup needs a pane and an entity"}) };
        let mut args: Vec<String> = vec!["--matter".into(), root.to_string_lossy().into(), "worker".into(), "lookup".into(),
                                         "--entity".into(), entity.clone()];
        if let Some(d) = arg(req, "doc").map(|d| d.trim_start_matches("doc:").to_string()).filter(|d| ok(d, "sha256:")) {
            args.extend(["--doc".into(), d]);
        }
        // as annotate-as-user names them: user:ID (the viewer's --user may carry the prefix already)
        if let Some(u) = arg(req, "user").filter(|u| !u.contains(char::is_whitespace)) {
            let mut id = u.as_str();
            while let Some(rest) = id.strip_prefix("user:") { id = rest; }
            args.extend(["--user".into(), format!("user:{}", id)]);
        }
        self.enqueue(Waiting { key: format!("@entity/{}/lookup", entity), pane, cmd: cmd.map(String::from), args, proxy })
    }

    /// A document read for the user (src/adhocdocs/docread.py): its outline, or the passages that answer
    /// a question. `req` {pane, task: "outline"|"find", doc: "sha256:…", layer, query, n, again}. Keyed
    /// "@doc/DOC/outline", one at a time for a document, and "@doc/DOC/find:N", N the pane's count of its
    /// questions, so a second question doesn't wait for the first.
    fn reading(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        let hash = |s: &str| s.strip_prefix("sha256:").is_some_and(|h| h.len() == 64 && h.chars().all(|c| c.is_ascii_hexdigit()));
        let task = req["task"].as_str().unwrap_or_default().to_string();
        let (Some(pane), Some(doc)) = (arg(req, "pane"), arg(req, "doc").map(|d| d.trim_start_matches("doc:").to_string()).filter(|d| hash(d)))
        else { return json!({"error": "reading a document needs a pane and a document"}) };
        let mut args: Vec<String> = vec!["--matter".into(), root.to_string_lossy().into(), "worker".into(), task.clone(),
                                         "--doc".into(), doc.clone()];
        if let Some(l) = arg(req, "layer").filter(|l| hash(l)) {
            args.extend(["--layer".into(), l]);
        }
        let key = if task == "find" {
            // the words go as one argument, after '=': nothing in them is read as an option
            let q: String = req["query"].as_str().unwrap_or_default().split_whitespace().collect::<Vec<_>>().join(" ");
            if q.is_empty() || q.chars().count() > 500 {
                return json!({"error": "ask in at most 500 characters"});
            }
            args.push(format!("--query={}", q));
            format!("@doc/{}/find:{}", doc, req["n"].as_u64().unwrap_or(0))
        } else {
            if req["again"] == true { args.push("--again".into()); }
            format!("@doc/{}/outline", doc)
        };
        self.enqueue(Waiting { key, pane, cmd: cmd.map(String::from), args, proxy })
    }

    /// What to file under an issue, suggested (suggest.py). `req` {pane, facet, skip: ["entity:e_1", …]}: what
    /// the user turned down isn't suggested again. Keyed "@issue/KEY", KEY from the issue's name (suggestions_key).
    fn suggest(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        let (Some(pane), Some(facet)) = (arg(req, "pane"), arg(req, "facet").filter(|f| !f.chars().any(char::is_control)))
        else { return json!({"error": "suggesting needs an issue"}) };
        let kinds = ["entity:", "link:", "note:", "tag:", "bundle:"];
        let skip: Vec<&str> = req["skip"].as_array().into_iter().flatten().filter_map(|x| x.as_str())
            .filter(|x| kinds.iter().any(|k| x.starts_with(k)) && x.len() < 200 && !x.contains(',') && !x.contains(char::is_whitespace))
            .take(500).collect();
        let mut args: Vec<String> = vec!["--matter".into(), root.to_string_lossy().into(), "worker".into(), "suggest".into(),
                                         format!("--facet={}", facet)];
        if !skip.is_empty() {
            args.push(format!("--skip={}", skip.join(",")));
        }
        self.enqueue(Waiting { key: format!("@issue/{}", crate::protocol::suggestions_key(&facet)), pane, cmd: cmd.map(String::from), args, proxy })
    }

    /// A passage checked: does anything say otherwise? (worker.py: Otherwise) `req` {pane, doc, layer,
    /// start, end, user}. Keyed "@check/DOC/START-END": one at a time for a passage.
    fn otherwise(&self, cmd: Option<&str>, root: &Path, req: &Value, proxy: EventLoopProxy<UserEvent>) -> Value {
        let hash = |s: &str| s.strip_prefix("sha256:").is_some_and(|h| h.len() == 64 && h.chars().all(|c| c.is_ascii_hexdigit()));
        let (Some(pane), Some(doc)) = (arg(req, "pane"), arg(req, "doc").map(|d| d.trim_start_matches("doc:").to_string()).filter(|d| hash(d)))
        else { return json!({"error": "checking a passage needs a pane and a document"}) };
        let (Some(a), Some(b)) = (req["start"].as_u64(), req["end"].as_u64()) else { return json!({"error": "select a passage to check"}) };
        if a >= b || b - a > 4000 {
            return json!({"error": "select a passage of at most about a page to check"});
        }
        let mut args: Vec<String> = vec!["--matter".into(), root.to_string_lossy().into(), "worker".into(), "otherwise".into(),
                                         "--doc".into(), doc.clone(), "--chars".into(), format!("{},{}", a, b)];
        if let Some(l) = arg(req, "layer").filter(|l| hash(l)) {
            args.extend(["--layer".into(), l]);
        }
        if let Some(u) = arg(req, "user").filter(|u| !u.contains(char::is_whitespace)) {
            let mut id = u.as_str();
            while let Some(rest) = id.strip_prefix("user:") { id = rest; }
            args.extend(["--user".into(), format!("user:{}", id)]);
        }
        // dig deeper: look further than that check did, and add to it
        if let Some(c) = arg(req, "deeper") {
            if !(c.starts_with("c_") && c.len() < 64 && c[2..].chars().all(|x| x.is_ascii_alphanumeric() || x == '_')) {
                return json!({"error": "no such check"});
            }
            args.extend(["--deeper".into(), c]);
        }
        self.enqueue(Waiting { key: format!("@check/{}/{}-{}", doc, a, b), pane, cmd: cmd.map(String::from), args, proxy })
    }

    /// Start a job, queue it, or say it's at work already.
    fn enqueue(&self, job: Waiting) -> Value {
        let key = job.key.clone();
        let mut pool = self.0.lock().unwrap();
        if pool.running.contains_key(&key) || pool.waiting.iter().any(|w| w.key == key) {
            return json!({"running": key});
        }
        if !pool.room_for(&key) {
            pool.waiting.push_back(job);
            let ahead = pool.waiting.iter().filter(|w| asked(&w.key) == asked(&key)).count() - 1;
            return json!({"queued": key, "ahead": ahead});
        }
        match self.spawn(&mut pool, job) {
            Ok(()) => json!({"started": key}),
            Err(e) => json!({"error": e}),
        }
    }

    fn spawn(&self, pool: &mut Pool, job: Waiting) -> Result<(), String> {
        let Waiting { key, pane, cmd, args, proxy } = job;
        let parts = crate::matter::command_parts(cmd.as_deref().unwrap_or("adhoc"));
        let Some((prog, rest)) = parts.split_first() else { return Err("no adhoc command".into()) };
        let mut command = Command::new(prog);
        // the worker redraws the map through this viewer's socket, which isn't the matter's default
        // when the viewer was given one (--socket: `adhoc open` puts it in the session's run dir)
        if let Some(s) = crate::SOCKET.get() {
            command.env("ADHOC_VIEW_SOCKET", s);
        }
        let mut child = command
            .args(rest)
            .args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("can't run {}: {}", prog, e))?;
        pool.running.insert(key.clone(), child.id());
        let (stdout, mut stderr) = (child.stdout.take().unwrap(), child.stderr.take().unwrap());
        let me = self.clone();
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
                    let _ = proxy.send_event(UserEvent::Worker(pane.clone(), key.clone(), ev));
                }
            }
            let code = child.wait().ok().and_then(|s| s.code());
            let err = err_thread.join().unwrap_or_default();
            me.finished(&key);
            let tail: String = err.trim().lines().rev().take(3).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join("\n");
            let _ = proxy.send_event(UserEvent::Worker(pane, key, json!({"type": "exit", "code": code,
                "stderr": if code == Some(0) { String::new() } else { tail }})));
        });
        Ok(())
    }

    /// A job ended: the next waiting one of its kind, if any, takes its place.
    fn finished(&self, key: &str) {
        let mut pool = self.0.lock().unwrap();
        pool.running.remove(key);
        loop {
            let Some(i) = pool.waiting.iter().position(|w| pool.room_for(&w.key)) else { break };
            let job = pool.waiting.remove(i).unwrap();
            let (pane, key, proxy) = (job.pane.clone(), job.key.clone(), job.proxy.clone());
            if let Err(e) = self.spawn(&mut pool, job) {
                let _ = proxy.send_event(UserEvent::Worker(pane, key, json!({"type": "error", "error": e})));
            }
        }
    }

    /// Ask a job to stop: it records what it found so far and ends. One still waiting just leaves the queue.
    pub fn stop(&self, key: &str) -> Value {
        let mut pool = self.0.lock().unwrap();
        if let Some(i) = pool.waiting.iter().position(|w| w.key == key) {
            let w = pool.waiting.remove(i).unwrap();
            let _ = w.proxy.send_event(UserEvent::Worker(w.pane, w.key, json!({"type": "exit", "code": 0, "dropped": true})));
            return json!({"stopping": key});
        }
        let Some(pid) = pool.running.get(key).copied() else { return json!({"error": "not running"}) };
        #[cfg(unix)]
        unsafe { libc::kill(pid as i32, libc::SIGTERM); }
        #[cfg(windows)]
        { let _ = Command::new("taskkill").args(["/PID", &pid.to_string()]).status(); }
        json!({"stopping": key})
    }

    /// The jobs at work or waiting, for a pane loaded after they started.
    pub fn list(&self) -> Vec<String> {
        let pool = self.0.lock().unwrap();
        pool.running.keys().cloned().chain(pool.waiting.iter().map(|w| w.key.clone())).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_lookup_is_not_held_up_by_the_maps_jobs() {
        let mut pool = Pool::default();
        for d in 1..=MAX {
            pool.running.insert(format!("m/r/near:2026-02-2{}", d), d as u32);
        }
        assert!(!pool.room_for("m/r/mentions"), "the map's jobs wait for one of theirs to finish");
        assert!(pool.room_for("@entity/e_1/lookup"), "a lookup has places of its own");
        for i in 0..MAX {
            pool.running.insert(format!("@entity/e_{}/lookup", i), 100 + i as u32);
        }
        assert!(!pool.room_for("@entity/e_9/lookup"));
    }
}
