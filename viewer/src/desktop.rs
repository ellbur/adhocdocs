//! The viewer on the desktop: each window a native window with a web view
//! running the shell, its URLs (adhoc:) answered by the app's worker.

use crate::app::{self, Config, Host, Job, Proxy, Surface, UserEvent};
use crate::protocol::{self, Response};
use crate::{files, launcher};
use serde_json::Value;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{mpsc, Mutex};
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy, EventLoopWindowTarget};
use tao::window::{Window, WindowBuilder, WindowId};
use wry::http::header::{CONTENT_SECURITY_POLICY, CONTENT_TYPE};
use wry::WebViewBuilder;

fn http_response(r: Response) -> wry::http::Response<Vec<u8>> {
    let mut b = wry::http::Response::builder().status(r.status).header(CONTENT_TYPE, r.mime);
    if r.csp {
        b = b.header(CONTENT_SECURITY_POLICY, protocol::CSP);
    }
    b.body(r.body).unwrap()
}

/// A native window and the web view in it.
struct Native {
    window: Window,
    webview: wry::WebView,
}

impl Surface for Native {
    fn call(&self, f: &str, args: &Value) {
        let args: Vec<String> = args.as_array().into_iter().flatten().map(|a| a.to_string()).collect();
        let _ = self.webview.evaluate_script(&format!("{}({})", f, args.join(", ")));
    }
    fn pick(&self, req: &Value) -> Vec<PathBuf> {
        launcher::pick(req, &self.window).into_iter().map(PathBuf::from).collect()
    }
}

/// Makes windows, during one turn of the event loop.
struct Windows<'a> {
    target: &'a EventLoopWindowTarget<UserEvent>,
    by_tao: &'a mut HashMap<WindowId, String>,
    proxy: &'a EventLoopProxy<UserEvent>,
}

impl Host for Windows<'_> {
    fn open_window(&mut self, id: &str, title: &str, size: (f64, f64), job_tx: &mpsc::Sender<Job>) -> Option<Box<dyn Surface>> {
        let window = WindowBuilder::new()
            .with_title(title)
            .with_inner_size(tao::dpi::LogicalSize::new(size.0, size.1))
            .build(self.target)
            .unwrap();
        let job_tx = Mutex::new(job_tx.clone());
        let (ipc_proxy, ipc_id) = (self.proxy.clone(), id.to_string());
        let (drag_proxy, drag_id) = (self.proxy.clone(), id.to_string());
        let builder = WebViewBuilder::new()
            .with_asynchronous_custom_protocol("adhoc".into(), move |_id, req, responder| {
                let path = req.uri().path().to_string();
                let q = req.uri().query().unwrap_or("").to_string();
                let respond = Box::new(move |r: Response| responder.respond(http_response(r)));
                let _ = job_tx.lock().unwrap().send(Job::Request(path, q, respond));
            })
            .with_ipc_handler(move |req| {
                let _ = ipc_proxy.send_event(UserEvent::Ipc(ipc_id.clone(), req.body().clone()));
            })
            // Files dropped from outside become loose files (files.rs), wherever they land: the shell
            // decides what that means there (the terminal types their paths). Anything else
            // dragged (text, a link) is left to the web view.
            .with_drag_drop_handler({
                let with_files = std::cell::Cell::new(false);      // the drag in progress carries files
                move |ev| {
                    let send = |kind, paths, at| { let _ = drag_proxy.send_event(UserEvent::Drag(drag_id.clone(), kind, paths, at)); };
                    match ev {
                        wry::DragDropEvent::Enter { paths, position } => {
                            with_files.set(!files::real_paths(&paths).is_empty());
                            if with_files.get() { send("over", vec![], position) }
                            false
                        }
                        wry::DragDropEvent::Over { position } => {
                            if with_files.get() { send("over", vec![], position) }
                            false
                        }
                        wry::DragDropEvent::Leave => {
                            if with_files.replace(false) { send("leave", vec![], (0, 0)) }
                            false
                        }
                        wry::DragDropEvent::Drop { paths, position } => {
                            with_files.set(false);
                            let real = files::real_paths(&paths);
                            if real.is_empty() { send("leave", vec![], position); return false }
                            send("drop", real, position);
                            true
                        }
                        _ => false,
                    }
                }
            })
            .with_navigation_handler(|url| url.starts_with("adhoc:") || url.starts_with("http://adhoc.localhost") || url == "about:blank")
            .with_new_window_req_handler(|_url, _features| wry::NewWindowResponse::Deny)
            .with_devtools(std::env::var("ADHOC_VIEWER_DEVTOOLS").is_ok())
            .with_url(if cfg!(windows) { "http://adhoc.localhost/" } else { "adhoc://localhost/" });
        #[cfg(not(any(target_os = "windows", target_os = "macos")))]
        let webview = {
            use tao::platform::unix::WindowExtUnix;
            use wry::WebViewBuilderExtUnix;
            builder.build_gtk(window.default_vbox().unwrap()).unwrap()
        };
        #[cfg(any(target_os = "windows", target_os = "macos"))]
        let webview = builder.build(&window).unwrap();
        self.by_tao.insert(window.id(), id.to_string());
        Some(Box::new(Native { window, webview }))
    }
}

pub fn run(c: Config, dock: &str) -> ! {
    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let tao_proxy = event_loop.create_proxy();
    let proxy = {
        let p = Mutex::new(tao_proxy.clone());
        Proxy::new(move |e| p.lock().unwrap().send_event(e).is_ok())
    };
    let mut app = app::start(c, proxy);
    let mut by_tao: HashMap<WindowId, String> = HashMap::new();
    {
        let mut host = Windows { target: &event_loop, by_tao: &mut by_tao, proxy: &tao_proxy };
        app.open_window(&mut host);
        if dock == "window" && app.term.is_some() {
            let title = format!("{}: {}", app.title, app.agent_label());
            if let Some(w) = app.open_window_as(&mut host, Some(title), (900.0, 860.0)) {
                let s = app.term.as_mut().unwrap();
                s.win = w.clone();
                s.alone = Some(w);
            }
            app.focused = "w1".into();
        }
    }

    event_loop.run(move |event, target, control_flow| {
        *control_flow = ControlFlow::Wait;
        let mut host = Windows { target, by_tao: &mut by_tao, proxy: &tao_proxy };
        match event {
            Event::WindowEvent { window_id, event: WindowEvent::CloseRequested, .. } => {
                let Some(w) = host.by_tao.get(&window_id).cloned() else { return };
                app.close_requested(&mut host, &w);
                if !app.windows.contains_key(&w) {
                    host.by_tao.remove(&window_id);
                }
            }
            Event::WindowEvent { window_id, event: WindowEvent::Focused(true), .. } => {
                // Claude's commands go to the window the user last looked at documents in
                if let Some(w) = host.by_tao.get(&window_id).filter(|w| app.term.as_ref().and_then(|s| s.alone.as_ref()) != Some(*w)) {
                    app.focused = w.clone();
                }
            }
            Event::UserEvent(ev) => app.event(&mut host, ev),
            _ => {}
        }
    })
}
