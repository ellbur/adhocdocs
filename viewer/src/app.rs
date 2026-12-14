//! The viewer itself, apart from how it is shown: the windows' shells, the
//! API's commands routed between them, the session's terminal, the services
//! and workers. Shown by a front end: desktop.rs (native windows, each a web
//! view) or web.rs (a browser, each tab a window, over a WebSocket).
//!
//! The app talks to a window's shell by calling one of its functions
//! (`adhoc.command(seq, cmd)`, `adhocTerm.out(b64)`, …) with JSON arguments,
//! through the window's [`Surface`]; the shell talks back with messages (`ipc`).

use crate::matter::Matter;
use crate::protocol::{Handler, Panes, Response};
use crate::{agent, api, files, term, workers};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::sync::mpsc;
use std::sync::{Arc, Mutex};

pub enum UserEvent {
    /// A command from the API, with where to send the result.
    Command(Value, mpsc::Sender<Value>),
    /// A message from a window's shell: the window and the message.
    Ipc(String, String),
    /// A service's answer for a pane: the window, the request ID and the result.
    Service(String, Value, Value),
    /// A download's outcome: the window, the request ID and the result.
    Exported(String, Value, Value),
    /// The terminal's output, and its program's exit code.
    TermOut(Vec<u8>),
    TermExit(u32),
    /// An OpenCode event from the session's agent harness.
    AgentEvent(String, Value),
    /// A limited copy's original finished fetching: the content, and "here" or "failed".
    Fetched(String, String),
    /// Files dragged over a window from outside: the window, "over", "leave" or "drop",
    /// the files (on drop) and where, in the web view's coordinates.
    Drag(String, &'static str, Vec<PathBuf>, (i32, i32)),
    /// Work done off the event loop, to tell a window's shell: the window, the function and its arguments.
    Call(String, String, Value),
    /// A map's worker said something: the pane that started it, the job, and what it said.
    Worker(String, String, Value),
    /// (web) A browser tab connected: a window, and where to send its calls.
    Opened(String, Remote),
    /// (web) A browser tab went away.
    Closed(String),
}

/// Where events go: the front end's event loop, from any thread.
#[derive(Clone)]
pub struct Proxy(Arc<dyn Fn(UserEvent) -> bool + Send + Sync>);

impl Proxy {
    pub fn new(f: impl Fn(UserEvent) -> bool + Send + Sync + 'static) -> Proxy {
        Proxy(Arc::new(f))
    }
    pub fn send_event(&self, e: UserEvent) -> Result<(), ()> {
        if (self.0)(e) { Ok(()) } else { Err(()) }
    }
}

/// A window's shell, as the app reaches it.
pub trait Surface {
    /// Call one of the shell's functions (`adhoc.command`) with these arguments (a JSON array).
    fn call(&self, f: &str, args: &Value);
    /// A native dialog for files to add (desktop); none elsewhere.
    fn pick(&self, _req: &Value) -> Vec<PathBuf> {
        vec![]
    }
}

/// A shell elsewhere (a browser tab), sent each call as a message:
/// `{"f": "adhoc.command", "a": [3, {…}]}`.
#[derive(Clone)]
pub struct Remote(pub mpsc::Sender<String>);

impl Surface for Remote {
    fn call(&self, f: &str, args: &Value) {
        let _ = self.0.send(json!({"f": f, "a": args}).to_string());
    }
}

/// What only the front end can do: make a window.
pub trait Host {
    /// A new window `id`, or None where there can't be one (a browser opens its own tabs).
    fn open_window(&mut self, id: &str, title: &str, size: (f64, f64), job_tx: &mpsc::Sender<Job>) -> Option<Box<dyn Surface>>;
}

/// A front end that can't make windows.
pub struct NoWindows;

impl Host for NoWindows {
    fn open_window(&mut self, _: &str, _: &str, _: (f64, f64), _: &mpsc::Sender<Job>) -> Option<Box<dyn Surface>> {
        None
    }
}

/// Work for the worker that owns MuPDF: a request for one of the viewer's
/// URLs (answered by `respond`), or a download the user asked for (answered
/// to the window by its request ID).
pub enum Job {
    Request(String, String, Box<dyn FnOnce(Response) + Send>),
    /// the window, the request ID, the request, and whether it goes to a browser
    Export(String, Value, Value, bool),
}

/// One window: its shell, and commands waiting for it to load.
pub struct Win {
    pub surface: Box<dyn Surface>,
    pub ready: bool,
    queued: Vec<(u64, Value)>,
}

/// What to do with a command's result when its window answers.
enum Waiter {
    /// Answer the API.
    Reply(mpsc::Sender<Value>),
    /// One window's part of a command sent to all of them.
    Part(u64),
    /// A pane taken out of its window: put it in window `to`.
    Detach { to: String, reply: Option<mpsc::Sender<Value>> },
}

impl Waiter {
    /// For results nobody waits on.
    fn ignore() -> Waiter {
        Waiter::Reply(mpsc::channel().0)
    }
}

/// A command sent to every window, answered when all have.
struct Gather {
    cmd: Value,
    remaining: usize,
    parts: Vec<(String, Value)>,
    reply: mpsc::Sender<Value>,
}

/// How the viewer was started, as the app needs it.
pub struct Config {
    pub matter: Arc<Mutex<Matter>>,
    pub panes: Panes,
    pub socket: PathBuf,
    pub user: String,
    pub annotate: Option<String>,
    pub run: Vec<String>,
    pub banner: String,
    pub agent: String,
    pub test_hooks: bool,
    /// a pane each window opens beside the overview when it starts (--open)
    pub open: Vec<String>,
    pub title: String,
    /// a browser's tabs: the session outlives any one of them
    pub web: bool,
}

pub struct App {
    pub windows: BTreeMap<String, Win>,
    pub focused: String,
    next_window: u64,
    /// pane ID -> (window, kind), from the windows' state messages
    owners: BTreeMap<String, (String, String)>,
    waiting: HashMap<u64, (String, Waiter)>,
    gathers: HashMap<u64, Gather>,
    /// where the user (and Claude, and panes) went, in every window, kept here so closing a window keeps it
    history: std::collections::VecDeque<Value>,
    seq: u64,
    pub title: String,
    user: String,
    pub job_tx: mpsc::Sender<Job>,
    proxy: Proxy,
    pub term: Option<Session>,
    /// the OpenCode harness connection, when the session's agent is opencode
    agent: Option<agent::Agent>,
    /// started with --test-hooks: `locate` answers
    test_hooks: bool,
    open: Vec<String>,
    /// the explore maps' workers at work
    workers: workers::Workers,
    matter: Arc<Mutex<Matter>>,
    panes: Panes,
    socket: PathBuf,
    annotate: Option<String>,
    web: bool,
}

/// The session's terminal, when the viewer runs it (`--run`).
pub struct Session {
    argv: Vec<String>,
    banner: String,
    /// started when the first window says how big the terminal is
    term: Option<term::Term>,
    /// the window showing it, and the window made for it alone (if it has one)
    pub win: String,
    pub alone: Option<String>,
    attached_once: bool,
    ended_by_user: bool,
    /// "claude" (a terminal) or "opencode" (the chat pane)
    agent: String,
}

impl Session {
    #[cfg_attr(not(feature = "desktop"), allow(dead_code))]
    pub fn running(&self) -> bool {
        self.term.as_ref().map_or(true, |t| t.exited.is_none())
    }
    pub fn exit_code(&self) -> i32 {
        self.term.as_ref().and_then(|t| t.exited).unwrap_or(0) as i32
    }
}

fn b64(bytes: &[u8]) -> String {
    use base64::Engine;
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

/// Leave, with the session's exit code (the launcher passes it on).
pub fn quit(code: i32) -> ! {
    if let Some(s) = SOCKET.get() {
        let _ = std::fs::remove_file(s);
    }
    std::process::exit(code)
}

pub static SOCKET: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();

/// The viewer's work that doesn't depend on how it is shown: the worker that
/// answers the shells' requests, the API's socket, and the app.
pub fn start(c: Config, proxy: Proxy) -> App {
    {
        // a fetch that ends (on its own thread) is told to every window's shell, through the event loop
        let tell = proxy.clone();
        c.matter.lock().unwrap().on_fetched = Some(Arc::new(move |content: &str, state: &str| {
            let _ = tell.send_event(UserEvent::Fetched(content.to_string(), state.to_string()));
        }));
    }
    // One worker owns MuPDF and answers every request, from every window, in order.
    let (job_tx, job_rx) = mpsc::channel::<Job>();
    {
        let (matter, panes, proxy) = (c.matter.clone(), c.panes.clone(), proxy.clone());
        std::thread::spawn(move || {
            let mut h = Handler::new(matter, panes);
            for job in job_rx {
                let (path, q, respond) = match job {
                    Job::Request(path, q, respond) => (path, q, respond),
                    Job::Export(win, id, req, browser) => {
                        let _ = proxy.send_event(UserEvent::Exported(win, id, h.export(&req, browser)));
                        continue;
                    }
                };
                let t = std::time::Instant::now();
                let r = h.handle(&path, &q);
                if r.status != 200 || std::env::var("ADHOC_VIEWER_DEBUG").is_ok() {
                    eprintln!("{}", json!({"request": path, "status": r.status, "ms": t.elapsed().as_secs_f64() * 1000.0,
                        "error": if r.status != 200 { String::from_utf8_lossy(&r.body).to_string() } else { String::new() }}));
                }
                respond(r);
            }
        });
    }
    let agent = (c.agent == "opencode").then(|| {
        let password = std::env::var("OPENCODE_PASSWORD")
            .or_else(|_| std::env::var("OPENCODE_SERVER_PASSWORD")).unwrap_or_default();
        let dir = c.socket.parent().map(|p| p.to_path_buf()).unwrap_or_default();
        agent::Agent::new(dir, password)
    });
    // The API: commands go to the shells, results come back over IPC.
    api::serve(c.socket.clone(), proxy.clone(), c.panes.clone());
    let _ = SOCKET.set(c.socket.clone());
    eprintln!("{}", json!({"viewer": "running", "socket": c.socket}));
    App {
        windows: BTreeMap::new(), focused: String::new(), next_window: 0,
        owners: BTreeMap::new(), waiting: HashMap::new(), gathers: HashMap::new(), history: Default::default(), seq: 0,
        title: c.title, user: c.user, job_tx, proxy,
        term: (!c.run.is_empty()).then(|| Session { argv: c.run, banner: c.banner, term: None, win: "w1".into(),
                                                     alone: None, attached_once: false, ended_by_user: false,
                                                     agent: c.agent.clone() }),
        agent,
        test_hooks: c.test_hooks,
        open: c.open,
        workers: workers::Workers::default(),
        matter: c.matter, panes: c.panes, socket: c.socket, annotate: c.annotate, web: c.web,
    }
}

impl App {
    pub fn open_window(&mut self, host: &mut dyn Host) -> Option<String> {
        self.open_window_as(host, None, (1400.0, 900.0))
    }

    pub fn open_window_as(&mut self, host: &mut dyn Host, title: Option<String>, size: (f64, f64)) -> Option<String> {
        let id = format!("w{}", self.next_window + 1);
        let title = title.unwrap_or_else(|| if id == "w1" { self.title.clone() } else { format!("{} ({})", self.title, id) });
        let surface = host.open_window(&id, &title, size, &self.job_tx)?;
        self.next_window += 1;
        self.add_window(id.clone(), surface);
        Some(id)
    }

    /// A window the front end made: from now on, it is where Claude's commands go.
    pub fn add_window(&mut self, id: String, surface: Box<dyn Surface>) {
        self.windows.insert(id.clone(), Win { surface, ready: false, queued: vec![] });
        self.focused = id;
    }

    /// Send a command to one window's shell (or queue it until the shell is up).
    fn send(&mut self, win: &str, cmd: Value, waiter: Waiter) {
        let Some(w) = self.windows.get_mut(win) else {
            return self.fail(waiter, &format!("no window {}", win));
        };
        self.seq += 1;
        self.waiting.insert(self.seq, (win.to_string(), waiter));
        if w.ready {
            w.surface.call("adhoc.command", &json!([self.seq, cmd]));
        } else {
            w.queued.push((self.seq, cmd));
        }
    }

    /// Call one of a window's shell's functions.
    pub fn call(&self, win: &str, f: &str, args: Value) {
        if let Some(w) = self.windows.get(win) {
            w.surface.call(f, &args);
        }
    }

    /// … in every window whose shell is up.
    fn call_all(&self, f: &str, args: Value) {
        for w in self.windows.values().filter(|w| w.ready) {
            w.surface.call(f, &args);
        }
    }

    fn fail(&mut self, waiter: Waiter, why: &str) {
        match waiter {
            Waiter::Reply(tx) => { let _ = tx.send(json!({"error": why})); }
            Waiter::Detach { reply: Some(tx), .. } => { let _ = tx.send(json!({"error": why})); }
            Waiter::Detach { reply: None, .. } => {}
            Waiter::Part(g) => self.part(g, None),
        }
    }

    fn owner(&self, pane: &str) -> Option<String> {
        self.owners.get(pane).map(|(w, _)| w.clone())
    }

    /// An API command: some are the host's own, the rest go to a window.
    fn dispatch(&mut self, host: &mut dyn Host, mut cmd: Value, reply: mpsc::Sender<Value>) {
        let name = cmd["cmd"].as_str().unwrap_or("").to_string();
        let pane_arg = ["pane", "update"].iter().find_map(|k| cmd[*k].as_str().map(String::from));
        match name.as_str() {
            "window-new" => {
                if let Some(p) = pane_arg.as_deref().filter(|p| self.owner(p).is_none()) {
                    let _ = reply.send(json!({"error": format!("no pane {}", p)}));
                    return;
                }
                let Some(w) = self.open_window(host) else {
                    let _ = reply.send(json!({"error": "this viewer is in a browser, which has the one window"}));
                    return;
                };
                if let Some(layout) = cmd.get("layout").cloned() {
                    self.send(&w, json!({"cmd": "layout", "layout": layout}), Waiter::ignore());
                }
                match pane_arg {
                    Some(p) => self.move_pane(&p, &w, Some(reply)),
                    None => { let _ = reply.send(json!({"window": w})); }
                }
            }
            "window-move" => {
                let (Some(p), Some(w)) = (pane_arg, cmd["window"].as_str().map(String::from)) else {
                    let _ = reply.send(json!({"error": "window-move needs a pane and a window"}));
                    return;
                };
                self.move_pane(&p, &w, Some(reply));
            }
            "window-close" => {
                let w = cmd["window"].as_str().unwrap_or("").to_string();
                let result = if !self.windows.contains_key(&w) {
                    json!({"error": format!("no window {}", w)})
                } else if self.windows.len() == 1 {
                    json!({"error": "that is the only window; the user closes the viewer"})
                } else if self.web {
                    json!({"error": "this viewer is in a browser: the user closes its tabs"})
                } else {
                    self.close_window(&w);
                    json!({})
                };
                let _ = reply.send(result);
            }
            "history" => {
                let limit = cmd["limit"].as_u64().unwrap_or(50) as usize;
                let h: Vec<&Value> = self.history.iter().skip(self.history.len().saturating_sub(limit)).collect();
                let _ = reply.send(json!({"history": h}));
            }
            "state" => self.gather(cmd, reply),
            // Only for scripted screenshots: a viewer a session talks to doesn't have it.
            "locate" if !self.test_hooks => { let _ = reply.send(json!({"error": "unknown command locate"})); }
            "clear-marks" | "clear-highlights" if pane_arg.is_none() => self.gather(cmd, reply),
            _ => {
                let win = if let Some(p) = &pane_arg {
                    match self.owner(p) {
                        Some(w) => w,
                        None => { let _ = reply.send(json!({"error": format!("no pane {}", p)})); return; }
                    }
                } else if cmd["new_window"].as_bool().unwrap_or(false) {
                    cmd.as_object_mut().unwrap().remove("new_window");
                    self.open_window(host).unwrap_or_else(|| self.focused.clone())
                } else if let Some(w) = cmd["window"].as_str() {
                    w.to_string()
                } else {
                    self.focused.clone()
                };
                self.send(&win, cmd, Waiter::Reply(reply));
            }
        }
    }

    fn gather(&mut self, cmd: Value, reply: mpsc::Sender<Value>) {
        self.seq += 1;
        let g = self.seq;
        let wins: Vec<String> = self.windows.keys().cloned().collect();
        if wins.is_empty() {
            // a browser with no tab open: nothing to ask
            let _ = reply.send(self.merge(&Gather { cmd, remaining: 0, parts: vec![], reply: mpsc::channel().0 }));
            return;
        }
        self.gathers.insert(g, Gather { cmd: cmd.clone(), remaining: wins.len(), parts: vec![], reply });
        for w in wins {
            self.send(&w, cmd.clone(), Waiter::Part(g));
        }
    }

    /// One window's answer to a gathered command (None: the window went away).
    fn part(&mut self, g: u64, part: Option<(String, Value)>) {
        let Some(gather) = self.gathers.get_mut(&g) else { return };
        gather.remaining -= 1;
        gather.parts.extend(part);
        if gather.remaining > 0 {
            return;
        }
        let gather = self.gathers.remove(&g).unwrap();
        let _ = gather.reply.send(self.merge(&gather));
    }

    fn merge(&self, g: &Gather) -> Value {
        match g.cmd["cmd"].as_str().unwrap_or("") {
            "state" => {
                let (mut windows, mut panes, mut focused, mut facet) = (vec![], vec![], Value::Null, Value::Null);
                let mut parts: Vec<&(String, Value)> = g.parts.iter().collect();
                parts.sort_by_key(|(w, _)| w[1..].parse::<u64>().unwrap_or(0));     // w1, w2, … w10
                for (w, part) in parts {
                    for x in part["windows"].as_array().into_iter().flatten() {
                        let mut x = x.clone();
                        x["focused_pane"] = part["focused"].clone();
                        windows.push(x);
                    }
                    panes.extend(part["panes"].as_array().cloned().unwrap_or_default());
                    if *w == self.focused {
                        focused = part["focused"].clone();
                    }
                    // the issue the user chose (shared by every window, through the shell's storage)
                    if !part["facet"].is_null() && (facet.is_null() || *w == self.focused) {
                        facet = part["facet"].clone();
                    }
                }
                json!({"running": true, "focused": focused, "focused_window": self.focused, "windows": windows, "panes": panes,
                       "facet": facet})
            }
            _ => json!({}),
        }
    }

    /// Take a pane out of its window and put it in window `to`.
    fn move_pane(&mut self, pane: &str, to: &str, reply: Option<mpsc::Sender<Value>>) {
        let Some(from) = self.owner(pane) else {
            if let Some(tx) = reply { let _ = tx.send(json!({"error": format!("no pane {}", pane)})); }
            return;
        };
        if !self.windows.contains_key(to) {
            if let Some(tx) = reply { let _ = tx.send(json!({"error": format!("no window {}", to)})); }
            return;
        }
        self.send(&from, json!({"cmd": "detach", "pane": pane}), Waiter::Detach { to: to.to_string(), reply });
    }

    pub fn close_window(&mut self, w: &str) {
        if self.windows.remove(w).is_none() { return }
        let gone: Vec<u64> = self.waiting.iter().filter(|(_, (x, _))| x == w).map(|(s, _)| *s).collect();
        for s in gone {
            let (_, waiter) = self.waiting.remove(&s).unwrap();
            self.fail(waiter, "the window was closed");
        }
        self.owners.retain(|_, (x, _)| x != w);
        if self.focused == w {
            self.focused = self.windows.keys().next().cloned().unwrap_or_default();
        }
        self.broadcast_panes();
    }

    /// Every window learns which panes the others have, for links between windows.
    fn broadcast_panes(&self) {
        let map: serde_json::Map<String, Value> = self.owners.iter()
            .map(|(p, (w, k))| (p.clone(), json!({"window": w, "kind": k}))).collect();
        self.call_all("adhoc.elsewhere", json!([Value::Object(map)]));
    }

    // -- the session's terminal ---------------------------------------------------------------

    /// Show the harness in its window: the terminal, or OpenCode's chat pane.
    fn term_attach(&mut self) {
        let Some(s) = self.term.as_mut() else { return };
        let opencode = s.agent == "opencode";
        let info = json!({
            "title": if opencode { "OpenCode" } else { "Claude Code" },
            "agent": s.agent,
            "banner": s.banner,
            "alone": s.alone.as_deref() == Some(s.win.as_str()), "first": !s.attached_once,
            "exited": s.term.as_ref().and_then(|t| t.exited).filter(|c| *c != 0).map(|c| json!({"code": c})),
        });
        s.attached_once = true;
        let replay = s.term.as_ref().map(|t| b64(t.replay())).unwrap_or_default();
        let win = s.win.clone();
        if self.windows.get(&win).is_some_and(|w| w.ready) {
            if opencode {
                self.call(&win, "adhocChat.attach", json!([info]));
            } else {
                self.call(&win, "adhocTerm.attach", json!([replay, info]));
            }
        }
    }

    /// Move the terminal: into a new window of its own, or back beside the documents.
    pub fn term_move(&mut self, host: &mut dyn Host, to: &str) {
        let Some(s) = self.term.as_ref() else { return };
        let from = s.win.clone();
        let dest = if to == "window" {
            if s.alone.as_deref() == Some(from.as_str()) { return }
            let title = format!("{}: {}", self.title, self.agent_label());
            let Some(w) = self.open_window_as(host, Some(title), (900.0, 860.0)) else { return };
            self.term.as_mut().unwrap().alone = Some(w.clone());
            // the documents' window stays the one Claude's commands go to
            self.focused = from.clone();
            w
        } else {
            let others = |w: &&String| **w != from && Some(w.as_str()) != s.alone.as_deref();
            let Some(w) = self.windows.keys().find(others).or_else(|| s.alone.as_ref().filter(|a| **a != from)).cloned() else { return };
            w
        };
        self.call(&from, if self.opencode() { "adhocChat.detach" } else { "adhocTerm.detach" }, json!([]));
        self.term.as_mut().unwrap().win = dest.clone();
        self.term_attach();
        if to != "window" {
            let alone = self.term.as_mut().unwrap().alone.take();
            // the window made for the terminal goes, unless documents were moved into it
            if let Some(w) = alone.filter(|w| !self.owners.values().any(|(x, _)| x == w)) {
                self.close_window(&w);
            }
        }
    }

    /// The terminal's program ended.
    fn term_exited(&mut self, code: u32) {
        let Some(s) = self.term.as_mut() else { return };
        if let Some(t) = s.term.as_mut() { t.exited = Some(code) }
        if code == 0 || s.ended_by_user {
            quit(code as i32);
        }
        let win = s.win.clone();
        let opencode = s.agent == "opencode";
        let msg = format!("The {} session ended with an error (exit {}). Its output is above; close the window when you're done.",
                          if opencode { "OpenCode" } else { "Claude Code" }, code);
        self.call(&win, if opencode { "adhocChat.exited" } else { "adhocTerm.exited" }, json!([code, msg]));
    }

    fn result(&mut self, win: &str, seq: u64, mut result: Value) {
        let Some((_, waiter)) = self.waiting.remove(&seq) else { return };
        match waiter {
            Waiter::Reply(tx) => {
                api::add_quotes(&self.matter.lock().unwrap(), &mut result);
                let _ = tx.send(result);
            }
            Waiter::Part(g) => {
                api::add_quotes(&self.matter.lock().unwrap(), &mut result);
                self.part(g, Some((win.to_string(), result)));
            }
            Waiter::Detach { to, reply } => {
                if result.get("error").is_some() {
                    if let Some(tx) = reply { let _ = tx.send(result); }
                    return;
                }
                // The pane belongs to its new window from now on, before that window reports.
                if let (Some(id), Some(kind)) = (result["id"].as_str(), result["kind"].as_str()) {
                    self.owners.insert(id.to_string(), (to.clone(), kind.to_string()));
                }
                // None: the user tore the pane off, and nobody waits for the answer
                let waiter = reply.map(Waiter::Reply).unwrap_or_else(Waiter::ignore);
                self.send(&to, json!({"cmd": "adopt", "spec": result}), waiter);
            }
        }
    }

    pub fn opencode(&self) -> bool {
        self.term.as_ref().is_some_and(|s| s.agent == "opencode")
    }

    pub fn agent_label(&self) -> &'static str {
        if self.opencode() { "OpenCode" } else { "Claude Code" }
    }

    /// Start the session's command at the terminal size the shell gave, if it
    /// isn't already running. For OpenCode this is the server in the container;
    /// its output stays off screen (the chat pane is the interface).
    fn start_command(&mut self, win: &str, cols: u16, rows: u16) {
        let Some(s) = self.term.as_mut().filter(|s| s.win == win) else { return };
        if let Some(t) = &s.term {
            t.resize(cols, rows);
            return;
        }
        let (out, exit) = (self.proxy.clone(), self.proxy.clone());
        let banner = s.banner.replace('\n', "\r\n");
        let opencode = s.agent == "opencode";
        match term::Term::spawn(&s.argv, cols, rows, move |b| { let _ = out.send_event(UserEvent::TermOut(b)); },
                                move |c| { let _ = exit.send_event(UserEvent::TermExit(c)); }) {
            Ok(mut t) => {
                if !opencode && !banner.is_empty() {
                    let b = format!("\x1b[2m{}\x1b[0m\r\n", banner.trim_end());
                    t.saw(b.as_bytes());
                    self.call(win, "adhocTerm.out", json!([b64(b.as_bytes())]));
                }
                self.term.as_mut().unwrap().term = Some(t);
            }
            Err(e) => {
                eprintln!("{}", json!({"error": format!("the session's command did not start: {}", e)}));
                quit(1);
            }
        }
    }

    /// A chat action, answered to the window as `adhocChat.response(req, result)`.
    fn agent_request(&self, win: &str, req: Value, method: &str, path: String, body: Option<Value>) {
        let Some(a) = self.agent.as_ref() else {
            let r = json!({"status": 0, "error": "no OpenCode harness in this session"});
            self.call(win, "adhocChat.response", json!([req, r]));
            return;
        };
        let (dir, password, proxy, win) = (a.dir.clone(), a.password.clone(), self.proxy.clone(), win.to_string());
        let method = method.to_string();
        std::thread::spawn(move || {
            let r = agent::request(&dir, &password, &method, &path, body);
            let _ = proxy.send_event(UserEvent::Call(win.clone(), "adhocChat.response".into(), json!([req, r])));
        });
    }

    /// Work off the event loop, its answer called in the window's shell.
    fn off_loop(&self, win: String, f: &'static str, work: impl FnOnce() -> Value + Send + 'static) {
        let proxy = self.proxy.clone();
        std::thread::spawn(move || {
            let args = work();
            let _ = proxy.send_event(UserEvent::Call(win, f.into(), args));
        });
    }

    /// The user closes a window (desktop): with the session in it, ask first.
    #[cfg_attr(not(feature = "desktop"), allow(dead_code))]
    pub fn close_requested(&mut self, host: &mut dyn Host, w: &str) {
        if let Some(s) = self.term.as_ref().filter(|s| s.running() && s.win == w) {
            // closing the terminal ends the session: ask first
            let mut choices = vec![json!({"label": "End the session", "action": "end", "primary": true})];
            if s.alone.as_deref() == Some(w) && self.windows.len() > 1 {
                choices.push(json!({"label": "Put it back beside the documents", "action": "back"}));
            }
            choices.push(json!({"label": "Cancel", "action": "cancel"}));
            let text = if self.opencode() {
                "OpenCode is still running. Closing its window ends the session."
            } else {
                "Claude Code is still running. Closing its window ends the session. \
                 (To continue the conversation later: claude --resume.)"
            };
            let f = if self.opencode() { "adhocChat.confirmClose" } else { "adhocTerm.confirmClose" };
            self.call(w, f, json!([text, choices]));
        } else if self.windows.len() > 1 {
            if self.term.as_ref().is_some_and(|s| s.win == w) {
                self.term_move(host, "back");
            }
            self.close_window(w);
        } else {
            quit(self.term.as_ref().map_or(0, |s| s.exit_code()));
        }
    }

    /// A browser tab went away (web): the session stays, for the next one to show.
    fn tab_closed(&mut self, w: &str) {
        self.close_window(w);
        if let Some(s) = self.term.as_mut().filter(|s| s.win == w) {
            match self.windows.iter().find(|(_, x)| x.ready).map(|(id, _)| id.clone()) {
                Some(other) => { s.win = other; self.term_attach(); }
                None => s.win.clear(),
            }
        }
    }

    /// Something happened: from the API, a shell, the terminal, a worker.
    pub fn event(&mut self, host: &mut dyn Host, ev: UserEvent) {
        match ev {
            UserEvent::TermOut(bytes) => {
                let Some(s) = self.term.as_mut() else { return };
                if let Some(t) = s.term.as_mut() { t.saw(&bytes) }
                let win = s.win.clone();
                self.call(&win, "adhocTerm.out", json!([b64(&bytes)]));
            }
            UserEvent::TermExit(code) => self.term_exited(code),
            UserEvent::AgentEvent(win, event) => {
                // The harness belongs to the session, so its events follow
                // the chat pane if the user moves it to another window.
                let win = self.term.as_ref().map(|s| s.win.clone()).unwrap_or(win);
                self.call(&win, "adhocChat.event", json!([event]));
            }
            UserEvent::Worker(pane, key, ev) => {
                // to the window showing the map now (the user may have moved the pane), else to all
                let args = json!([pane, key, ev]);
                match self.owner(&pane) {
                    Some(w) => self.call(&w, "adhoc.workerEvent", args),
                    None => self.call_all("adhoc.workerEvent", args),
                }
            }
            UserEvent::Command(cmd, reply) => self.dispatch(host, cmd, reply),
            UserEvent::Service(win, id, result) => self.call(&win, "adhoc.served", json!([id, result])),
            UserEvent::Exported(win, id, result) => self.call(&win, "adhoc.exported", json!([id, result])),
            UserEvent::Fetched(content, state) => {
                // every window: any of them may be showing that document, or about to
                self.call_all("adhoc.fetched", json!([{"content": content, "state": state}]));
            }
            UserEvent::Call(win, f, args) => self.call(&win, &f, args),
            UserEvent::Drag(win, kind, paths, (x, y)) => {
                if kind != "drop" {
                    self.call(&win, "adhoc.dragging", json!([{"over": kind == "over", "x": x, "y": y}]));
                    return;
                }
                // copied off the event loop: a big folder takes a while
                let root = self.matter.lock().unwrap().root.clone();
                self.off_loop(win, "adhoc.dropped", move || json!([{"x": x, "y": y}, files::add(&root, &paths)]));
            }
            UserEvent::Opened(win, remote) => self.add_window(win, Box::new(remote)),
            UserEvent::Closed(win) => self.tab_closed(&win),
            UserEvent::Ipc(win, msg) => self.ipc(host, win, &msg),
        }
    }

    /// A message from a window's shell.
    fn ipc(&mut self, host: &mut dyn Host, win: String, msg: &str) {
        let Ok(v) = serde_json::from_str::<Value>(msg) else { return };
        match v["type"].as_str().unwrap_or("") {
            "ready" => {
                let (user, test_hooks) = (format!("user:{}", self.user), self.test_hooks);
                let Some(w) = self.windows.get_mut(&win) else { return };
                w.ready = true;
                w.surface.call("adhoc.config", &json!([{"user": user, "window": win, "test_hooks": test_hooks, "open": self.open}]));
                for (seq, cmd) in w.queued.drain(..) {
                    w.surface.call("adhoc.command", &json!([seq, cmd]));
                }
                self.broadcast_panes();
                // a browser's new tab shows the session if no other tab does
                if let Some(s) = self.term.as_mut().filter(|s| !self.windows.contains_key(&s.win)) {
                    s.win = win.clone();
                }
                if self.term.as_ref().is_some_and(|s| s.win == win) {
                    self.term_attach();
                }
                if self.opencode() {
                    let (p, w) = (self.proxy.clone(), win.clone());
                    if let Some(a) = self.agent.as_mut() { a.start(p, w); }
                }
            }
            "term-size" => {
                let (cols, rows) = (v["cols"].as_u64().unwrap_or(80) as u16, v["rows"].as_u64().unwrap_or(24) as u16);
                self.start_command(&win, cols, rows);
            }
            "chat-ready" => self.start_command(&win, 80, 24),
            "chat-sessions" => self.agent_request(&win, v["req"].clone(), "GET",
                "/api/session?limit=50&order=desc&parentID=null".into(), None),
            "chat-new" => self.agent_request(&win, v["req"].clone(), "POST",
                "/api/session".into(), Some(json!({}))),
            "chat-load" => {
                let id = v["session"].as_str().unwrap_or("");
                self.agent_request(&win, v["req"].clone(), "GET",
                    // the newest 200 (the most OpenCode gives at once), newest first: chat.js puts them in order
                    format!("/api/session/{}/message?limit=200&order=desc", id), None);
            }
            "chat-inline" => {
                // something the agent showed in the chat (#129): its pane content, from the workspace
                let (root, panes) = (self.matter.lock().unwrap().root.clone(), self.panes.clone());
                let (req, id) = (v["req"].clone(), v["id"].as_str().unwrap_or("").to_string());
                self.off_loop(win, "adhocChat.response", move || json!([req, api::inline_pane(&root, &id, &panes)]));
            }
            "chat-send" => {
                let id = v["session"].as_str().unwrap_or("");
                let body = json!({"text": v["text"].as_str().unwrap_or(""), "delivery": "steer"});
                self.agent_request(&win, v["req"].clone(), "POST",
                    format!("/api/session/{}/prompt", id), Some(body));
            }
            "chat-interrupt" => {
                let id = v["session"].as_str().unwrap_or("");
                self.agent_request(&win, v["req"].clone(), "POST",
                    format!("/api/session/{}/interrupt", id), None);
            }
            "term-in" => {
                let data = v["data"].as_str().unwrap_or("");
                let bytes: Vec<u8> = if v["binary"].as_bool().unwrap_or(false) { data.chars().map(|c| c as u8).collect() } else { data.as_bytes().to_vec() };
                if let Some(t) = self.term.as_mut().and_then(|s| s.term.as_mut()) { t.input(&bytes) }
            }
            "term-move" => self.term_move(host, v["to"].as_str().unwrap_or("")),
            "term-close" => match v["action"].as_str().unwrap_or("") {
                "end" => {
                    let Some(s) = self.term.as_mut() else { return };
                    s.ended_by_user = true;
                    match s.term.as_mut() {
                        Some(t) if t.exited.is_none() => t.kill(),
                        _ => quit(s.exit_code()),
                    }
                }
                "back" => {
                    let w = win.clone();
                    self.term_move(host, "back");
                    if self.windows.len() > 1 && self.windows.contains_key(&w) { self.close_window(&w); }
                }
                _ => {}
            },
            "result" => self.result(&win, v["seq"].as_u64().unwrap_or(0), v["result"].clone()),
            "state" => {
                // which panes this window has now
                let mut mine = BTreeMap::new();
                for p in v["state"]["panes"].as_array().into_iter().flatten() {
                    if let Some(id) = p["id"].as_str() {
                        mine.insert(id.to_string(), (win.clone(), p["kind"].as_str().unwrap_or("").to_string()));
                    }
                }
                let before: Vec<_> = self.owners.iter().filter(|(_, (w, _))| *w == win).map(|(p, x)| (p.clone(), x.clone())).collect();
                let now: Vec<_> = mine.iter().map(|(p, x)| (p.clone(), x.clone())).collect();
                if before != now {
                    self.owners.retain(|_, (w, _)| *w != win);
                    self.owners.extend(mine);
                    self.broadcast_panes();
                }
            }
            "history" => {
                let mut entry = v["entry"].clone();
                entry["window"] = json!(win);
                // other windows' lists mark what was opened here as visited
                for (id, w) in &self.windows {
                    if *id != win && w.ready {
                        w.surface.call("adhoc.visited", &json!([entry]));
                    }
                }
                self.history.push_back(entry);
                if self.history.len() > 1000 {
                    self.history.pop_front();
                }
            }
            "relay" => {
                // a call on a pane that lives in another window
                let Some(owner) = v["pane"].as_str().and_then(|p| self.owner(p)) else { return };
                self.call(&owner, "adhoc.relayed", json!([v["pane"], v["method"], v["args"]]));
            }
            "tearoff" => {
                // the user moves a pane into a new window of its own
                let Some(p) = v["pane"].as_str().map(String::from) else { return };
                if self.owner(&p).is_none() { return }
                if let Some(w) = self.open_window(host) {
                    self.move_pane(&p, &w, None);
                }
            }
            "svc" => {
                // A pane's form, submitted to a service Claude runs in the container.
                let (dir, panes, proxy) = (self.socket.parent().map(|p| p.to_path_buf()), self.panes.clone(), self.proxy.clone());
                let (id, name, values) = (v["id"].clone(), v["name"].as_str().unwrap_or("").to_string(), v["values"].clone());
                std::thread::spawn(move || {
                    let result = match dir {
                        Some(d) => api::call_service(&d, &name, &values, &panes),
                        None => json!({"error": "no socket directory"}),
                    };
                    let _ = proxy.send_event(UserEvent::Service(win, id, result));
                });
            }
            "export" => {
                // A download the user asked for, made by the worker that owns MuPDF.
                let _ = self.job_tx.send(Job::Export(win.clone(), v["id"].clone(), v["request"].clone(), self.web));
            }
            "files-pick" => {
                // the Files pane's "Add files…": a native dialog, then copied off the event loop
                let Some(w) = self.windows.get(&win) else { return };
                let folders = v["folders"].as_bool().unwrap_or(false);
                let req = json!({"kind": if folders { "folders" } else { "files" },
                                 "title": if folders { "Give your agent folders (not discovery documents)" } else { "Give your agent files (not discovery documents)" }});
                let paths = w.surface.pick(&req);
                let (root, id) = (self.matter.lock().unwrap().root.clone(), v["id"].clone());
                self.off_loop(win, "adhoc.filesDone", move || {
                    let r = if paths.is_empty() { json!({"added": [], "errors": []}) } else { files::add(&root, &paths) };
                    json!([id, r])
                });
            }
            "files-act" => {
                // save a copy to Downloads, remove, or show the folder: the user's, from the Files pane
                let (root, id) = (self.matter.lock().unwrap().root.clone(), v["id"].clone());
                let [op, kind, name] = [&v["op"], &v["kind"], &v["name"]].map(|x| x.as_str().unwrap_or("").to_string());
                // a copy to keep: in a browser, to its downloads
                let browser = self.web && op == "save";
                self.off_loop(win, "adhoc.filesDone", move || {
                    json!([id, if browser { files::download(&root, &kind, &name) } else { files::act(&root, &op, &kind, &name) }])
                });
            }
            "open-pane" => {
                // the overview's rows (#111): a page, list or the like, drawn by the host tool
                let (root, panes, cmd) = (self.matter.lock().unwrap().root.clone(), self.panes.clone(), self.annotate.clone());
                let (id, args) = (v["id"].clone(), strings(&v["args"]));
                self.off_loop(win, "adhoc.openPaneReady", move || json!([id, api::host_pane(cmd.as_deref(), &root, "open-pane", &args, &panes)]));
            }
            "meta-pane" => {
                // a "list parts" link: the host tool lists a metadocument's parts, off the event loop
                let (root, panes, cmd) = (self.matter.lock().unwrap().root.clone(), self.panes.clone(), self.annotate.clone());
                let (id, args) = (v["id"].clone(), strings(&v["args"]));
                self.off_loop(win, "adhoc.metaPaneReady", move || json!([id, api::meta_pane(cmd.as_deref(), &root, &args, &panes)]));
            }
            "usage-pane" => {
                // the ☰ menu's Usage: the host tool reads the matter's audit log (usage.py)
                let (root, panes, cmd) = (self.matter.lock().unwrap().root.clone(), self.panes.clone(), self.annotate.clone());
                let id = v["id"].clone();
                self.off_loop(win, "adhoc.usagePaneReady", move || {
                    json!([id, api::host_pane(cmd.as_deref(), &root, "usage", &["--pane".to_string()], &panes)])
                });
            }
            "worker-start" => {
                // a map's worker, started by the user's click (workers.rs)
                let root = self.matter.lock().unwrap().root.clone();
                // a lookup writes for the user who asked (worker.py: requested_by)
                let mut v = v.clone();
                v["user"] = json!(self.user);
                let r = self.workers.start(self.annotate.as_deref(), &root, &v, self.proxy.clone());
                self.call(&win, "adhoc.workerStarted", json!([v["pane"], r]));
            }
            "worker-stop" => {
                let r = self.workers.stop(v["key"].as_str().unwrap_or(""));
                self.call(&win, "adhoc.workerStarted", json!([v["pane"], r]));
            }
            "worker-list" => {
                let r = json!(self.workers.list());
                self.call(&win, "adhoc.workersAtWork", json!([r]));
            }
            "annotate" => {
                // The user's own tags and notes, written as the user by the host tool.
                let result = api::annotate(self.annotate.as_deref(), &self.matter.lock().unwrap().root, &self.user, &v["request"]);
                self.call(&win, "adhoc.annotated", json!([v["id"], result]));
            }
            _ => {}
        }
    }
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array().into_iter().flatten().filter_map(|x| x.as_str().map(String::from)).collect()
}
