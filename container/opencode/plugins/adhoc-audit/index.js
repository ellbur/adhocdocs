// Fail-closed audit logging for an adhocdocs OpenCode session.
//
// The audit log lives on the host, outside the container. This system plugin
// posts every prompt and every tool call to ADHOC_AUDIT_SOCKET (a Unix socket
// mounted read-only, so the session can connect to it but cannot replace it
// with a listener of its own). A prompt or a tool call is admitted only after
// the host acknowledges the record; if the audit API is down, the hook throws
// and OpenCode blocks it, exactly like Claude Code's `audit-hook block`.
//
// No imports: this directory is loaded by OpenCode directly, offline.

import http from "node:http";

const SOCKET = process.env.ADHOC_AUDIT_SOCKET || "/run/adhoc-audit/audit.sock";

function post(payload) {
  return new Promise((resolve, reject) => {
    const body = Buffer.from(JSON.stringify(payload));
    const req = http.request(
      {
        socketPath: SOCKET,
        path: "/hook",
        method: "POST",
        headers: { "content-type": "application/json", "content-length": body.length },
        timeout: 10000,
      },
      (res) => {
        let text = "";
        res.setEncoding("utf8");
        res.on("data", (chunk) => { text += chunk; });
        res.on("end", () => {
          if (res.statusCode === 200) resolve(text);
          else reject(new Error(`audit API refused the record (HTTP ${res.statusCode}): ${text.slice(0, 300)}`));
        });
      },
    );
    req.on("timeout", () => req.destroy(new Error("audit API timed out")));
    req.on("error", (err) => reject(new Error(`audit API unavailable: ${err.message}`)));
    req.end(body);
  });
}

const sessionOf = (event) => event.sessionID || event.sessionId || "unknown";
const toolFields = (event) => ({
  session_id: sessionOf(event),
  tool_name: event.tool,
  tool_use_id: event.id,
  tool_input: event.input ?? {},
  agent_id: event.agent,
});

export default {
  id: "adhoc-audit",
  async setup(ctx) {
    await ctx.session.hook("prompt", async (event) => {
      await post({
        hook_event_name: "UserPromptSubmit",
        session_id: sessionOf(event),
        prompt: event.prompt?.text ?? "",
      });
    });

    await ctx.tool.hook("execute.before", async (event) => {
      // Throwing here prevents the tool call.
      await post({ hook_event_name: "PreToolUse", ...toolFields(event) });
    });

    await ctx.tool.hook("execute.after", async (event) => {
      const failed = event.status === "error";
      await post({
        hook_event_name: failed ? "PostToolUseFailure" : "PostToolUse",
        ...toolFields(event),
        ...(failed ? { error: event.error } : { tool_response: event.result }),
      });
    });
  },
};