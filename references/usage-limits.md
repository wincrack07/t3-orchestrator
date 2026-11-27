# Exhausted usage: detect, switch providers, and come back

Goal: never assign work to an instance with no quota left, keep a task going on another instance without losing progress, and use the instance again once its quota recovers.

## State files

They live outside the repository so git stays clean:

- **Provider ledger, shared by every run on this machine** (quota belongs to the account, not the project): `~/.local/state/t3-orchestrator/providers.json`

  Read and write it only through `scripts/ledger.py`, which does the date arithmetic, locks the file, and replaces it in one step so two runs cannot corrupt it:

  | Command | When |
  |---|---|
  | `ledger.py status [instance ...]` | At the start, and before each batch of tasks. |
  | `ledger.py limit <instance> [--resets-at <ISO>] [--window 5h\|weekly\|daily] [--source "<thread>: <quote>"]` | A child's usage ran out. |
  | `ledger.py probe <instance>` | `status` says `ready_to_probe` and you are about to give it one small task. |
  | `ledger.py ok <instance>` | That task finished with no quota notice. |
  | `ledger.py broken <instance> --source "<what failed>"` | Authentication, network or binary failure, not quota. |
  | `ledger.py forget <instance>` | The user says the account is fine, or it no longer exists. |

  Add `--json` for machine-readable output. The file it keeps has, per instance: `status`, `window`, `limitedAt`, `resetsAt`, `probeAfter`, `failures`, and `source`.

- **Run state:** `~/.local/state/t3-orchestrator/runs/<repo>-<YYYYMMDD-HHMM>.md`. It holds the scope, the plan, a task table (taskId, childThreadId, instance, model, effort, worktree, branch, status), the decisions, and the next step. Update it after every change. It is what lets another model take over.

Before writing, read the file again. Write to a temporary file and rename it, so you do not overwrite another run. Never store tokens or anything from `secrets/` there.

## Detect exhaustion in a child

You are not polling, so you check at these moments: when T3 wakes you about a child that failed or stopped without a result, and when a child has been silent far longer than its task should take.

1. Read the child once with `t3_thread_read` and `view: "activity"`, asking only for the latest items.
2. **Trust a structured signal first.** T3 classifies a provider failure internally (`usage_limit`, `provider_error`, `transport_error`, `permission_error`, `validation_error`) and keeps the reset time (`usageLimitResetAt`). If the thread, its latest run, or the task result shows either one, use it.
3. **Otherwise read the text.** Look, case-insensitively, for notices such as `usage limit`, `rate limit`, `limit reached`, `hit your limit`, `out of usage`, `quota`, `exceeded`, `429`, `insufficient credits`, `resets at`, `try again at`. In T3's UI this state is called **Limited**.
4. Extract the window (5 h, weekly, or daily) and the reset time, if they appear.
5. If the error is about authentication, the network, or the binary rather than quota, run `ledger.py broken <instance>` and tell the user. That is not exhaustion.

Two more signals:

- **Silent fallback:** `delegate_task` returns the `providerInstanceId`, `model`, and `executedModel` actually used. If they are not the ones you asked for, T3 rerouted the task, usually because the other instance had no quota. Record the real instance and run `ledger.py limit` on the requested one, with no reset time.
- **Shared account:** if a child on your own account runs out, you are next. Go to "If you are the one running out".

## Switch providers without losing work

1. **Record** it: `ledger.py limit <instance>`, with `--resets-at` if the notice gave a time and `--window` if it named one. Without a reset time the script sets the wait itself: 1 h, then 2 h, 4 h and 24 h on repeated failures, starting at 24 h for a weekly window.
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

**If you were resumed** (by auto-resume, by a switch, or because the user changed the thread's model): before anything else, read the run file, run `ledger.py status`, and call `task_status` once on every open task.

## Use a recovered instance again

Do this when you plan the next batch of tasks, not on a timer:

1. Run `ledger.py status`. An instance whose wait is over shows as `ready_to_probe`.
2. Run `ledger.py probe <instance>`, and call `orchestrator_capabilities` once before using it, because its `constraints` may have changed.
3. A `probing` instance gets only the next small, low-risk task, as a test:
   - If it finishes with no quota notice, run `ledger.py ok <instance>`.
   - If it runs out again, run `ledger.py limit <instance>`. The wait doubles.
4. Do not run `ok` just because the time has passed: the probe is what confirms it.
