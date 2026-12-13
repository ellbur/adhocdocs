// The viewer in a browser (src/web.rs): what a native window does with its
// web view, done over a WebSocket. The shell's messages (window.ipc.postMessage)
// go to the viewer; the viewer's calls come back as {"f": "adhoc.command", "a": [...]},
// and only the shell's own entry points (adhoc.*, adhocTerm.*, adhocChat.*) are called.
// Loaded before the rest of the shell, so window.ipc is there when it starts.
(() => {
  const ENTRY = /^(adhoc|adhocTerm|adhocChat)\.([A-Za-z]+)$/;
  const queue = [];
  let ws = null;

  window.ipc = {
    postMessage(s) {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(s);
      else queue.push(s);
    },
  };

  function lost() {
    if (document.getElementById("web-lost")) return;
    const veil = document.createElement("div");
    veil.id = "web-lost";
    veil.innerHTML = '<div class="msg"><strong>The connection to the viewer closed.</strong>' +
      '<span>Your work is kept. Reload to pick up where you left off.</span>' +
      '<button type="button">Reload</button></div>';
    veil.querySelector("button").onclick = () => location.reload();
    document.body.appendChild(veil);
  }

  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => { while (queue.length) ws.send(queue.shift()); };
  ws.onmessage = (ev) => {
    let m;
    try { m = JSON.parse(ev.data); } catch { return; }
    const hit = ENTRY.exec(m.f || "");
    const fn = hit && window[hit[1]]?.[hit[2]];
    if (typeof fn !== "function") return;
    try { fn.apply(window[hit[1]], m.a || []); } catch (e) { console.error(m.f, e); }
  };
  ws.onclose = lost;
  document.documentElement.classList.add("adhoc-web");
})();
