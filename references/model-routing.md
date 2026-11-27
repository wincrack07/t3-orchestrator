# Routing: which instance, model, and effort to use

Models change often. This file gives a method for choosing, not a fixed list. Concrete names always come from `orchestrator_capabilities` at the moment you use them.

## Decision order

1. **An explicit rule** from the user or the repository (`AGENTS.md`, `CLAUDE.md`, or the user's knowledge base). It always wins.
2. **Availability:** only instances with no blocking `constraints` that `scripts/ledger.py status` shows as `available`, or as `probing` for one small task.
3. **Billing:** subscription before API. API only if the user authorized it for this run.
4. **The task's role** → model tier and effort, per the table below.
5. **Load spreading:** do not put every task on one account. Keep the strongest instance for hard tasks and send cheap tasks to the one with the most headroom. A child on your own account spends from your own quota.

## Role → tier and effort

| Role | Examples | Model tier | Starting effort |
|---|---|---|---|
| `design` | architecture, data migrations, security, decisions with many dependencies | the most capable available | high, or xhigh if critical |
| hard `implementation` | deep debugging, concurrency, changes across several modules | the most capable, or a strong coding model | high |
| clear `implementation` | a well-specified feature with bounded files | a strong coding model, mid-to-high tier | medium |
| `review` | PR or diff review | a capable model from a **different family** than the author's | high |
| `research` | reading the codebase or docs, mapping, searching | a fast model with a large context | low or medium |
| `test` | writing or running tests, mechanical fixes | a fast or mid-tier model | low or medium |
| `general` | docs, renames, trivial changes | the fastest or cheapest | low |

**Escalation:** start with the least that meets the acceptance criterion. If an attempt fails on quality (not on usage), raise the effort one step first, then the model tier. Record in the run state file why you escalated.

## How to tell a model's tier

`orchestrator_capabilities` does not say what each model is good at, and many ids are codenames. `scripts/profiles.py` works most of it out from what the providers already keep on this machine, and saves it in `~/.local/state/t3-orchestrator/model-profiles.json`:

1. **Refresh and list.** Run `profiles.py refresh`, then `profiles.py list`. Each current model comes with a tier: `top` (the most capable), `mid` (a strong everyday coder), or `fast` (quick and cheap). `list --all` includes old models.
   - For Codex, the tier comes from the provider's own one-line description of each model.
   - For the others, from the name and aliases in T3's manifest: `opus`, `fable` and `pro` are top; `sonnet` is mid; `haiku`, `flash`, `mini` and `lite` are fast.
   - `provider default` marks the model the provider recommends.
2. **Look up only what it could not classify.** A model marked `unclassified`, or missing from the list, has a codename no local source explains. Check the provider's official documentation; do not guess. A model marked `stale` was verified more than 30 days ago: check it again.
3. **Save what you confirm:** `profiles.py set <model> --tier top|mid|fast --source <URL> [--driver <driver>] [--strengths "<one line>"]`. `refresh` keeps these entries, so the next run does not repeat the lookup.
4. **If the user keeps model notes** in a knowledge base, those win over the script.

Two more things to read from the names and options:

- A `-high`, `-medium`, or `-low` suffix in a model id already fixes the effort.
- A model or option described as an orchestrator or a multi-agent workflow is not a tier. Leave it alone (see the effort rules).

If the tier is still unclear and the task is critical, use the provider's default with high effort. Otherwise, use that family's middle model.

## Effort rules

- **The option id depends on the provider.** Claude calls it `effort`, Codex `reasoningEffort`, Gemini `thought_level`. Use the `id` that the model's `options` lists, and one of its `values`. If the model lists no effort option, leave it out.
- **Map the level in the table to the nearest value the model accepts.** If the table says xhigh and the model stops at high, use high.
- **Always pass it.** A child inherits your own options for whatever you leave out.
- More effort means better quality on hard problems, but also more latency and more quota spent. Do not raise it by default.
- **Leave these alone** unless the user asks, or a task is stuck after a normal attempt:
  - values that start their own multi-agent workflow, such as `ultracode` (they collide with this orchestration);
  - the top efforts, such as `max`, `ultra`, and `ultrathink`;
  - speed or priority tiers that cost more, such as `fastMode: true` or `serviceTier: "priority"`.
- Options that are not about effort keep their `default`.

## Cross-provider

- Delegating to a `driverKind` different from yours requires `canRunCrossProviderChildTask = true` on that instance.
- For `review`, prefer a different driver from the one that wrote the code. If there is only one, use another model of that family with higher effort.
- Some providers support only some permission modes (`runtimeModes`). A child can never run with a broader mode than yours.
