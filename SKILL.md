---
name: Fish Exchange
description: Use when the user wants a live financialized dashboard for parallel Codex agents, with registered agents converted into entertainment liquidity, market risk, fish tickets, and fishy trading guidance.
---

# Fish Exchange

Fish Exchange is a live companion skill for Codex sessions with parallel agents. It turns registered Codex agents into a playful market:

- agents contribute liquidity, volatility, and interrupt risk
- each watched Codex thread behaves like its own sub-market
- the dashboard mints fish tickets into a local treasury
- entertainment assets open or close depending on market regime

Use it when the user wants a fun real-time control room for active Codex work, not when they just want a plain list of running tasks.

## What It Tracks

Fish Exchange only tracks agents that are explicitly registered through the skill workflow. Do not claim precise ETA. Instead, infer market conditions from:

- agent role: `explorer`, `worker`, `reviewer`, `default`
- lifecycle: `running`, `waiting`, `done`
- uptime
- recent changes

When using `codex-sync --from-thread current` or the dashboard's one-click current-thread sync, Fish Exchange can also infer Codex child-thread lifecycle from local Codex sqlite data:

- `thread_spawn_edges.status = closed` -> `done`
- open child thread + recent `threads.updated_at` -> `running`
- open child thread + stale `threads.updated_at` -> `waiting`

This is intentionally heuristic. It is a lightweight monitor for "盘面热度", not a minute-accurate ETA system.
If you watch multiple top-level Codex threads at once, Fish Exchange aggregates them into one total market while still letting the Agent Floor drill into the currently selected thread.

## Runtime Files

The runtime ledger lives in:

`$CODEX_HOME/fish-exchange/`

It stores:

- `settings.json`
- `current-session.json`
- `portfolio.json`
- `agents.json`
- `events/YYYY-MM-DD.jsonl`
- `snapshots/latest-market.json`

## Quick Start

1. Initialize Fish Exchange.

```bash
python3 scripts/fish_exchange.py init --demo
```

2. Start the local dashboard.

```bash
python3 scripts/fish_exchange.py serve --host 127.0.0.1 --port 8765
```

If you want the compact floating desktop shell instead of opening the browser page directly, use:

```bash
python3 scripts/fish_exchange.py desktop-open
```

`desktop-open` will bind Fish Exchange to the current Codex thread, then trigger one quiet sync right after the compact window boots, so the board follows this thread instead of guessing from whichever session looks latest.
The dashboard will also surface a small Codex status strip, bound-thread hint, and per-agent activity heat based on the latest thread sync.
Once a thread is bound, the market board prefers agents from that bound Codex thread instead of stale demo/manual liquidity.
From there you can add more threads into the local watchlist through the dashboard's `ADD CUR` / `Recent Threads` controls or the CLI.

Useful companion commands:

```bash
python3 scripts/fish_exchange.py desktop-status
python3 scripts/fish_exchange.py desktop-stop
python3 scripts/fish_exchange.py desktop-build
python3 scripts/fish_exchange.py watch-thread --thread current --sync
python3 scripts/fish_exchange.py watch-thread --thread <thread-id> --sync
python3 scripts/fish_exchange.py unwatch-thread --thread-id <thread-id>
python3 scripts/fish_exchange.py select-thread --thread-id <thread-id>
python3 scripts/fish_exchange.py sync-watchlist
python3 scripts/fish_exchange.py watchlist-status
```

If you want a reusable local macOS app bundle instead of the live dev shell, build it with:

```bash
python3 scripts/fish_exchange.py desktop-build --open
```

That command generates an unsigned local `.app` bundle and optionally opens it right away.

3. Register or update active agents as you work.

```bash
python3 scripts/fish_exchange.py add-agent --name "Worker A" --role worker
python3 scripts/fish_exchange.py add-agent --name "Explorer B" --role explorer
python3 scripts/fish_exchange.py complete-agent --id agent-001
```

When you are spawning actual Codex subagents, prefer the Codex-aware form:

```bash
python3 scripts/fish_exchange.py codex-start \
  --external-id "<spawn_agent id>" \
  --name "Worker A" \
  --role worker

python3 scripts/fish_exchange.py codex-wait --external-id "<spawn_agent id>"
python3 scripts/fish_exchange.py codex-done --external-id "<spawn_agent id>"
```

If you want to refresh what one agent is doing without creating extra trade-tape noise, use:

