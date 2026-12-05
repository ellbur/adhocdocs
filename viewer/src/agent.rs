//! The viewer's connection to an OpenCode session.
//!
//! `opencode serve` runs inside the session container on loopback. The host
//! reaches it over `svc-opencode.sock` in the session's socket directory
//! (or, on Windows and macOS, through the bridge's `svc.endpoint`), with
//! HTTP Basic auth. The password is generated per session on the host and
//! never enters JavaScript.
//!
//! This module has two jobs:
//!
//! - a background thread subscribes to `GET /api/event` (SSE) and forwards
//!   each event to the window's chat pane through the event loop;
//! - chat actions (list/create sessions, fetch messages, send a prompt,
//!   interrupt) are ordinary HTTP requests on the same transport.
//!
//! It uses only the standard library plus the existing endpoint transport;
//! no HTTP client dependency is added.

use crate::endpoint;
use crate::UserEvent;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use tao::event_loop::EventLoopProxy;

pub struct Agent {
    pub dir: PathBuf,
    pub password: String,
    started: bool,
}

impl Agent {
    pub fn new(dir: PathBuf, password: String) -> Agent {
        Agent { dir, password, started: false }
    }

    /// Start the event stream once; it reconnects until the viewer exits.
    pub fn start(&mut self, proxy: EventLoopProxy<UserEvent>, win: String) {
        if self.started {
            return;
        }
        self.started = true;
        let (dir, password) = (self.dir.clone(), self.password.clone());
        std::thread::spawn(move || run(dir, password, proxy, win));
    }
}

fn auth(password: &str) -> String {
    use base64::Engine;
    let raw = format!("opencode:{}", password);
    format!("Basic {}", base64::engine::general_purpose::STANDARD.encode(raw))
}

fn parse_status(line: &str) -> u16 {
    line.split_whitespace().nth(1).and_then(|s| s.parse().ok()).unwrap_or(0)
}

/// Read one chunk's payload into `out`; false at the end of the body.
fn read_chunk(r: &mut impl BufRead, out: &mut Vec<u8>) -> Result<bool, String> {
    let mut line = String::new();
    if r.read_line(&mut line).map_err(|e| e.to_string())? == 0 {
        return Ok(false);
    }
    let size = usize::from_str_radix(line.trim().split(';').next().unwrap_or(""), 16)
        .map_err(|_| format!("bad chunk size: {:?}", line))?;
    if size == 0 {
        // consume optional trailers
        loop {
            line.clear();
            if r.read_line(&mut line).map_err(|e| e.to_string())? == 0
                || line == "\r\n" || line == "\n" {
                break;
            }
        }
        return Ok(false);
    }
    let start = out.len();
    out.resize(start + size, 0);
    r.read_exact(&mut out[start..]).map_err(|e| e.to_string())?;
    let mut crlf = [0u8; 2];
    r.read_exact(&mut crlf).map_err(|e| e.to_string())?;
    Ok(true)
}

/// Read an HTTP response's head and body from a buffered stream.
fn read_response(r: &mut impl BufRead) -> Result<(u16, Vec<u8>), String> {
    let status;
    let mut chunked = false;
    let mut length = None;
    let mut line = String::new();
    if r.read_line(&mut line).map_err(|e| e.to_string())? == 0 {
        return Err("no response".into());
    }
    status = parse_status(&line);
    loop {
        line.clear();
        if r.read_line(&mut line).map_err(|e| e.to_string())? == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        let lower = line.to_ascii_lowercase();
        if lower.starts_with("transfer-encoding:") && lower.contains("chunked") {
            chunked = true;
        } else if lower.starts_with("content-length:") {
            length = line.split(':').nth(1).and_then(|v| v.trim().parse::<usize>().ok());
        }
    }
    let mut body = Vec::new();
    if chunked {
        while read_chunk(r, &mut body)? {}
    } else if let Some(n) = length {
        body.resize(n, 0);
        r.read_exact(&mut body).map_err(|e| e.to_string())?;
    } else {
        r.read_to_end(&mut body).map_err(|e| e.to_string())?;
    }
    Ok((status, body))
}

/// One HTTP request to the session's OpenCode server. Returns
/// `{status, data}` (2xx) or `{status, error}`; transport failures have
/// status 0. The body is parsed as JSON when possible.
pub fn request(dir: &Path, password: &str, method: &str, path: &str, body: Option<Value>) -> Value {
    let fail = |e: String| json!({"status": 0, "error": e});
    let mut stream = match endpoint::connect_service(dir, "opencode") {
        Ok(s) => s,
        Err(e) => return fail(format!("opencode is not reachable: {}", e)),
    };
    let payload = body.map(|v| serde_json::to_vec(&v).unwrap_or_default()).unwrap_or_default();
    let mut head = format!(
        "{} {} HTTP/1.1\r\nHost: localhost\r\nAuthorization: {}\r\nAccept: application/json\r\nAccept-Encoding: identity\r\nConnection: close\r\n",
        method, path, auth(password));
    if method == "POST" || method == "PUT" || method == "PATCH" {
        head.push_str("Content-Type: application/json\r\n");
        head.push_str(&format!("Content-Length: {}\r\n", payload.len()));
    }
    head.push_str("\r\n");
    if let Err(e) = stream.write_all(head.as_bytes()).and_then(|_| stream.write_all(&payload)).and_then(|_| stream.flush()) {
        return fail(format!("could not send to opencode: {}", e));
    }
    let mut reader = BufReader::new(stream);
    let (status, bytes) = match read_response(&mut reader) {
        Ok(r) => r,
        Err(e) => return fail(format!("could not read opencode's answer: {}", e)),
    };
    let data = if bytes.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&bytes).unwrap_or_else(|_| json!(String::from_utf8_lossy(&bytes).to_string()))
    };
    if (200..300).contains(&status) {
        json!({"status": status, "data": data})
    } else {
        json!({"status": status, "error": data})
    }
}

