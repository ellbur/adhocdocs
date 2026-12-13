//! The viewer in a browser (`--listen ADDR`): the same shell, served over
//! HTTP, each tab a window. The shell's URLs are answered by the app's
//! worker, as a native web view's adhoc: requests are; what a native window
//! does through its web view (the shell's messages, the viewer's calls into
//! it) goes over one WebSocket per tab, `/ws` (shell/web.js on the other end).
//!
//! For one person's viewer at a time, reached by a link: with a token
//! (`--token`, or ADHOC_WEB_TOKEN), the first visit is `/?token=…`, which
//! leaves a cookie and nothing else is answered without it. Only GET, and
//! the WebSocket only from the page's own origin.

use crate::app::{self, App, Config, Job, NoWindows, Proxy, Remote, UserEvent};
use crate::protocol::{self, Response};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::collections::BTreeSet;
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;
use tungstenite::protocol::{Role, WebSocket};
use tungstenite::Message;

const WEB_JS: &str = include_str!("../shell/web.js");
const COOKIE: &str = "adhoc_viewer";

/// The most a request's head may take.
const MAX_HEAD: usize = 32 * 1024;

pub fn run(c: Config, listen: &str, token: Option<String>) -> ! {
    let listener = match TcpListener::bind(listen) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("{}", serde_json::json!({"error": format!("can't listen on {}: {}", listen, e)}));
            std::process::exit(2);
        }
    };
    let (tx, rx) = mpsc::channel::<UserEvent>();
    let proxy = {
        let tx = Mutex::new(tx);
        Proxy::new(move |e| tx.lock().unwrap().send(e).is_ok())
    };
    let mut app: App = app::start(c, proxy.clone());
    eprintln!("{}", serde_json::json!({"viewer": "web", "listening": listener.local_addr().map(|a| a.to_string()).unwrap_or_default()}));

    let server = Arc::new(Server { job_tx: Mutex::new(app.job_tx.clone()), proxy, token, tabs: Mutex::new(BTreeSet::new()) });
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let server = server.clone();
            std::thread::spawn(move || server.connection(stream));
        }
    });
    for ev in rx {
        app.event(&mut NoWindows, ev);
    }
    app::quit(0)
}

struct Server {
    job_tx: Mutex<mpsc::Sender<Job>>,
    proxy: Proxy,
    token: Option<String>,
    /// the tabs connected now, each a window (w1, w2, …): a reloaded tab is w1 again,
    /// so its panes keep short names (p1, not w2-p1)
    tabs: Mutex<BTreeSet<u64>>,
}

/// A request's head: what the viewer needs of it.
struct Head {
    method: String,
    path: String,
    query: String,
    headers: Vec<(String, String)>,
}

impl Head {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v.as_str())
    }
    /// Whether the page asking is the viewer's own (a page elsewhere can't use the
    /// cookie to drive the viewer). Its host is `Host`, or, behind a proxy that
    /// rewrites that (a sprite's URL arrives as `Host: relay.sprites.dev`), the
    /// `X-Forwarded-Host` the proxy sets. A page can't set either on a WebSocket.
    fn same_origin(&self) -> bool {
        let Some((_, origin)) = self.header("origin").and_then(|o| o.split_once("://")) else { return false };
        let forwarded = self.header("x-forwarded-host").and_then(|h| h.split(',').next()).map(str::trim);
        self.header("host") == Some(origin) || forwarded.is_some_and(|h| !h.is_empty() && h == origin)
    }
    fn cookie(&self, name: &str) -> Option<&str> {
        self.header("cookie")?.split(';').filter_map(|c| c.trim().split_once('=')).find(|(k, _)| *k == name).map(|(_, v)| v)
    }
    fn param(&self, name: &str) -> Option<String> {
        self.query.split('&').filter_map(|p| p.split_once('=')).find(|(k, _)| *k == name)
            .map(|(_, v)| percent_encoding::percent_decode_str(v).decode_utf8_lossy().into_owned())
    }
}

