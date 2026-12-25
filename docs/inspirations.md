# Inspirations and credits

This project **combines ideas** from existing research systems and papers.
The ideas are credited here; **the implementation is original end to end**.

## Sources of inspiration

- **STORM** (Stanford OVAL): deep-research environment with multiple
  perspectives and simulated interviews before writing. MIT license
  (permissive; verified in the GitHub API on 2026-10-23).
- **gpt-researcher**: research agent in rounds with planning and
  citations.
- Papers on search-guided research systems (retrieval-augmented generation,
  multi-agent synthesis, and source verification) cited in the owner's
  document.

- Also informing the design: the rules of explicit budgeting and "best
  partial result with a warning" (resilience of conversational/deep research
  products in general).

## What was NOT taken (originality statement)

Per the project's license commitment (§12): the inspiration repositories use
permissive licenses (MIT and Apache-2.0, verified in the GitHub API on
2026-10-23). Even without a copyleft obligation, we adopt the strictest
standard in every way:

- **No code** from STORM, gpt-researcher, or the papers was copied;
- **No file structure** was reproduced (trees checked against the original
  repositories on 2026-10-23, with no overlap);
- **No third-party prompt text** was copied. All application prompts are
  original.

The implementation (MVC architecture without DAO, fail-closed live gate,
in-test provider doubles, pipeline, self-contained report) is original. The
names, the report format, and the texts (pt-BR) are original to this project.

## Licenses (reference)

| Project/paper | Role | License |
|---|---|---|
| STORM (Stanford OVAL) | inspiration: perspectives + interviews | MIT (permissive; verified 2026-10-23) |
| gpt-researcher | inspiration: research rounds + plan | Apache-2.0 (permissive; verified 2026-10-23) |
| Research papers | conceptual inspiration | authors' rights |
