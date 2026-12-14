//! adhoc-viewer: shows one matter's documents. Launched on the host by the
//! connect mechanism, never by Claude. Claude drives it through a small API
//! on a Unix socket, or on Windows and macOS a port with a token (`view`
//! CLI in the container; see endpoint.rs).
//!
//! Each window is one web view running the viewer's own code (shell/), with
//! its own panes. The host routes each API command to the window that has
//! the pane it names (else the one the user last focused), merges state
//! from all of them, and relays calls between panes in different windows,
//! so a list in one window can drive a document pane in another.
//! Document pages are rendered natively by MuPDF and served as images; all
//! other HTML (presentations, pages, lists, Claude's panes) is shown in
//! sandboxed iframes where no script can run.
//!
//! With `--run`, the viewer is also the session's terminal (term.rs): it runs
//! the session's command on a pseudo-terminal and shows it beside the
//! documents or in a window of its own, for when `adhoc open` was started
//! without a terminal (from the launcher, `--launcher`: launcher.rs).
//!
//! The viewer itself is app.rs; it is shown by a front end: native windows
//! (desktop.rs, the `desktop` feature), or a browser (web.rs, `--listen`, the
//! `web` feature), each tab a window.

mod api;
mod app;
mod chrono;
mod endpoint;
mod matter;
mod overview;
mod export;
mod files;
#[cfg(feature = "desktop")]
mod desktop;
#[cfg(feature = "desktop")]
mod launcher;
#[cfg(feature = "web")]
mod web;
mod term;
mod agent;
mod workers;
mod protocol;
mod render;

pub use app::UserEvent;
use matter::Matter;
use protocol::Panes;
use serde_json::json;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

struct Args {
    matter: PathBuf,
    socket: Option<PathBuf>,
    user: String,
    annotate: Option<String>,
    /// the session's command, run in the viewer's own terminal
    run: Vec<String>,
    /// shown in the terminal before the command starts
    banner: String,
    /// where the terminal starts: "beside" the documents, or in a "window" of its own
    dock: String,
    /// the session's agent: "claude" (terminal) or "opencode" (chat pane)
    agent: String,
    launcher: bool,
    /// `locate` in the API: where things are on screen, for scripted screenshots (tools/screenshots)
    test_hooks: bool,
    /// a pane to open beside the overview when a window starts: `open-pane`'s WHAT and REF
    open: Vec<String>,
    /// in a browser: the address to serve on (web.rs), and the link's token
    listen: Option<String>,
    token: Option<String>,
}

fn args() -> Result<Args, String> {
    let mut a = Args { matter: PathBuf::new(), socket: None, user: std::env::var("USER").or_else(|_| std::env::var("USERNAME")).unwrap_or("user".into()), annotate: None,
                      run: vec![], banner: String::new(), dock: "beside".into(), agent: "claude".into(), launcher: false, test_hooks: false,
                      open: vec![], listen: None, token: std::env::var("ADHOC_WEB_TOKEN").ok().filter(|t| !t.is_empty()) };
    let mut it = std::env::args().skip(1);
    while let Some(x) = it.next() {
        match x.as_str() {
            "--matter" => a.matter = it.next().ok_or("--matter needs a path")?.into(),
            "--socket" => a.socket = Some(it.next().ok_or("--socket needs a path")?.into()),
            "--user" => a.user = it.next().ok_or("--user needs an id")?,
            "--annotate" => a.annotate = Some(it.next().ok_or("--annotate needs a command")?),
            "--banner" => a.banner = it.next().ok_or("--banner needs text")?,
            "--launcher" => a.launcher = true,
            "--test-hooks" => a.test_hooks = true,
            "--open" => {
                let what = it.next().ok_or("--open needs what and a reference, such as: about entity:ID")?;
                let r = it.next().ok_or("--open needs what and a reference, such as: about entity:ID")?;
                a.open = vec![what, r];
            }
            "--dock" => a.dock = it.next().ok_or("--dock needs beside or window")?,
            "--agent" => a.agent = it.next().ok_or("--agent needs claude or opencode")?,
            "--listen" => a.listen = Some(it.next().ok_or("--listen needs an address, such as 127.0.0.1:8080")?),
            "--token" => a.token = Some(it.next().ok_or("--token needs a token")?),
            "--run" => { a.run = it.by_ref().collect(); }
            "-h" | "--help" => {
                println!("adhoc-viewer --matter <dir> [--socket <path>] [--user <id>] [--annotate <cmd>] [--banner <text>] [--open <what> <ref>] [--agent claude|opencode] [--test-hooks] [--listen <addr> [--token <t>]] [--run <command>…]\n\
                          adhoc-viewer --launcher --annotate <adhoc command>");
                std::process::exit(0);
            }
            _ => return Err(format!("unknown argument {}", x)),
        }
    }
    if a.matter.as_os_str().is_empty() && !a.launcher {
        return Err("--matter is required".into());
    }
    if a.agent != "claude" && a.agent != "opencode" {
        return Err("--agent needs claude or opencode".into());
    }
    Ok(a)
}

fn main() {
    let a = match args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{}", json!({"error": e}));
            std::process::exit(2);
        }
    };
    if a.launcher {
        #[cfg(feature = "desktop")]
        launcher::run(a.annotate.unwrap_or_default());
        #[cfg(not(feature = "desktop"))]
        fail("this viewer was built without the desktop: no launcher");
    }
    let matter = match Matter::open(&a.matter) {
        Ok(mut m) => {
            // the same host tool writes the user's annotations and fetches a limited copy's originals
            m.fetch_cmd = Some(matter::command_parts(a.annotate.as_deref().unwrap_or("adhoc")));
            Arc::new(Mutex::new(m))
        }
        Err(e) => fail(&e),
    };
    let panes: Panes = Arc::new(Mutex::new(HashMap::new()));
    let socket = a.socket.clone().unwrap_or_else(|| api::default_socket(&matter.lock().unwrap().root));
    let root_name = a.matter.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
    let c = app::Config {
        matter, panes, socket, user: a.user, annotate: a.annotate, run: a.run, banner: a.banner, agent: a.agent,
        test_hooks: a.test_hooks, open: a.open, title: format!("adhocdocs: {}", root_name), web: a.listen.is_some(),
    };
    match a.listen {
        #[cfg(feature = "web")]
        Some(addr) => web::run(c, &addr, a.token),
        #[cfg(not(feature = "web"))]
        Some(_) => fail("this viewer was built without the web front end: no --listen"),
        #[cfg(feature = "desktop")]
        None => desktop::run(c, &a.dock),
        #[cfg(not(feature = "desktop"))]
        None => fail("this viewer was built without the desktop: give --listen"),
    }
}

fn fail(e: &str) -> ! {
    eprintln!("{}", json!({"error": e}));
    std::process::exit(2)
}
