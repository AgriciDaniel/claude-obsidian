# Evidence and provenance

Keep ingestion state, source evidence, and claim assessment separate.

`$PRODUCT_ROOT` and `$CORE` below are the paths that the invoking skill set.

## Contents

- [Ledgers](#ledgers)
- [Source rules](#source-rules)
- [Claim rules](#claim-rules)
- [Example records](#example-records)
- [Migration](#migration)

## Ledgers

- `.raw/.manifest.json`: legacy-compatible ingestion hashes, generated pages,
  address map, and last processing result.
- `wiki/meta/ledgers/source-ledger.json`: stable source identities, authority,
  SHA-256, retrieval/freshness, review state, and linked pages.
- `wiki/meta/ledgers/claim-ledger.json`: falsifiable claims, note locations,
  support, contradictions, confidence, risk, and review state.

Do not overload one ledger with all three jobs.

## Source rules

- Use SHA-256 for new source identity and delta checks.
- File locators are vault-relative. Remote locators are absolute HTTPS URLs.
- Source authority is one of `official`, `primary`, `secondary`, `community`,
  `synthetic`, or `unknown`.
- Review state is `unreviewed`, `active`, `superseded`, or `rejected`.
- Compute staleness from `refresh_due`; do not store a second stale flag.
- Sources sharing an `independence_key` do not count as independent
  corroboration.
- Sources that resolve to the same canonical URL origin do not count as
  independent merely because IPv6, IDN, Unicode, dot-segment, default-port, or
  percent-encoding spelling differs. Escaped reserved path/query bytes remain
  distinct because they can identify a different resource.

## Claim rules

- Assessment is `accepted`, `provisional`, `contested`, `unsupported`, or
  `deprecated`.
- Accepted claims need at least one fresh, active, non-synthetic source.
- High-risk accepted claims need two independent sources.
- Preserve contradictory evidence. Do not silently select a winner.
- `unsupported` is the canonical no-data state. A grounded refusal is better
  than confident invention.
- Never fabricate quotations, page numbers, dates, or evidence locators.

## Example records

A source ID starts with `src-` and a claim ID with `clm-`. For a new record, take
the source ID from the engine. `URL_FILE` is a temporary file outside the vault
that you wrote with your file tools; never type the address into the command:

```bash
URL="$(cat "$URL_FILE")"
python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from claude_obsidian.ledgers import stable_source_id; print(stable_source_id("url", sys.argv[2], None))' "$PRODUCT_ROOT" "$URL"
```

One source in `source-ledger.json`:

```json
{
  "schema": "claude-obsidian.source-ledger.v1",
  "generated_at": "2026-12-22T10:00:00Z",
  "sources": {
    "src-fc413ab42e86da52b5ec": {
      "origin": {
        "kind": "url",
        "locator": "https://example.com/pump-manual"
      },
      "content_kind": "webpage",
      "title": "Pump manual",
      "authority": "official",
      "content_sha256": null,
      "ingested_at": "2026-12-22",
      "retrieved_at": "2026-12-22",
      "refresh_due": "2027-06-22",
      "review_status": "active",
      "independence_key": null,
      "pages": [
        "wiki/sources/Pump manual.md"
      ],
      "supersedes": null
    }
  }
}
```

One claim in `claim-ledger.json`:

```json
{
  "schema": "claude-obsidian.claim-ledger.v1",
  "generated_at": "2026-12-22T10:00:00Z",
  "claims": {
    "clm-pump-interval": {
      "text": "The pump needs service every 12 months.",
      "location": {
        "path": "wiki/concepts/Pump.md",
        "anchor": null
      },
      "risk": "normal",
      "assessment": "accepted",
      "confidence": "high",
      "evidence": [
        {
          "source_id": "src-fc413ab42e86da52b5ec",
          "relation": "supports",
          "locator": "Section 4"
        }
      ],
      "reviewed_at": "2026-12-22"
    }
  }
}
```

## Migration

Run migration as a dry-run first:

```bash
python3 "$CORE" migrate --vault "$VAULT" \
  --generated-at <ISO-UTC> --operation-id migrate-reviewed
python3 "$CORE" migrate --vault "$VAULT" \
  --generated-at <ISO-UTC> --operation-id migrate-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

Migration leaves `.raw/.manifest.json` byte-for-byte unchanged, creates missing
ledgers, defaults unknown evidence fields honestly, and never extracts claims
from legacy prose automatically. A legacy source key that resolves to a regular
file remains a file source with its computed SHA-256. A valid key with no file
is preserved as an unreviewed manual source with unknown authority and no
verified payload hash. This unresolved record preserves the legacy identity,
date, and page links; it does not prove a batch-to-file relationship. Migration
never enumerates raw payloads to invent that relationship or promotes the
legacy short hash to SHA-256.
The reviewed migration bundle also pins each legacy locator's observed file
state. Apply fails if an unresolved label appears, becomes unsafe, cannot be
inspected, or if a file source changes after review.