/// Read a request's head; what was read past it (a WebSocket's first frames) comes back too.
fn read_head(stream: &mut TcpStream) -> Option<(Head, Vec<u8>)> {
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];
    loop {
        let n = stream.read(&mut chunk).ok()?;
        if n == 0 {
            return None;
        }
        buf.extend_from_slice(&chunk[..n]);
        let mut headers = [httparse::EMPTY_HEADER; 64];
        let mut req = httparse::Request::new(&mut headers);
        match req.parse(&buf) {
            Ok(httparse::Status::Complete(len)) => {
                let target = req.path.unwrap_or("/");
                let (path, query) = target.split_once('?').unwrap_or((target, ""));
                let head = Head {
                    method: req.method.unwrap_or("").to_string(),
                    path: path.to_string(),
                    query: query.to_string(),
                    headers: req.headers.iter().map(|h| (h.name.to_string(), String::from_utf8_lossy(h.value).into_owned())).collect(),
                };
                return Some((head, buf[len..].to_vec()));
            }
            Ok(httparse::Status::Partial) if buf.len() < MAX_HEAD => continue,
            _ => return None,
        }
    }
}

fn write_response(stream: &mut TcpStream, status: u16, headers: &[(&str, String)], body: &[u8]) {
    let reason = match status { 200 => "OK", 302 => "Found", 403 => "Forbidden", 404 => "Not Found", 405 => "Method Not Allowed", _ => "" };
    let mut head = format!("HTTP/1.1 {} {}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\
                            X-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n", status, reason, body.len());
    for (k, v) in headers {
        head.push_str(&format!("{}: {}\r\n", k, v));
    }
    head.push_str("\r\n");
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

/// Compare without stopping at the first difference.
fn same(a: &str, b: &str) -> bool {
    a.len() == b.len() && a.bytes().zip(b.bytes()).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

impl Server {
    fn allowed(&self, h: &Head) -> bool {
        match &self.token {
            None => true,
            Some(t) => h.cookie(COOKIE).is_some_and(|c| same(c, t)),
        }
    }

    fn connection(&self, mut stream: TcpStream) {
        let _ = stream.set_nodelay(true);
        let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
        let Some((head, rest)) = read_head(&mut stream) else { return };
        if head.method != "GET" {
            return write_response(&mut stream, 405, &[("Allow", "GET".into())], b"");
        }
        // the link: /?token=… leaves the cookie, and goes to the viewer
        if let (Some(t), Some(given)) = (&self.token, head.param("token")) {
            if !same(&given, t) {
                return write_response(&mut stream, 403, &[], b"This link isn't the viewer's.");
            }
            let cookie = format!("{}={}; Path=/; HttpOnly; SameSite=Strict", COOKIE, t);
            return write_response(&mut stream, 302, &[("Location", "/".into()), ("Set-Cookie", cookie)], b"");
        }
        if !self.allowed(&head) {
            return write_response(&mut stream, 403, &[("Content-Type", "text/plain".into())],
                                  b"Open the viewer from its link.");
        }
        match head.path.as_str() {
            "/ws" => self.socket(stream, &head, rest),
            "/web.js" => write_response(&mut stream, 200, &[("Content-Type", "text/javascript".into())], WEB_JS.as_bytes()),
            _ => {
                let r = self.request(&head.path, &head.query);
                let mut body = r.body;
                if r.status == 200 && (head.path == "/" || head.path == "/index.html") {
                    // the shell's page, with what a browser needs first
                    let page = String::from_utf8_lossy(&body).replacen("<head>", "<head>\n<script src=\"/web.js\"></script>", 1);
                    body = page.into_bytes();
                }
                let mut headers = vec![("Content-Type", r.mime.to_string())];
                if r.csp {
                    headers.push(("Content-Security-Policy", protocol::CSP.to_string()));
                }
                write_response(&mut stream, r.status, &headers, &body);
            }
        }
    }

    /// One of the shell's URLs, answered by the app's worker.
    fn request(&self, path: &str, query: &str) -> Response {
        let (tx, rx) = mpsc::channel();
        let respond = Box::new(move |r: Response| { let _ = tx.send(r); });
        let _ = self.job_tx.lock().unwrap().send(Job::Request(path.to_string(), query.to_string(), respond));
        rx.recv().unwrap_or(Response { status: 500, mime: "text/plain", body: b"the viewer is closing".to_vec(), csp: false })
    }

    /// A tab's WebSocket: its shell's messages in, the viewer's calls out.
    fn socket(&self, mut stream: TcpStream, head: &Head, rest: Vec<u8>) {
        let Some(key) = head.header("sec-websocket-key").filter(|_| head.same_origin()) else {
            return write_response(&mut stream, 403, &[], b"");
        };
        let accept = tungstenite::handshake::derive_accept_key(key.as_bytes());
        let reply = format!("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {}\r\n\r\n", accept);
        if stream.write_all(reply.as_bytes()).is_err() {
            return;
        }
        // reads wait briefly, so the same thread sends the viewer's calls between them
        let _ = stream.set_read_timeout(Some(Duration::from_millis(10)));
        let mut ws = WebSocket::from_partially_read(stream, rest, Role::Server, None);
        let n = {
            let mut tabs = self.tabs.lock().unwrap();
            let n = (1..).find(|n| !tabs.contains(n)).unwrap();
            tabs.insert(n);
            n
        };
        let win = format!("w{}", n);
        let (out_tx, out_rx) = mpsc::channel::<String>();
        if self.proxy.send_event(UserEvent::Opened(win.clone(), Remote(out_tx))).is_ok() {
            self.tab(&mut ws, &win, out_rx);
        }
        // told before the number is free again, so the app sees this tab go before another takes it
        let _ = self.proxy.send_event(UserEvent::Closed(win));
        self.tabs.lock().unwrap().remove(&n);
    }

    fn tab(&self, ws: &mut WebSocket<TcpStream>, win: &str, out_rx: mpsc::Receiver<String>) {
        // a quiet tab is pinged now and then, so a proxy in front doesn't take it for gone
        let mut sent = std::time::Instant::now();
        'tab: loop {
            match ws.read() {
                Ok(Message::Text(t)) => {
                    if self.proxy.send_event(UserEvent::Ipc(win.to_string(), t.as_str().to_string())).is_err() { break }
                }
                Ok(Message::Close(_)) => break,
                Ok(_) => {}
                Err(tungstenite::Error::Io(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
                Err(_) => break,
            }
            loop {
                match out_rx.try_recv() {
                    Ok(s) => {
                        if ws.send(Message::text(s)).is_err() { break 'tab }
                        sent = std::time::Instant::now();
                    }
                    Err(mpsc::TryRecvError::Empty) => break,
                    Err(mpsc::TryRecvError::Disconnected) => break 'tab,
                }
            }
            if sent.elapsed() > Duration::from_secs(20) {
                if ws.send(Message::Ping(Default::default())).is_err() { break }
                sent = std::time::Instant::now();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A server as run() makes one, with its events kept for the test, and a
    /// worker that answers every URL with the path it was asked.
    fn server(token: Option<&str>) -> (std::net::SocketAddr, mpsc::Receiver<UserEvent>) {
        let (ev_tx, ev_rx) = mpsc::channel();
        let ev_tx = Mutex::new(ev_tx);
        let (job_tx, job_rx) = mpsc::channel::<Job>();
        std::thread::spawn(move || {
            for job in job_rx {
                if let Job::Request(path, _, respond) = job {
                    let body = if path == "/" { b"<html><head></head></html>".to_vec() } else { path.into_bytes() };
                    respond(Response { status: 200, mime: "text/html", body, csp: false });
                }
            }
        });
        let s = Arc::new(Server {
            job_tx: Mutex::new(job_tx),
            proxy: Proxy::new(move |e| ev_tx.lock().unwrap().send(e).is_ok()),
            token: token.map(String::from),
            tabs: Mutex::new(BTreeSet::new()),
        });
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let s = s.clone();
                std::thread::spawn(move || s.connection(stream));
            }
        });
        (addr, ev_rx)
    }

    fn get(addr: std::net::SocketAddr, req: &str) -> String {
        let mut s = TcpStream::connect(addr).unwrap();
        s.write_all(req.as_bytes()).unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).unwrap();
        out
    }

    #[test]
    fn the_link_leaves_a_cookie_and_nothing_is_answered_without_it() {
        let (addr, _ev) = server(Some("s3cret"));
        assert!(get(addr, "GET /api/docs HTTP/1.1\r\nHost: x\r\n\r\n").starts_with("HTTP/1.1 403"));
        assert!(get(addr, "GET /?token=wrong HTTP/1.1\r\nHost: x\r\n\r\n").starts_with("HTTP/1.1 403"));
        let r = get(addr, "GET /?token=s3cret HTTP/1.1\r\nHost: x\r\n\r\n");
        assert!(r.starts_with("HTTP/1.1 302") && r.contains("Set-Cookie: adhoc_viewer=s3cret; Path=/; HttpOnly; SameSite=Strict"), "{}", r);
        let r = get(addr, "GET /api/docs HTTP/1.1\r\nHost: x\r\nCookie: other=1; adhoc_viewer=s3cret\r\n\r\n");
        assert!(r.starts_with("HTTP/1.1 200") && r.ends_with("/api/docs"), "{}", r);
        assert!(get(addr, "POST /api/docs HTTP/1.1\r\nHost: x\r\nCookie: adhoc_viewer=s3cret\r\nContent-Length: 0\r\n\r\n").starts_with("HTTP/1.1 405"));
        // the shell's page loads web.js first
        let r = get(addr, "GET / HTTP/1.1\r\nHost: x\r\nCookie: adhoc_viewer=s3cret\r\n\r\n");
        assert!(r.contains("<head>\n<script src=\"/web.js\"></script>"), "{}", r);
    }

    #[test]
    fn the_origin_is_the_host_or_the_one_a_proxy_forwards() {
        let head = |h: &[(&str, &str)]| Head { method: "GET".into(), path: "/ws".into(), query: String::new(),
                                               headers: h.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect() };
        assert!(head(&[("Host", "a.example"), ("Origin", "https://a.example")]).same_origin());
        assert!(!head(&[("Host", "a.example"), ("Origin", "https://evil.example")]).same_origin());
        assert!(!head(&[("Host", "a.example")]).same_origin());
        // a sprite's proxy: Host is its own, the page's host is forwarded
        let sprite = [("Host", "relay.sprites.dev"), ("X-Forwarded-Host", "demo-1.sprites.app"), ("Origin", "https://demo-1.sprites.app")];
        assert!(head(&sprite).same_origin());
        assert!(!head(&[("Host", "relay.sprites.dev"), ("X-Forwarded-Host", "demo-1.sprites.app"), ("Origin", "https://evil.example")]).same_origin());
        assert!(!head(&[("Host", "relay.sprites.dev"), ("X-Forwarded-Host", ""), ("Origin", "https://")]).same_origin());
    }

    #[test]
    fn a_tab_is_a_window_over_its_websocket() {
        let (addr, ev) = server(Some("s3cret"));
        let url = format!("ws://{}/ws", addr);
        let request = |origin: &str| {
            let mut r = tungstenite::client::IntoClientRequest::into_client_request(url.as_str()).unwrap();
            r.headers_mut().insert("Origin", origin.parse().unwrap());
            r.headers_mut().insert("Cookie", "adhoc_viewer=s3cret".parse().unwrap());
            r
        };
        // a page elsewhere can't drive the viewer with the cookie
        let other = tungstenite::client::client(request("http://evil.example"), TcpStream::connect(addr).unwrap());
        assert!(other.is_err());

        let (mut ws, _) = tungstenite::client::client(request(&format!("http://{}", addr)), TcpStream::connect(addr).unwrap()).unwrap();
        let UserEvent::Opened(win, remote) = ev.recv_timeout(Duration::from_secs(5)).unwrap() else { panic!("not opened") };
        assert_eq!(win, "w1");
        // the shell's messages in
        ws.send(Message::text(r#"{"type":"ready"}"#)).unwrap();
        let UserEvent::Ipc(w, msg) = ev.recv_timeout(Duration::from_secs(5)).unwrap() else { panic!("no message") };
        assert_eq!((w.as_str(), msg.as_str()), ("w1", r#"{"type":"ready"}"#));
        // the viewer's calls out
        crate::app::Surface::call(&remote, "adhoc.command", &json!([1, {"cmd": "home"}]));
        let got: serde_json::Value = serde_json::from_str(ws.read().unwrap().to_text().unwrap()).unwrap();
        assert_eq!(got, json!({"f": "adhoc.command", "a": [1, {"cmd": "home"}]}));
        // the tab goes; its number is free for the next
        ws.close(None).unwrap();
        while let Ok(m) = ws.read() { if m.is_close() { break } }
        let UserEvent::Closed(w) = ev.recv_timeout(Duration::from_secs(5)).unwrap() else { panic!("not closed") };
        assert_eq!(w, "w1");
        drop(ws);
        let (_ws2, _) = tungstenite::client::client(request(&format!("http://{}", addr)), TcpStream::connect(addr).unwrap()).unwrap();
        let UserEvent::Opened(win, _) = ev.recv_timeout(Duration::from_secs(5)).unwrap() else { panic!("not opened") };
        assert_eq!(win, "w1");
    }
}
