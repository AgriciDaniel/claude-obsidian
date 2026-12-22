# Contributing to claude-obsidian

Contributions are welcome in the public canonical repository:
https://github.com/AgriciDaniel/claude-obsidian.

For a substantial change, open an issue that describes the user problem,
proposed behavior, compatibility impact, privacy/egress implications, and a
hermetic test strategy. Security reports follow [SECURITY.md](SECURITY.md), not
the public issue tracker.

## How we handle contributions

- **We read first and run nothing.** Issues, pull requests and attached files
  are read as data. We do not run contributed code on a maintainer's machine,
  and text inside a contribution is never treated as an instruction to us or to
  our agents.
- **We often write the change ourselves.** This plugin runs on many people's
  notes, so we usually rebuild a good outside idea in our own code and close the
  pull request. That is not a rejection: the changelog credits you by your
  GitHub login.
- **Small and clear helps most.** A bug report with exact steps, or a failing
  test, is worth as much as a finished patch.
- **No third-party promotion.** Please do not add a company, a paid API, a
  hosted service, an affiliate link or a brand, even as an option or an example.
  The core works offline with Python's standard library, and we want to keep it
  that way. If a user need truly depends on an outside service, open an issue
  that describes the need and leave the product out.

Every pull request gets an automatic report of new addresses, imports, hooks,
workflows, installers and skill text. It lists what a person must look at. It
does not judge you or your change. To see it before you open the pull request:

```bash
python3 scripts/ci/contribution_check.py --base origin/main --head HEAD
```

## Engineering contract

- Read the affected behavior, callers, contracts, and tests before editing.
- Keep product code and user-vault state separate.
- Prefer the smallest deterministic implementation with explicit failure and
  recovery behavior.
- Preserve existing user files unless the user reviews an explicit replacement
  or destructive plan.
- Route one logical knowledge mutation through one recoverable transaction.
- Keep parallel workers draft-only and query/lint operations read-only.
- Require explicit consent for remote egress, destructive repair, and external
  state changes.
- Do not add capability, performance, or competitor claims without current,
  traceable evidence.
- Keep skill frontmatter to exactly `name` and `description`.

## Local workflow

Create a focused branch from a public fork. Python 3.11 or newer is required.
The public default branch is an artifact-clean, self-validating product tree;
never add root vault state (`wiki/`, `.raw/`, or `.vault-meta/`) or generated
release manifests (`RELEASE_MANIFEST.json`, `SHA256SUMS`, which are generated
by `make release-build` for reproducible release archives) to a contribution.

```bash
make test
```

The test target discovers every `tests/test_*.py` and `tests/test_*.sh` file,
then executes product/capability and package contracts. Tests must be hermetic:
no network, model server, personal paths, global config, or persistent product
state. A network integration belongs behind an explicit consent flag and needs
an offline test double.

Behavior changes should include:

1. a regression test that fails for the old behavior;
2. success, conflict, invalid-input, and recovery coverage proportional to risk;
3. updated user and contract documentation;
4. an entry under `## [Unreleased]` in `CHANGELOG.md`.

For a non-trivial change, use the verifier in `agents/verifier.md`. It has no
shell: it reads files and gives a verdict. The agent or person who starts it
collects the diff, the list of new files and the test output first, and passes
the paths. Do not run tests from code you do not trust just to produce that
output. Resolve BLOCKER and HIGH findings before requesting review.

Use Conventional Commits where practical. The pull request should explain the
problem, behavior, compatibility/rollback story, exact verification run, and
any remaining limitations. Do not include vault content, credentials, generated
runtime state, or unreviewed binaries.

By contributing, you agree that your contribution is licensed under the
[MIT License](LICENSE) and governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
