# Visual report design

The **report is a single, self-contained HTML file** (inline CSS and JS, no
external dependency, system fonts with fallback). All appearance is dictated
by the owner's design contract (§1 to §12). The contract itself is not shipped in
this repository, so `app/static/report.css` is the implementation source of
truth. This doc only maps the anatomy and the implementation.

## Contract identity (§1 to §4 of the contract)

- **Dark navy** (`--bg-0/--bg-1`), text that is truly readable.
- **Frosted glass (glassmorphism) with judgment**: ONLY on elements that
  **float**: header, side index, stats bar, menus, and status panels.
  **Long-form text always on a solid surface**.
- Forbidden: gradient text, neon glow, emojis, "AI look"
  (identical-3-cards, giant hero, promotional text). The full list is in contract
  §2. Colors/spacing/radii come **only** from the contract variables §3.

## Source of truth

| File | Role |
|---|---|
| `app/static/report.css` | `:root` token block + all rules + `@media print`; inlined verbatim into `report.html` |
| `app/templates/report.html` | semantic Jinja2 shell (skip link, header, title, hero, stats, TOC, article, references, Export menu, scroll-spy) |
| `services/report.py` | markdown → HTML conversion, `nh3` sanitization, trusted decoration, anchors, TOC, stats, hero, final assembly |
| `services/exports.py` | `report.md`, `report.docx`, `report.pdf` |

## Report anatomy

| Element | Rule |
|---|---|
| Header | Small uppercase line (`[NOME] · RELATÓRIO DE PESQUISA` [NAME · RESEARCH REPORT]) + large centered serif title (40 to 52px per profile) |
| Hero image | Below the title; comes **from the source registry** (URLs returned by search, normalized by `ImageService`), with a mono caption and credit linked to the origin page. When the run folder holds local bytes (`images/`), the renderer embeds a `data:` URI; without an image, the `<figure>` is omitted. |
| Stats bar | Glass: duration, rounds, queries, URLs analyzed, model, and search provider (`tabular-nums`). An unrecoverable field is **omitted** along with its label, never a placeholder dash, `0`, or an estimate. |
| Fixed side index | Generated from `h2`/`h3` with **unique anchors** (folded diacritics, spaces → hyphen, `-2`/`-3` suffix on collision); the visible section gets a 2px `--accent` bar and `aria-current="true"` via inline `IntersectionObserver`. |
| Executive summary | First paragraph with a **drop cap** in `--warm` (`initial-letter` with `float` fallback); the `RESUMO EXECUTIVO` [EXECUTIVE SUMMARY] label appears in the `technical` and `executive` profiles. |
| `[Sx]` citations | Become `<sup class="cite"><a href="#S1" title="...">1</a></sup>`; the target is the `<li id="S1">` in the references. |
| Export menu | Native `<details>`, top right: PDF, DOCX, Markdown, HTML. An artifact that was not written becomes `... indisponível` [unavailable] with `aria-disabled="true"` and **no href**. |
| Body | Single reading column (66ch), serif 18px/1.7, solid `--bg-1` background, no glass. |
| References | `<footer class="refs">` with `<ol>` and one `<li id="Sx">` per source; the URL is the **link text**, so it appears in full on screen and in the PDF. |

## Presentation profiles (D-06)

Same layout and same tokens; only density, emphasis, and framing change via
`data-preset`:

| Lever | `blog` | `technical` | `executive` |
|---|---|---|---|
| h2 rhythm | `--s-8` 72px | `--s-6` 32px | `--s-7` 48px |
| Title | 52px | 44px | 48px |
| Index depth | h2 | h2 + h3 | h2 |
| Summary | lede without label | `RESUMO EXECUTIVO` + `--bg-2` panel | label + solid panel |
| Data | table/code as is | table/code with `--bg-2` surface | code without surface |
| Headings | plain | h3 in `--text-2` | h2 with `--line` top rule |

All three profiles pass the same 9 contract checks.

## Print and PDF (contract §10)

The `@media print` sheet in `report.css` **is** the PDF sheet: WeasyPrint
renders the same `report.html`. **White** background, no glass, no index, and
no menu; **A4**, **20mm/18mm** margins, serif body 11pt/1.55; short header via
`string-set`, footer **"Página X de Y"** [Page X of Y]; sensible breaks
(headings never orphaned; figures/tables do not split in half); references
with the URL in full.

Without Pango/GTK on the host, `report.pdf` is not written: the `export` stage
logs the warning with the message **"Não foi possível gerar o PDF. O
relatório em HTML está disponível."** ["Could not generate the PDF. The HTML
report is available."] and the instruction to print from the browser; the
menu shows "PDF indisponível" [PDF unavailable] and HTML/Markdown/DOCX remain
normal.

## Content conversion and sanity

- **Conversion with `markdown`** (tables, fenced code, lists); the body is
  sanitized with **`nh3`** (scripts and `on*` removed; `<details>`/`<summary>`
  kept). Only then is the trusted shell (CSS, index JS, TOC, menu, stats)
  assembled. The final document is not re-sanitized (D-01).
- **Callouts** `> **Destaque.**` / `> **Atenção.**` become a `blockquote` with
  the class emitted by the repository code, never by the article body.
- **Markdown** (`report.md`): article + generated index + references.
- **DOCX**: real headings, lists, and tables; images only with local bytes
  (PNG/JPEG by magic bytes, 5 MB per image); no invented colors.
- **No form and no external scripts** in the generated HTML. The 9 contract
  checks (`tests/test_design_contract.py`) read the generated document, not
  just the source files.
