# 007 · Pre-build plan stage and durable gate status

**Status:** Approved for OpenSpec · **Extends:** 001, 002, 004, 005, 006 · **Drafted:** 2026-12-24

## Summary

Promotes slicing into a dedicated **Plan** stage inside intake, running after the pre-flight spec critic passes and before build orchestration starts (`PRD → Grilling → OpenSpec → Gate → Plan → Operator Approval → Build`). The Plan stage produces a durable, human-reviewable execution plan containing slices, slice-scoped tasks (`t1..tN`), dependencies, and merge order, while recording the pre-flight gate verdict durably so companion visualization floors can display pre-build project progress and queued work cubes before a build loop launches.

## Problem

- **No human-reviewable execution plan before building begins.** Today the slicer runs inside the orchestrator only after a build loop starts, so operators cannot inspect the concrete slice breakdown, `t1..tN` tasks, file overlaps, or merge order before builders begin creating worktrees and writing code.
- **Pre-build progress is invisible to companion floors.** Because neither the pre-flight spec critic verdict nor the slice/task plan exists in durable form before loop launch, visualization tools cannot show projects progressing through Gate and Plan or preview queued tasks.
- **Critic bars lack a durable out-of-workspace home.** Running slicing before orchestration requires keeping critic evaluation bars out of the project workspace so builders cannot inspect them.

## Goals

- Add an explicit **Plan** stage to intake after the pre-flight spec critic passes and before operator build approval.
- Produce a durable, human-reviewable and machine-readable execution plan for each change (tracer bullet, vertical slices, `t1..tN` tasks with dependencies, file-overlap matrix, and merge order) while storing critic bars outside the project workspace.
- Record pre-flight spec critic verdicts durably so status tools and companion visualization floors can observe Gate pass/hold state before a build loop starts.
- Have the orchestrator consume an existing approved plan directly rather than re-slicing from scratch, while remaining backward compatible with changes that have no pre-build plan.

## Non-goals

- Running the pre-flight spec critic after planning (the spec critic validates PRD and OpenSpec first so the slicer never slices an invalid specification).
- Changing the builder/critic loop rules, task worktree mechanics, or human review gate defined in PRD 006.
- Requiring manual registration of plans in an external database.

## Users and scenarios

- *"After the spec critic passes my PRD and OpenSpec change, the slicer produces a concrete execution plan showing every slice, its `t1..tN` tasks, dependencies, and merge order so I can review and approve it before any builder starts."*
- *"Before I launch a build loop, my companion workflow map already shows the project at Gate PASS and Plan Ready, with the planned `t1..tN` tasks visible as queued squares."*
- *"When I approve the plan and start the orchestrator, it loads the approved plan directly, registers the planned tasks, and starts building without re-slicing."*
- *"If I start the orchestrator on an older change that has no pre-build plan, it falls back to running the slicer just like before."*

## Requirements

### Dedicated Plan stage in intake

- **R1**: The intake workflow enforces the ordered sequence `PRD → Grilling → OpenSpec → Gate → Plan → Operator Approval → Build`.
- **R2**: After the pre-flight spec critic returns PASS on the PRD and OpenSpec change, intake invokes the slicer to generate a durable execution plan attached to the change.
- **R3**: The execution plan contains both human-readable slice details (tracer bullet, vertical slices, slice-scoped `t1..tN` tasks where each task is described by the concrete purpose or functionality it delivers alongside verification, dependencies, file-overlap matrix, merge order, and integration step) and a structured machine-readable summary of slices and tasks (including each task's delivered purpose) so companion tools can report and preview queued work by what it delivers before build start.
- **R4**: Critic evaluation bars generated during planning are never stored inside the project workspace or execution plan; they are kept in a separate durable user-state location inaccessible to builder prompts.
- **R5**: Intake requires explicit operator approval of the execution plan before handing off to the build orchestrator.

### Durable pre-flight gate verdict

- **R6**: Gauntlet provides a command to durably record a pre-flight spec critic verdict (`PASS` or `HOLD`, with any gap text verbatim, PRD reference, and timestamp) scoped to a project and change, without interfering with existing loop state files or status checks.
- **R7**: Both intake and the orchestrator record the pre-flight spec critic outcome using this mechanism so external visualization tools can observe Gate status before and during builds.

### Orchestrator plan consumption and backward compatibility

- **R8**: When starting a build loop for a change that already has an approved execution plan and matching out-of-workspace critic bars, the orchestrator loads them directly and registers the planned slices and `t1..tN` tasks into loop state instead of re-slicing; if the approved execution plan exists but its local critic bars are missing (for example on another machine), the orchestrator invokes the slicer solely to regenerate the missing out-of-workspace critic bars against the approved plan without altering the plan; if no execution plan exists, it invokes the slicer as before.
- **R9**: Existing changes without a pre-build execution plan, existing loop state files, and existing tests remain valid without migration, and all supported agent harnesses stay synchronized with updated role definitions, skills, and server tools while preserving read-only role boundaries.

## Settled decisions

- **D1 (2026-12-24)**: Pre-flight spec gating runs before slicing (`PRD → OpenSpec → Gate → Plan → Build`) so the slicer never slices an unvalidated specification.
- **D2 (2026-12-24)**: The dedicated Plan stage runs the slicer to produce a durable, operator-approved execution plan containing slices, `t1..tN` tasks, dependencies, and merge order before orchestration starts.
- **D3 (2026-12-24)**: Critic bars remain strictly excluded from the workspace plan artifact so builders never see them.

## Superseded decisions

None. Extends PRDs 001, 002, 004, 005, and 006 without contradicting active settled decisions.

## Open questions

None. All design trade-offs were decided during intake on 2026-12-24 (D1–D3).
