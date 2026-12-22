# Lint link resolution order

This page records how `claude_obsidian/lint_engine.py` (`_link_queries` and
`_Resolver`) turns a wikilink or Markdown link into a file, and which parts of
that order Obsidian's own Help documents. The engine code and its tests in
`tests/test_lint_engine.py` are the source of truth for lint behavior. This page
must change in the same commit as any change to that order.

## Contents

- [Before matching](#before-matching)
- [Resolution order](#resolution-order)
- [After matching](#after-matching)
- [Ambiguous on purpose](#ambiguous-on-purpose)
- [What Obsidian Help documents](#what-obsidian-help-documents)

## Before matching

1. The target is the text before the first `#`, trimmed. Each syntax removes
   its own backslash escapes before that split (wikilinks unescape `\#`,
   `\[`, `\]` and `\\`; Markdown destinations take CommonMark
   punctuation escapes and HTML entities), so `[[a\#b]]` and `[x](a\#b)`
   both link to `a` with the heading `b`. A Markdown link keeps a `#` in the
   file name only as `%23`, because its destination is split before it is
   percent-decoded. Wikilink targets are otherwise literal.
2. Backslashes become `/`, and leading `/` characters are dropped. The link
   then behaves exactly like the same link without them: `[[/a/N]]` follows
   the steps for `[[a/N]]` and can resolve to `wiki/x/a/N.md` through the
   trailing path step, and a Markdown link `[x](/N.md)` still tries the path
   relative to the linking note first.
3. Names and paths compare case-insensitively (`casefold`) and after Unicode
   NFC normalization, so `[[name]]` matches `Name.md` and NFD filenames match
   NFC links.
4. Candidates are every regular file in the vault, not only Markdown.
   Dot-prefixed files and directories, `node_modules`, `__pycache__`,
   symlinks and excluded paths are not candidates. When a `wiki/` folder is
   linted directly and its parent folder has no `.claude-obsidian.json`
   marker, only files under that `wiki/` folder are candidates; with the
   marker, the parent vault's files are candidates too.
5. A link text "has an extension" when its last path segment has a suffix
   after a dot. `[[v1.2]]` counts as having the extension `.2`; that only
   matters when a file named exactly `v1.2` exists.

## Resolution order

The first step that returns at least one file ends resolution.

1. **Exact path.** The engine tries up to three paths, in this order, and
   stops at the first one that matches a file:
   1. relative to the linking note's folder, only for Markdown links and for
      wikilinks that start with `./` or `../`;
   2. from the vault root;
   3. under the page root `wiki/`, unless the link already starts with
      `wiki/`.

   For each path: when the link has an extension and a file's full path
   equals it, that file is the result (so `[[Name.md]]` is `Name.md` when
   `Name.md.md` also exists). Otherwise the result is every file whose path equals it
   after removing a final `.md`, `.canvas` or `.base`, plus a file with no
   extension at exactly that path.

   A `./` wikilink that matches no exact path is not stopped here:
   `[[./N]]` is also tried as vault-root `N` and as `wiki/N`, and then
   reaches step 3 as the bare name `N`, so in `wiki/Probe.md` it resolves to
   `wiki/z/N.md` when no `wiki/N.md` or vault-root `N.md` exists. See the
   follow-ups at the end of this page.
2. **Name anywhere in the vault** (link text without `/`). When the link has
   an extension and files with exactly that name exist, they are the result.
   Otherwise the result is the union of files with exactly that name, files
   whose name equals it after removing `.md`, `.canvas` or `.base`, and notes
   whose `aliases` (or `alias`) property lists it.
3. **Trailing path** (link text with `/` that matched no exact path). Files
   whose path ends with `/<link>`; when the link has an extension and such a
   file exists, only those. Otherwise the union with files whose path,
   after removing `.md`, `.canvas` or `.base`, ends with `/<link>`.

Within the `.md`, `.canvas` and `.base` group of steps 1 to 3, a `.md` note
beats same-stem `.canvas` and `.base` files: if the group holds at least one
`.md` file and at least one other, only the `.md` files remain. That
preference is not applied across groups, so it never hides an alias match or a
file with no extension.

Consequences that tests pin down:

- `[[Name.md]]` with both `Name.md` and `Name.md.md` is `Name.md`.
- `[[Name.md]]` with only `Name.md.md` is `Name.md.md` (its path without
  `.md` is `Name.md`). `[[Name]]` with only `Name.md.md` is a dead link.
- `[[Dashboard]]` with `Dashboard.md` and `Dashboard.base` is the note;
  `[[Dashboard.base]]` is the Base.
- `[[a/N]]` with both `a/N.md` at the vault root and `wiki/a/N.md` is the
  vault-root note.
- Links to other formats, such as `[[Figure 1.png]]`, need the extension.

## After matching

- More than one candidate: candidates ignored by a `.gitignore` inside the
  vault are dropped when at least one candidate is not ignored. If more than
  one remains, the link is reported in `ambiguous_targets`.
- No candidate: a link that names an existing file under a dot-prefixed
  directory, or a dot-prefixed file itself (`[[.secret]]` for
  `wiki/.secret.md`), is reported in `hidden_target_links` with reason
  `hidden-target-exists-not-indexed`. On a platform that cannot check such a
  path without following symlinks, a link naming a dot-prefixed path is
  reported there with reason `hidden-target-status-unverified` instead. An
  allowlisted target goes to `allowlisted_dangling_links`; anything else is a
  `dead_links` entry with reason `target-not-found`.
- One candidate: heading, block, PDF and Base view fragments are checked
  against that file.

## Ambiguous on purpose

When no exact path in step 1 picks the file, the engine does not guess
between these, because a wrong guess would hide a link that can open the
wrong file:

- two files with the same name in different folders (also listed in
  `duplicate_basenames` for Markdown pages), unless one of them sits at the
  exact path the link names from the vault root or from `wiki/`: `[[N]]`
  with `wiki/N.md` and `wiki/a/N.md` is `wiki/N.md`, and with `N.md` at the
  vault root and `wiki/a/N.md` it is the vault-root `N.md`;
- same-stem `.canvas` and `.base` files with no `.md` note;
- a note and an unignored file with no extension of the same name;
- a note name and an alias on another note, unless the note sits at such an
  exact path: `[[X]]` with `wiki/X.md` and the alias `X` on `wiki/b/Y.md` is
  `wiki/X.md`;
- names that differ only by case or Unicode normalization;
- two files that both match a trailing path.

Adding the folder path resolves the cases where the files sit in different
folders. Files in the same folder need the extension: `[[a/N.base]]` picks
the Base beside `a/N.canvas`, and `[[a/N.md]]` picks the note beside an
extensionless `a/N`, while `[[a/N]]` stays ambiguous in both cases. Two
names in one folder that differ only by case or Unicode normalization stay
ambiguous even with the extension.

## What Obsidian Help documents

Checked on 2026-12-13 against these official pages:
[Internal links](https://obsidian.md/help/links),
[Aliases](https://obsidian.md/help/aliases) and
[Settings](https://obsidian.md/help/settings). They are also listed in
`config/upstream-references.json`. No native app observation was made for
this page.

Stated in Obsidian Help and matching the engine:

- A note link works with or without `.md`; Help shows both forms as links to
  the same note.
- Links to formats other than Markdown need the file extension.
- A folder path in a link without `./` or `../`, such as Settings'
  `[[Projects/Three laws of motion]]` example, starts at the vault root and
  uses `/`.

Not stated in those pages (engine policy or observed behavior; record a
native observation before treating any of it as Obsidian behavior):

- how Obsidian chooses between files with the same name. Settings lists
  three "New link format" options for the links Obsidian inserts: "Shortest
  path when possible" (the shortest unique path, which implies a bare name is
  not always unique), "Relative path to file" (a path relative to the current
  file) and "Absolute path in vault" (the full path from the vault root). It
  does not say how a link that is typed by hand is resolved;
- case-insensitive and Unicode-normalized matching;
- `.md` over same-stem `.canvas` or `.base`, and `Name.md.md` handling;
- whether a bare `[[alias]]` opens the note (Aliases says Obsidian inserts
  the file name with the alias as display text rather than the alias as the
  link destination, but not whether `[[alias]]` resolves);
- the `wiki/` page root fallback and the trailing-path fallback;
- how a relative path link is resolved, including `./` and `../`
  wikilinks;
- `.gitignore` filtering and the dot-prefixed file and directory rule.

Known divergence from the documented rule: Help says formats other than
Markdown need the extension, but the engine also resolves extensionless links
to `.canvas` and `.base` files (`[[Map]]` to `Map.canvas`). Lint is therefore
more lenient than the documented rule for those two formats. The `.md`
preference agrees with the documented rule wherever a `.md` note exists.

Possible divergence, not yet observed: Settings documents relative path links
as a link format, but the engine treats a wikilink as relative to its note
only when it starts with `./` or `../`. If Obsidian writes relative links
without that prefix, a link such as `[[b/N]]` in `wiki/a/Note.md` meaning
`wiki/a/b/N.md` is instead tried from the vault root, then under `wiki/`, then
as a trailing path, and resolves to `wiki/b/N.md` when that file exists. Help
does not show what the relative format writes, so this needs a native
observation.

Current behavior to review (follow-ups, no engine change yet): a `./`
wikilink that matches nothing beside its note falls through to the vault
root, `wiki/` and trailing path steps (see step 1), so `[[./N]]` can resolve
to a note in another folder.

Record these cases with the native conformance procedure in
`$PRODUCT_ROOT/docs/native-conformance.md` before changing the engine.
