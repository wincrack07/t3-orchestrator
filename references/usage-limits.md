# Exhausted usage: detect, switch providers, and come back

Goal: never assign work to an instance with no quota left, keep a task going on another instance without losing progress, and use the instance again once its quota recovers.

## State files

They live outside the repository so git stays clean:

- **Provider ledger, shared by every run on this machine** (quota belongs to the account, not the project): `~/.local/state/t3-orchestrator/providers.json`

  ```json
  {
    "updatedAt": "2026-11-05T15:04:00-05:00",
    "instances": {
      "<providerInstanceId>": {
        "status": "available | limited | probing | broken",
        "window": "5h | weekly | daily | unknown",
        "limitedAt": "ISO-8601",
        "resetsAt": "ISO-8601 or null",
        "probeAfter": "ISO-8601 or null",
        "failures": 0,
        "source": "thread <id>: <short quote of the notice>"
      }
    }
  }
  ```

- **Run state:** `~/.local/state/t3-orchestrator/runs/<repo>-<YYYYMMDD-HHMM>.md`. It holds the scope, the plan, a task table (taskId, childThreadId, instance, model, effort, worktree, branch, status), the decisions, and the next step. Update it after every change. It is what lets another model take over.

Before writing, read the file again. Write to a temporary file and rename it, so you do not overwrite another run. Never store tokens or anything from `secrets/` there.

## Detect exhaustion in a child

You are not polling, so you check at these moments: when T3 wakes you about a child that failed or stopped without a result, and when a child has been silent far longer than its task should take.

1. Read the child once with `t3_thread_read` and `view: "activity"`, asking only for the latest items.
2. **Trust a structured signal first.** T3 classifies a provider failure internally (`usage_limit`, `provider_error`, `transport_error`, `permission_error`, `validation_error`) and keeps the reset time (`usageLimitResetAt`). If the thread, its latest run, or the task result shows either one, use it.
3. **Otherwise read the text.** Look, case-insensitively, for notices such as `usage limit`, `rate limit`, `limit reached`, `hit your limit`, `out of usage`, `quota`, `exceeded`, `429`, `insufficient credits`, `resets at`, `try again at`. In T3's UI this state is called **Limited**.
4. Extract the window (5 h, weekly, or daily) and the reset time, if they appear.
5. If the error is about authentication, the network, or the binary rather than quota, mark the instance `broken` and tell the user. That is not exhaustion.

Two more signals:

- **Silent fallback:** `delegate_task` returns the `providerInstanceId`, `model`, and `executedModel` actually used. If they are not the ones you asked for, T3 rerouted the task, usually because the other instance had no quota. Record the real instance and mark the requested one `limited`, with `resetsAt` null.
- **Shared account:** if a child on your own account runs out, you are next. Go to "If you are the one running out".

## Switch providers without losing work

1. **Record** the instance in the ledger with `status: "limited"` and `resetsAt`, or `probeAfter` if there is no time. The wait grows 1 h, 2 h, 4 h, and 24 h for a weekly window.
2. **Stop the exhausted task.** If T3's "Resume after usage limits" setting is on, a limited thread continues by itself when the quota resets and would duplicate the work. Call `task_cancel` with the reason. It also stops any later run of that task. Exception: if no other instance can take the task, let it resume by itself and tell the user when.
3. **Salvage the progress.** From `t3_thread_read`, take `thread.worktreePath` and `thread.branch`. Run `git -C <worktreePath> status`, `diff --stat`, and `log` to see what is done.
4. **Choose the replacement** with the same role and the same [routing](model-routing.md), excluding limited instances. First another account of the same driver (it behaves the same), then another driver with `canRunCrossProviderChildTask`. API only with the user's permission.
5. **Continue.** Try these in order:
   1. **Move the same thread to the new account.** This keeps the worktree, the branch, and the conversation.
      - Call `t3_thread_configure` with the child's `threadId` and `modelSelection: { instanceId, model, options }` for the replacement.
      - Then call `t3_thread_send` to that thread with the handoff message.
      - A send to a child thread that already stopped starts a fresh task and returns a new `taskId`. Record it: the old one stays cancelled.
      - T3 passes only a budgeted part of the earlier conversation to the new provider, so the handoff message must stand on its own.
   2. **A new thread in the same worktree,** if the move is rejected. Call `t3_thread_launch` with `workspaceStrategy: { type: "existing_worktree", worktreePath }`, `modelSelection` for the replacement, `delegatedFrom` if you have its fields, and the handoff as `message`. This is a top-level thread, not a task: it has no `taskId`, you wait for it with `t3_thread_wait`, and you stop it with `t3_thread_interrupt`.
   3. **A new task,** if there was no progress to keep. Call `delegate_task` again with the new `target` and a new `clientRequestId`.

   The handoff message has the original brief, what is already done (commits and files), what is left, and this instruction: "Continue in this worktree. Do not redo finished work. Escalate questions to the orchestrator."
6. **Update** the run file and tell the user in one line, for example: "Codex · Personal ran out (5 h, back at 18:40). I moved T3 to Claude · Personal, in the same worktree."

## If you are the one running out

Save the run state after every step. That file, not your conversation, is what carries the run across a switch.

If you see signs that your own quota is running low (a child on your own account already ran out, or a usage warning):

1. Write the handoff in the run file: what is done, what is running, and the next step.
2. **Switch your own thread.** Call `t3_thread_configure` without a `threadId` and with a `modelSelection` for an available instance. Your next turn runs there. Only part of your conversation carries over, so start that turn by reading the run file.
3. **If the switch is rejected,** launch a successor orchestrator with `t3_thread_launch` on an available instance, with `workspaceStrategy: { type: "root" }` and this message: "Resume the run at `<run file path>` with the t3-orchestrator skill". Give the user its link and stop delegating from this thread.

**If you were resumed** (by auto-resume, by a switch, or because the user changed the thread's model): before anything else, read the run file and the ledger, and call `task_status` once on every open task.

## Use a recovered instance again

Do this when you plan the next batch of tasks, not on a timer:

1. If a `limited` instance has a `resetsAt` or `probeAfter` in the past, move it to `probing`. Call `orchestrator_capabilities` once before using it, because its `constraints` may have changed.
2. A `probing` instance gets only the next small, low-risk task, as a test:
   - If it finishes with no quota notice, the instance becomes `available` and `failures` goes back to 0.
   - If it runs out again, it goes back to `limited` and the wait doubles.
3. Do not mark it `available` just because the time has passed: the probe is what confirms it.
