# Spec Delta: Cube Grid Progress Visualization

## Purpose

Defines the compact cube grid work visualization and live activity signifier in `progress.html` and `gamma`'s reporting rules.

## ADDED Requirements

### Requirement: Self-contained CSS cube grid in progress template
`references/progress.html` SHALL render a slice-grouped cube grid where each task is a compact color-coded cube showing its identifier (`t1..tN`), hover metadata, status class (`queued`, `building`, `review`, `hold`, `pass`, `merged`, `stopped`), and anchor link to its detail row. The page SHALL stay self-contained with inline CSS only, zero scripts or external assets, and light/dark `prefers-color-scheme` styles.

#### Scenario: Template contains cube grid markup, matching anchor targets, and zero scripts
- **WHEN** `references/progress.html` is inspected
- **THEN** it defines the cube grid section, status classes, slice row anchor `id="{{SLICE_SLUG}}"` matching `href="#{{SLICE_SLUG}}"`, task detail table rows with `id="{{SLICE_SLUG}}-{{TASK_ID}}"` (columns: Task, Status, Round, Commits, Summary / Verdict) matching `href="#{{SLICE_SLUG}}-{{TASK_ID}}"`, zero `<script` tags or external asset URLs, and `@media (prefers-color-scheme: dark)` styles.

### Requirement: Active work signifier respecting reduced motion
Cubes in active execution states (`building` and `review`) SHALL display a distinct visual activity signifier (activity indicator and CSS pulse animation) that is disabled when `@media (prefers-reduced-motion: reduce)` matches.

#### Scenario: Active cube has reduced-motion guard
- **WHEN** the inline CSS of `references/progress.html` is inspected
- **THEN** it defines a CSS animation for active cubes and explicitly disables animation under `@media (prefers-reduced-motion: reduce)`.

### Requirement: Legacy slice fallback and gamma instructions
When a slice has no decomposed tasks, the grid SHALL support rendering one slice-level cube per slice. `plugins/gauntlet/agents/gamma.md` SHALL instruct `gamma` to populate the cube grid from each slice's `tasks` (or fall back to one cube per slice when `tasks` is absent) and report facts without commentary.

#### Scenario: Gamma definition documents cube grid and fallback
- **WHEN** `plugins/gauntlet/agents/gamma.md` is inspected
- **THEN** it instructs `gamma` to populate the slice-grouped task cube grid (`t1..tN`) and fall back to one cube per slice when no tasks exist.
