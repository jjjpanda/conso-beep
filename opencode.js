import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const PYTHON = process.env.CONSO_BEEP_PYTHON || (process.platform === "win32" ? "python" : "python3");
const BEEP = fileURLToPath(new URL("conso_beep/__main__.py", import.meta.url));
const QUIET_TOOL_ERRORS = ["permission.rejected", "aborted"];

function run(session, args, cwd) {
  const child = spawn(PYTHON, ["-S", BEEP, "--session", session, ...args], {
    cwd,
    stdio: "ignore",
    detached: true,
    windowsHide: true,
  });
  child.on("error", () => {});
  child.unref();
}

function isRoot(context, sessionID) {
  return context.data.session.root(sessionID) === sessionID;
}

function owns(context, sessionID) {
  const rootID = context.data.session.root(sessionID);
  const route = context.ui.router.current();
  if (route.type === "session" && context.data.session.root(route.sessionID) === rootID) {
    return true;
  }
  return context.ui.tabs.list().some((tab) => tab.sessionID === rootID);
}

function formSession(context, sessionID) {
  if (sessionID !== "global") return sessionID;
  const route = context.ui.router.current();
  return route.type === "session" ? context.data.session.root(route.sessionID) : sessionID;
}

function cwdOf(context, event) {
  return (
    event.location?.directory ||
    context.location?.directory ||
    context.data.location.default()?.directory ||
    process.cwd()
  );
}

export const plugin = {
  id: "conso-beep",
  setup(context) {
    const formSessions = new Map();
    const notify = (event, sessionID, args) =>
      run(context.data.session.root(sessionID), args, cwdOf(context, event));
    const beep = (melody, event, sessionID = event.data.sessionID) =>
      notify(event, sessionID, ["--mic", "--melody", melody]);
    const stops = [
      context.data.on("session.execution.succeeded", (event) => {
        const { sessionID } = event.data;
        if (isRoot(context, sessionID) && owns(context, sessionID)) {
          beep("done", event);
        }
      }),
      context.data.on("session.execution.failed", (event) => {
        const { sessionID } = event.data;
        if (isRoot(context, sessionID) && owns(context, sessionID)) {
          beep("fail", event);
        }
      }),
      context.data.on("permission.asked", (event) => {
        if (owns(context, event.data.sessionID)) {
          beep("permission", event);
        }
      }),
      context.data.on("form.created", (event) => {
        const sessionID = formSession(context, event.data.form.sessionID);
        formSessions.set(event.data.form.id, sessionID);
        if (owns(context, sessionID)) {
          beep("question", event, sessionID);
        }
      }),
      context.data.on("session.inbox.enqueued", (event) => {
        if (event.data.item.type === "user" && owns(context, event.data.sessionID)) {
          notify(event, event.data.sessionID, ["--clear"]);
        }
      }),
      context.data.on("session.tool.failed", (event) => {
        if (!QUIET_TOOL_ERRORS.includes(event.data.error.type) && owns(context, event.data.sessionID)) {
          beep("tool-fail", event);
        }
      }),
      context.data.on("session.execution.interrupted", (event) => {
        if (event.data.reason !== "shutdown" && owns(context, event.data.sessionID)) {
          notify(event, event.data.sessionID, ["--clear"]);
        }
      }),
      ...[
        ["permission.replied", "permission"],
        ["form.replied", "question"],
        ["form.cancelled", "question"],
      ].map(([type, melody]) =>
        context.data.on(type, (event) => {
          const sessionID = event.data.sessionID === "global" ? formSessions.get(event.data.id) : event.data.sessionID;
          formSessions.delete(event.data.id);
          if (sessionID && owns(context, sessionID)) {
            notify(event, sessionID, ["--clear", "--melody", melody]);
          }
        }),
      ),
    ];
    return () => {
      for (const stop of stops) stop();
    };
  },
};