// -- server-sent events ---------------------------------------------------------------

#[derive(Default)]
struct Sse {
    buf: Vec<u8>,
    data: Vec<String>,
}

impl Sse {
    /// Add bytes from the stream; return every complete event in them.
    fn push(&mut self, bytes: &[u8]) -> Vec<Value> {
        self.buf.extend_from_slice(bytes);
        let mut events = vec![];
        while let Some(at) = self.buf.iter().position(|&b| b == b'\n') {
            let mut line: Vec<u8> = self.buf.drain(..=at).collect();
            line.pop();                       // \n
            if line.last() == Some(&b'\r') { line.pop(); }
            if line.is_empty() {
                if let Some(ev) = self.dispatch() { events.push(ev); }
                continue;
            }
            if line.starts_with(b":") { continue; }       // comment / heartbeat
            if let Some(rest) = line.strip_prefix(b"data:") {
                let rest = rest.strip_prefix(b" ").unwrap_or(rest);
                self.data.push(String::from_utf8_lossy(rest).to_string());
            }
        }
        events
    }

    fn dispatch(&mut self) -> Option<Value> {
        if self.data.is_empty() {
            return None;
        }
        let text = std::mem::take(&mut self.data).join("\n");
        Some(serde_json::from_str(&text).unwrap_or_else(|_| json!({"type": "adhoc.unparsed", "data": text})))
    }
}

fn open_events(dir: &Path, password: &str) -> Result<(BufReader<Box<dyn endpoint::Stream>>, bool), String> {
    let mut stream = endpoint::connect_service(dir, "opencode").map_err(|e| e.to_string())?;
    let req = format!(
        "GET /api/event HTTP/1.1\r\nHost: localhost\r\nAuthorization: {}\r\nAccept: text/event-stream\r\nAccept-Encoding: identity\r\nCache-Control: no-cache\r\nConnection: close\r\n\r\n",
        auth(password));
    stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;
    stream.flush().map_err(|e| e.to_string())?;
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line).map_err(|e| e.to_string())?;
    if parse_status(&line) != 200 {
        return Err(format!("event stream: {}", line.trim()));
    }
    let mut chunked = false;
    loop {
        line.clear();
        if reader.read_line(&mut line).map_err(|e| e.to_string())? == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        let lower = line.to_ascii_lowercase();
        if lower.starts_with("transfer-encoding:") && lower.contains("chunked") {
            chunked = true;
        }
    }
    Ok((reader, chunked))
}

fn send(proxy: &EventLoopProxy<UserEvent>, win: &str, event: Value) {
    let _ = proxy.send_event(UserEvent::AgentEvent(win.to_string(), event));
}

/// Wait for the server, then follow its event stream, reconnecting as needed.
fn run(dir: PathBuf, password: String, proxy: EventLoopProxy<UserEvent>, win: String) {
    loop {
        // `opencode serve` starts after its relays; wait until it answers.
        let info = loop {
            let r = request(&dir, &password, "GET", "/api/info", None);
            if r["status"].as_u64() == Some(200) {
                break r;
            }
            send(&proxy, &win, json!({"type": "adhoc.status",
                                      "data": {"state": "starting", "error": r["error"]}}));
            std::thread::sleep(Duration::from_millis(500));
        };
        send(&proxy, &win, json!({"type": "adhoc.ready", "data": info["data"]}));
        let (mut reader, chunked) = match open_events(&dir, &password) {
            Ok(x) => x,
            Err(e) => {
                send(&proxy, &win, json!({"type": "adhoc.status", "data": {"state": "reconnecting", "error": e}}));
                std::thread::sleep(Duration::from_secs(1));
                continue;
            }
        };
        send(&proxy, &win, json!({"type": "adhoc.connection", "data": {"state": "connected"}}));
        let mut sse = Sse::default();
        if chunked {
            loop {
                let mut out = Vec::new();
                match read_chunk(&mut reader, &mut out) {
                    Ok(true) => {
                        for ev in sse.push(&out) { send(&proxy, &win, ev); }
                    }
                    _ => break,
                }
            }
        } else {
            let mut buf = vec![0u8; 65536];
            loop {
                match reader.read(&mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => {
                        for ev in sse.push(&buf[..n]) { send(&proxy, &win, ev); }
                    }
                }
            }
        }
        for ev in sse.push(b"\n\n") { send(&proxy, &win, ev); }
        send(&proxy, &win, json!({"type": "adhoc.connection", "data": {"state": "reconnecting"}}));
        std::thread::sleep(Duration::from_secs(1));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_sse_across_chunks_and_ignores_heartbeats() {
        let mut sse = Sse::default();
        assert!(sse.push(b": heartbeat\n\n").is_empty());
        let ev = sse.push(b"data: {\"type\":\"session.text.delta\",\"data\":").into_iter()
            .chain(sse.push(b"{\"delta\":\"hi\"}}\n\n")).collect::<Vec<_>>();
        assert_eq!(ev.len(), 1);
        assert_eq!(ev[0]["data"]["delta"], "hi");
    }

    #[test]
    fn parses_status_and_request_path() {
        assert_eq!(parse_status("HTTP/1.1 200 OK\r"), 200);
        assert_eq!(parse_status("HTTP/1.1 404 Not Found\r"), 404);
    }
}