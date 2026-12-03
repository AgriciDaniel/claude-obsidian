# claude-obsidian: Gemini and Antigravity instructions

Read `AGENTS.md` as the canonical host-neutral contract. Skills live in
`skills/<name>/SKILL.md` and the portable core lives in `claude_obsidian/`.

Install skill links with `scripts/setup-multi-agent.sh`:

```bash
bash scripts/setup-multi-agent.sh --host gemini --apply
bash scripts/setup-multi-agent.sh --host antigravity --apply
bash scripts/setup-multi-agent.sh --host antigravity --workspace PATH --apply
```

Omit `--apply` first to preview links. This repo is product source, not a user
vault; read `wiki/hot.md` only after the user invokes a vault workflow.
