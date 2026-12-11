import { spawn } from "node:child_process"
import { Plugin } from "@opencode/plugin/tui"

const CONSO_BEEP = process.env.CONSO_BEEP || "/abs/path/to/conso-beep"

const MELODIES = {
  "session.execution.succeeded": "done",
  "session.execution.failed": "fail",
  "permission.asked": "permission",
  "form.created": "question",
}

function sessionIdOf(value) {
  if (!value || typeof value !== "object") return null
  return (
    value.sessionID ??
    value.session_id ??
    value.properties?.sessionID ??
    value.properties?.session_id ??
    value.params?.sessionID ??
    value.route?.sessionID ??
    null
  )
}

function ownedSessions(context) {
  const ids = new Set()
  const current = sessionIdOf(context.ui.router.current())
  if (current) ids.add(current)
  for (const tab of context.ui.tabs.list() ?? []) {
    const id = sessionIdOf(tab)
    if (id) ids.add(id)
  }
  return ids
}

function inScope(context, payload) {
  const id = sessionIdOf(payload)
  return !id || ownedSessions(context).has(id)
}

function runBeep(args) {
  const child = spawn(CONSO_BEEP, args, { stdio: "ignore" })
  child.on("error", () => {})
  child.unref()
}

export default Plugin.define({
  id: "conso-beep",
  setup(context) {
    const unsubs = [
      ...Object.entries(MELODIES).map(([event, melody]) =>
        context.data.on(event, (payload) => {
          if (inScope(context, payload)) {
            runBeep(["--mic", "--wait-idle", "--melody", melody])
          }
        }),
      ),
      context.data.on("session.inbox.enqueued", (payload) => {
        if (inScope(context, payload)) {
          runBeep(["--clear"])
        }
      }),
    ]
    return () => {
      for (const stop of unsubs) {
        if (typeof stop === "function") stop()
        else stop?.unsubscribe?.()
      }
    }
  },
})
