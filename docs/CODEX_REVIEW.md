# Review a XAUUSD decision with Codex (advisory only)

1. Generate `artifacts/decision.json` using the command in the project README. Inspect it before sharing. It omits account and terminal identifiers, but contains prices and may contain proprietary market data.
2. Copy only the reviewed `decision.json` and, if useful, `docs/STRATEGY.md` into a new review directory inside an isolated OS identity or VM. Verify the environment cannot reach MT5 IPC, broker credentials/files, runtime journals, or operator controls. Do not use the executable trading project as the review directory. Inspect the effective Codex project instructions and disable unneeded connectors/hooks. A Codex prompt or a read-only sandbox is not the broker isolation boundary.
3. In the isolated directory, with authorized standalone Codex CLI and sandbox, run:

```bash
codex --ask-for-approval never exec --ephemeral --sandbox read-only --ignore-user-config --skip-git-repo-check "Read decision.json and, if present, STRATEGY.md. Explain the latest XAUUSD decision using the recorded UTC timestamps, levels and reason codes. Distinguish a provisional signal from a simulated fill or broker activity. Label any missing evidence and suggest only tests or checks. Do not arm, approve, place or close orders."
```

Treat the answer as a human-readable second opinion. Never pipe it into an execution or approval path. If the CLI, isolation, or sandbox cannot be verified, stop instead of weakening the isolation. This workflow has not been exercised against a real Codex installation in this project.
