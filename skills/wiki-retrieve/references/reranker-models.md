# Reranker models

Facts about the optional Ollama embedding models, checked 2026-12-22. Reopen
the source before relying on a size or limit after that date.

| Model name | Role | Download size | Input limit |
|---|---|---|---|
| `nomic-embed-text-v2-moe` | Default, multilingual | 958 MB | 512 tokens |
| `nomic-embed-text` | v1.5, smaller, English-oriented; select with `--model nomic-embed-text` | 274 MB | 2K tokens as Ollama serves it |

- Both use the task prefixes `search_query:` for the query and
  `search_document:` for candidate text. `rerank.py` adds them.
- Ollama truncates longer embedding inputs by default (`truncate: true`).

Sources, opened 2026-12-22. None shows an exact page date.

- https://ollama.com/library/nomic-embed-text-v2-moe (shows "Updated 1 year ago")
- https://ollama.com/library/nomic-embed-text (shows "Updated 2 years ago")
- https://huggingface.co/nomic-ai/nomic-embed-text-v2-moe (v2 prefixes and limit)
- https://huggingface.co/nomic-ai/nomic-embed-text-v1.5 (v1.5 prefixes and language)
- https://docs.ollama.com/api/embed.md (`truncate` default)