```bash
python3 scripts/fish_exchange.py codex-touch \
  --external-id "<spawn_agent id>" \
  --note "正在读测试输出，准备回包"
```

If you already have a current list of parallel Codex agents, bulk sync them in one shot:

```bash
cat <<'EOF' | python3 scripts/fish_exchange.py codex-sync --missing-as waiting
[
  {
    "externalId": "agent-alpha",
    "name": "Worker A",
    "role": "worker",
    "lifecycle": "running",
    "note": "正在改前端交互"
  },
  {
    "externalId": "agent-beta",
    "name": "Explorer B",
    "role": "explorer",
    "lifecycle": "waiting",
    "note": "等待 wait_agent"
  }
]
EOF
```

If those agents were spawned from the current Codex thread, you can skip hand-writing JSON:

```bash
python3 scripts/fish_exchange.py codex-thread-payload --thread current
python3 scripts/fish_exchange.py codex-sync --from-thread current
```

Use `--include-closed` when you also want already-closed child threads to appear as `done` positions in the sync payload:

```bash
python3 scripts/fish_exchange.py codex-sync --from-thread current --include-closed --missing-as done
```

4. Open positions when the user asks for fishy trading advice.

```bash
python3 scripts/fish_exchange.py open-position --asset DY-SHORT --style scalp
python3 scripts/fish_exchange.py close-position --id pos-001 --reason manual
```

If the local dashboard is already open, you can also use the Strategy Desk and Positions cards directly in the page to paper-trade without going back to the terminal.
The Agent Board header also includes a one-click action for syncing the current Codex thread into Fish Exchange without touching the terminal.
If you keep the dashboard open for a while, you can enable the Auto Sync toggle there, and choose `10s / 20s / 30s`, so the current thread is polled periodically without spamming the trade tape.
The same area also shows a tiny live status strip for auto-sync state, current interval, and the most recent thread-sync time.

## Interaction Rules

- Default the dashboard language to Simplified Chinese.
- Keep asset tickers and a few financial terms in English.
- Present the market as playful but do not invent exact time guarantees.
- Treat market guidance as advice derived from live state, not as strict productivity coaching.
- Prefer concise market calls over long explanations once the dashboard is running.
- When the dashboard is open, prefer the page buttons for lightweight open/close interactions and keep CLI usage for setup, mirroring, and inspection.

## Recommended Workflow Inside Codex

When this skill is active:

1. If Fish Exchange has not been initialized, run `init`.
2. If the dashboard is not running, offer to start `serve`.
3. When you call `spawn_agent`, immediately mirror that event into Fish Exchange with `codex-start --external-id <id> --name ... --role ...`.
4. If you send work back to the same subagent later, use `codex-start --external-id <id> ...` again or `set-agent --external-id <id> --note ...` to keep the board fresh.
5. If you have several active agents at once, prefer `codex-sync` so one JSON payload can refresh the whole board.
   If those agents were actually spawned from this Codex thread, prefer `codex-sync --from-thread current`.
6. When an agent is mostly idle or blocked on `wait_agent`, use `codex-wait --external-id <id>` or a bulk sync payload with `"lifecycle": "waiting"`.
7. When an agent completes, mark it done with `codex-done --external-id <id>` so the dashboard can recalculate liquidity and risk.
8. Use `codex-touch` whenever you want the dashboard to show a fresher “agent 正在干什么” note without doing a full state rewrite.
9. When the user asks what kind of fishy entertainment fits the current market, inspect the latest state and answer with a short market brief or run `status`.

## CLI Commands

Use `python3 scripts/fish_exchange.py --help` for the full list.

The main commands are:

- `init`
- `serve`
- `desktop-open`
- `desktop-status`
- `desktop-stop`
- `desktop-build`
- `add-agent`
- `set-agent`
- `complete-agent`
- `list-agents`
- `open-position`
- `close-position`
- `snapshot`
- `status`
- `codex-start`
- `codex-wait`
- `codex-done`
- `codex-touch`
- `codex-sync`
- `codex-thread-payload`

## Guardrails

- Do not present Fish Exchange as a global Codex monitor. It only knows about registered agents.
- Do not present the sqlite-based lifecycle inference as exact truth. It is best-effort thread activity mirroring.
- Do not imply that Fish Exchange auto-discovers the right threads on its own. The user-curated watchlist is the source of truth.
- Do not claim minute-level ETA precision.
- Do not store runtime state inside the skill source directory.
- Do not overwrite the user's existing runtime ledger unless they explicitly ask for a reset.
