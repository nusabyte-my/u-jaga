# UI patterns to adopt (from public component catalogues, re-implemented in vanilla CSS and JS)

Wed 9 Dec, 01:00. Research notes for the UX iteration in `docs/UX_REVIEW.md`.

## What we looked at and what we did not do
- **Looked at:** SmoothUI's public API (suggest, component detail with source) for `ai-task-list`, `animated-stepper` and `ai-reasoning`. Watermelon UI's catalogue request timed out, so nothing from it is used. Motion and OpenPanel were not needed.
- **Did not install anything.** These are React and shadcn components (they need React, Tailwind and the `motion` package). Our console is plain HTML, CSS and ES modules, with no build step, no CDN and no network at the venue. Installing them would break the offline rule and add a toolchain with a day left.
- **We borrow the design logic, not the code.** The snippets below are our own implementation of general techniques (SVG stroke-dash, CSS grid collapse, gradient shimmer). **We did not check SmoothUI's licence.** Do not paste their source into the repo without reading it. If anyone wants to reuse code verbatim, check the licence on the component's docs page first.

## Principles worth stealing
1. **Only the running thing animates.** Completed items settle and go quiet. Motion must mean "work is happening", never decoration. (From `ai-task-list` and `ai-reasoning`.)
2. **Counts come from the data.** A header like "3 of 7 stages" is computed from the rows, so it can never disagree with them.
3. **Drawn, not faded.** A completion check that draws itself reads as an act. Pure CSS, and `prefers-reduced-motion` handled in CSS with no script branch.
4. **Report the duration and get out of the way.** When a process finishes, collapse the detail after a short beat (about 600 ms) and keep a one-line summary ("Held back by the red-light guard for 34 s").
5. **Once a person opens or closes a panel, stop deciding for them.** Auto-collapse must not fight the user.
6. **Keyboard model for step controls:** arrow keys move between steps, with a direction-aware transition.

## Where each pattern lands in U-Jaga!
| Our screen | Pattern | How it adapts |
|---|---|---|
| **Agent pipeline strip** (Perceive, Detect, Verify, Analyze, Plan, Alert, Human) | Task list | Statuses map as `idle` to pending, `ok` to done, `hold` to a new **held** state (amber, a pause glyph, "stopped by a guard"), `alert` to the running emphasis. Only the stage that is currently deciding gets the travelling underline. Header text computed from the data: "5 of 7 stages clear, 1 holding" |
| **Stage detail and trace** | Reasoning disclosure | A button with `aria-expanded`. Open automatically while an incident or hold is live, collapse 600 ms after it resolves, show a one-line summary with the measured duration. Manual toggle stops the auto behaviour |
| **Response steps** (Confirm, Approve diversion, Dispatch, Clear) | Stepper | A progress line that fills as steps complete, the current step is the only primary button, finished steps show the drawn check, and `Dismiss as false alarm` stays secondary. Not click-to-navigate: steps unlock in legal order only |
| **Presenter mode** (six demo beats) | Stepper with keyboard model | Horizontal numbered beats, ArrowRight and ArrowLeft move between them, Space advances, a direction-aware slide for the caption. Each beat loads its scenario |
| **Time-to-alert race** | No catalogue match; custom | Three horizontal bars on one shared time axis, filled from the engine clock. Reduced motion: no animation, values shown as text |
| **Job panel for video analysis** | Reasoning disclosure | Shimmer on the title only while the job runs, then "Analyzed in 42.1 s", then collapse |

## Our own snippets (standard techniques, not copied)
**Drawn check, pure CSS, reduced motion handled in CSS**
```css
.step__check { stroke: var(--ok); fill: none; stroke-linecap: round; stroke-width: 1.6;
  stroke-dasharray: 1; stroke-dashoffset: 1; animation: step-draw 220ms ease-out forwards; }
@keyframes step-draw { to { stroke-dashoffset: 0; } }
@media (prefers-reduced-motion: reduce) { .step__check { animation: none; stroke-dashoffset: 0; } }
```
```html
<svg viewBox="0 0 14 14" aria-hidden="true" width="14" height="14">
  <rect x="1" y="1" width="12" height="12" rx="3.5" class="step__box"/>
  <path class="step__check" pathLength="1" d="M3.5 7.5 L6 10 L10.5 4.5"/>
</svg>
```
**Travelling underline only on the active stage**
```css
.stage[data-status="alert"] .stage__label { background:
  linear-gradient(90deg, var(--accent) 0 30%, transparent 30%) 0 100% / 200% 2px no-repeat;
  animation: stage-run 1.4s linear infinite; }
@keyframes stage-run { from { background-position: -100% 100%; } to { background-position: 100% 100%; } }
@media (prefers-reduced-motion: reduce) { .stage[data-status="alert"] .stage__label { animation: none;
  background-position: 0 100%; background-size: 100% 2px; } }
```
**Collapsing detail with no height measurement**
```css
.detail { display: grid; grid-template-rows: 0fr; transition: grid-template-rows 250ms ease-out; }
.detail[data-open="true"] { grid-template-rows: 1fr; }
.detail > div { min-height: 0; overflow: hidden; }
@media (prefers-reduced-motion: reduce) { .detail { transition: none; } }
```
**Shimmer only while working**
```css
.working { background: linear-gradient(90deg, currentColor 0 35%, color-mix(in oklab, currentColor 25%, transparent) 50%, currentColor 65% 100%) 0 0 / 200% 100%;
  -webkit-background-clip: text; background-clip: text; color: transparent; animation: shimmer 1.8s linear infinite; }
@keyframes shimmer { from { background-position: 200% 0; } to { background-position: -200% 0; } }
@media (prefers-reduced-motion: reduce) { .working { animation: none; background: none; color: inherit; } }
```
Each snippet needs the DESIGN.md checks: colour is never the only signal (the held state also has its own glyph and word), eight component states on every control, contrast of the amber on `--panel` at least 4.5:1 (already 10.6:1 for `--watch`).

## Why this matters for the score
- **Demo (35%):** the strip makes the pipeline visible in the first 5 seconds of the demo, and the stepper removes the "where do I click" fumble.
- **AI use (15%):** the held-by-guard state shows the AI-adjacent reasoning stopping a false alarm, which is the story.
- **Anti-slop:** the motion rules (only active things move, reduced motion respected) are exactly the discipline `docs/DESIGN.md` asks for.
