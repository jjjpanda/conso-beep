import { spawn } from "node:child_process"
import { Plugin } from "@opencode/plugin/tui"

const CONSO_BEEP = process.env.CONSO_BEEP || "/abs/path/to/conso-beep"

function isRoot(context, sessionID) {
  return context.data.session.root(sessionID) === sessionID
}

function owns(context, sessionID) {
  const rootID = context.data.session.root(sessionID)
  const route = context.ui.router.current()
  if (route.type === "session" && context.data.session.root(route.sessionID) === rootID) {
    return true
  }
  return context.ui.tabs.list().some((tab) => tab.sessionID === rootID)
}

function cwdOf(context, event) {
  return (
    event.location?.directory ||
    context.location?.directory ||
    context.data.location.default()?.directory ||
    process.cwd()
  )
}

function runBeep(session, args, cwd) {
  const child = spawn(CONSO_BEEP, ["--session", session, ...args], { cwd, stdio: "ignore", windowsHide: true })
  child.on("error", () => {})
  child.unref()
}

export default Plugin.define({
  id: "conso-beep",
  setup(context) {
    const run = (event, sessionID, args) =>
      runBeep(context.data.session.root(sessionID), args, cwdOf(context, event))
    const beep = (melody, event, sessionID = event.data.sessionID) =>
      run(event, sessionID, ["--mic", "--wait-idle", "--melody", melody])
    const unsubs = [
      context.data.on("session.execution.succeeded", (event) => {
        const { sessionID } = event.data
        if (isRoot(context, sessionID) && owns(context, sessionID)) {
          beep("done", event)
        }
      }),
      context.data.on("session.execution.failed", (event) => {
        const { sessionID } = event.data
        if (isRoot(context, sessionID) && owns(context, sessionID)) {
          beep("fail", event)
        }
      }),
      context.data.on("permission.asked", (event) => {
        if (owns(context, event.data.sessionID)) {
          beep("permission", event)
        }
      }),
      context.data.on("form.created", (event) => {
        if (owns(context, event.data.form.sessionID)) {
          beep("question", event, event.data.form.sessionID)
        }
      }),
      context.data.on("session.inbox.enqueued", (event) => {
        if (event.data.item.type === "user" && owns(context, event.data.sessionID)) {
          run(event, event.data.sessionID, ["--clear"])
        }
      }),
      context.data.on("session.tool.failed", (event) => {
        if (owns(context, event.data.sessionID)) {
          beep("tool-fail", event)
        }
      }),
      ...["permission.replied", "form.replied", "form.cancelled"].map((type) =>
        context.data.on(type, (event) => {
          if (owns(context, event.data.sessionID)) {
            run(event, event.data.sessionID, ["--clear"])
          }
        }),
      ),
    ]
    return () => {
      for (const stop of unsubs) stop()
    }
  },
})
