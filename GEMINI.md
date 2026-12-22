# claude-obsidian: Gemini and Antigravity instructions

Read `AGENTS.md` as the canonical host-neutral contract. Skills live in
`skills/<name>/SKILL.md` and the portable core lives in `claude_obsidian/`.

Antigravity and Gemini CLI both read `~/.agents/skills/`. Use Antigravity with a
free, AI Pro or AI Ultra account; Gemini CLI is for enterprise licenses and paid
API keys. Link the skills with `scripts/setup-multi-agent.sh`:

```bash
bash scripts/setup-multi-agent.sh --apply                               # both
bash scripts/setup-multi-agent.sh --host antigravity-ide --apply        # standalone Antigravity IDE
bash scripts/setup-multi-agent.sh --host antigravity --workspace PATH --apply
```

Omit `--apply` first to preview links. This repo is product source, not a user
vault; read `wiki/hot.md` only after the user invokes a vault workflow.
