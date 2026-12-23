# Visual Customization

`claude-obsidian.py init` already seeds a baseline `.obsidian/snippets/vault-colors.css` and enables it in `.obsidian/appearance.json`. Post-init knowledge transactions intentionally refuse writes inside `.obsidian/`; treat the expanded stylesheet below as an optional manual customization for the user to edit in Obsidian.

---

## Contents

- [Optional Expanded CSS Snippet](#optional-expanded-css-snippet)
- [Enable the Snippet](#enable-the-snippet)
- [Graph View Groups](#graph-view-groups)
- [Custom Callouts](#custom-callouts)
- [Theme compatibility](#theme-compatibility)

## Optional Expanded CSS Snippet

To extend the seeded `.obsidian/snippets/vault-colors.css` with custom callouts and folder colors, the user can edit `.obsidian/snippets/vault-colors.css` inside their vault:

The callout rules need Obsidian 1.13 or newer. Since that version
`--callout-color` takes a CSS color such as `rgb(209, 105, 105)`, and the older
bare form `209, 105, 105` no longer works. Source, opened 2026-12-22:
[Obsidian API changelog](https://github.com/obsidianmd/obsidian-api/blob/master/CHANGELOG.md),
section 1.13.0. If custom callouts in a vault lost their color, tell the user
which lines to change.

```css
:root {
  --wiki-concept: #4fc1ff;
  --wiki-entity: #c586c0;
  --wiki-source: #6a9955;
  --wiki-question: #dcdcaa;
  --wiki-comparison: #d16969;
  --wiki-meta: #569cd6;
}

/* Folder colors in file explorer (generic wiki layout) */
.nav-folder-title[data-path^="wiki/concepts"]    { color: var(--wiki-concept); }
.nav-folder-title[data-path^="wiki/entities"]    { color: var(--wiki-entity); }
.nav-folder-title[data-path^="wiki/sources"]     { color: var(--wiki-source); }
.nav-folder-title[data-path^="wiki/questions"]   { color: var(--wiki-question); }
.nav-folder-title[data-path^="wiki/meta"]        { color: var(--wiki-meta); }

/* Custom callouts */
.callout[data-callout='contradiction'] {
  --callout-color: rgb(209, 105, 105);
  --callout-icon: lucide-alert-triangle;
}
.callout[data-callout='gap'] {
  --callout-color: rgb(220, 220, 170);
  --callout-icon: lucide-help-circle;
}
.callout[data-callout='key-insight'] {
  --callout-color: rgb(79, 193, 255);
  --callout-icon: lucide-lightbulb;
}
.callout[data-callout='stale'] {
  --callout-color: rgb(128, 128, 128);
  --callout-icon: lucide-clock;
}
```

---

## Enable the Snippet

Tell the user: Settings > Appearance > CSS Snippets > open folder > edit `vault-colors.css` > click the refresh icon > toggle it on.

---

## Graph View Groups

Guide the user to set these in Graph View settings (click the settings icon in the graph view). Frontmatter queries work across generic, LYT, PARA, and Zettelkasten modes:

| Query | Color |
|-------|-------|
| `[type:concept]` | Blue (`#4fc1ff`) |
| `[type:entity]` | Purple (`#c586c0`) |
| `[type:source]` | Green (`#6a9955`) |
| `[type:question]` | Yellow (`#dcdcaa`) |
| `[type:comparison]` | Red (`#d16969`) |
| `[type:meta]` | Slate Blue (`#569cd6`) |

---

## Custom Callouts

The snippet above adds **four custom callout types** beyond Obsidian's built-in set (`note`, `abstract`, `tip`, `warning`, `info`, `todo`, `success`, `question`, `failure`, `danger`, `bug`, `example`, `quote`). The `vault-colors.css` that `init` creates colors folders only; it has no callout rules. The four types get their color and icon only after the user adds the snippet above. Without it, they fall back to default callout styling (still readable, just plain).

| Custom callout | Color | Icon | Use for |
|---|---|---|---|
| `contradiction` | reddish-brown (rgb 209,105,105) | `lucide-alert-triangle` | New source conflicts with existing claim |
| `gap` | beige (rgb 220,220,170) | `lucide-help-circle` | Topic has no source yet |
| `key-insight` | bright blue (rgb 79,193,255) | `lucide-lightbulb` | Important takeaway worth highlighting |
| `stale` | gray (rgb 128,128,128) | `lucide-clock` | Claim may be outdated, source older than threshold |

### Usage

Use these in wiki pages to flag important states:

```markdown
> [!contradiction] Title
> [[Page A]] claims X. [[Page B]] says Y. Needs resolution.

> [!gap] Title
> This topic has no source yet. Consider finding one.

> [!key-insight] Title
> The most important takeaway from this section.

> [!stale] Title
> This claim may be outdated. Source was from 2022.
```

### Why custom callouts (vs built-in)

The four custom types map to wiki-specific concepts that don't fit cleanly into Obsidian's default set:

- `contradiction` is more specific than `warning`: it signals a **resolvable conflict** between two wiki pages, not a generic warning.
- `gap` is more specific than `question`: it signals a **missing source**, an actionable improvement.
- `key-insight` is more specific than `tip`: it marks **the** most important takeaway from a section, used sparingly.
- `stale` has no built-in equivalent: it signals time-based decay of a claim.

If you don't want custom callouts, replace them with built-ins:
- `[!contradiction]` → `[!warning] Contradiction`
- `[!gap]` → `[!question] Gap`
- `[!key-insight]` → `[!tip] Key insight`
- `[!stale]` → `[!warning] Stale`

---

## Theme compatibility

The snippet uses standard CSS variables and does not require a community theme.
If the user chooses a theme, verify contrast and selector behavior in the
installed Obsidian version before recommending it for accessibility-sensitive
work.
