# U-Jaga! design system (JEBAT Stealth-Dark Tactical, anti-slop)

Applies to `web/` (operator console, marshal page, phone page) and the deck. One job: let an operator decide in seconds whether a lane is really blocked and what to do next.

## Principles
1. **Task flow first.** The screen answers, in order: Is something wrong? Where? How sure are we? What do I press next?
2. **Honest data.** No invented numbers. Null shows "n/a". Synthetic data says SYNTHETIC. Mocked 5G parts say "simulated".
3. **Colour never carries meaning alone.** Every status has a word and an icon shape as well as a colour.
4. **Calm by default.** NORMAL is quiet. Motion and saturation are reserved for things that need action.
5. **Simple.** One dark theme, a handful of components, no decoration that does not carry information.

## Tokens (CSS custom properties)
Contrast ratios computed against the three surfaces (ink / panel / raised). All pass WCAG AA 4.5:1 for text.

| Token | Value | Use | On ink / panel / raised |
|---|---|---|---|
| `--ink` | `#030303` | page background | n/a |
| `--panel` | `#0B0D10` | cards, console panels | n/a |
| `--raised` | `#12161B` | inputs, hovered rows, map base | n/a |
| `--line` | `#1C2128` | borders | n/a |
| `--line-strong` | `#2D3540` | focus-adjacent borders, dividers | n/a |
| `--text` | `#E8EAED` | body and headings | 17.1 / 16.1 / 15.1 |
| `--muted` | `#8B949E` | secondary text, labels | 6.7 / 6.3 / 5.9 |
| `--accent` | `#FF6A00` | brand, primary action (signal orange, as in the brief) | 7.2 / 6.8 / 6.3 |
| `--on-accent` | `#030303` | text on orange buttons | 7.2 |
| `--live` | `#22D3EE` | live data, links, selection (cyan) | 11.4 / 10.8 / 10.0 |
| `--watch` | `#FFB020` | WATCH, UNVERIFIED (amber) | 11.3 / 10.6 / 9.9 |
| `--incident` | `#FF5C5C` | INCIDENT, errors | 6.8 / 6.4 / 6.0 |
| `--ok` | `#3DDC84` | NORMAL, CLEARED | 11.6 / 10.9 / 10.2 |
| `--focus` | `#22D3EE` | focus ring, 2 px plus 2 px offset | n/a |

Light fallback for bright projectors: same variable names, set under `[data-theme="light"]`, enabled with `?theme=light`. Dark is the default.

Purple from the JEBAT palette is not used. The product needs five meanings (brand, live, watch, incident, ok), and a sixth colour would be decoration.

## Type
- UI: `"Space Grotesk", "Inter", system-ui, sans-serif`. Data and times: `"JetBrains Mono", ui-monospace, monospace` with tabular numbers.
- **Offline rule:** no web fonts from the network. Declare the fonts with `local()` sources so they are used if installed on the venue laptop, and fall back to the system stack otherwise. To bundle them, drop the licensed `.woff2` files in `web/fonts/` and add `url()` sources. Do not assume they are present.
- Sizes: 12, 14, 16, 20, 28. Weights 400 and 600 (700 only for the state banner). Headings upright, never italic. Line length under 70 characters in prose.

## Layout
- Operator console, desktop: header (brand, SYNTHETIC label, connection), then a two-column grid: map and state banner on the left, incident panel and timeline on the right, metrics and eval below.
- Marshal page: single column, large type, one primary block at a time.
- Verify at **320, 375, 414, 768 and 1280 px**, no horizontal scroll, tap targets at least 44 px on touch pages.

## The eight component states
Every interactive component defines all eight, or states in a comment why one does not apply. This is our reading of the JEBAT "8 states" rule.
1. default 2. hover 3. focus-visible 4. active (pressed) 5. disabled 6. loading 7. empty 8. error

Examples: the Approve diversion button is **disabled** until Confirm is done, with the reason in a tooltip and an `aria-describedby` line. The map is **empty** with "No active scenario. Pick one to start." The evidence panel is **loading** while a snapshot loads and **error** when it fails, falling back to the telemetry sparkline.

## Status language
| State | Colour | Icon shape | Word on banner | One-line explanation (examples) |
|---|---|---|---|---|
| NORMAL | ok | circle | Normal | "Traffic flowing. Lanes available." |
| WATCH | watch | diamond | Watching | "Short stop, small queue. Not raising an advisory." |
| UNVERIFIED | watch | triangle | Needs confirmation | "Camera feed is 12 s old and disagrees with the road sensor." |
| INCIDENT | incident | square | Incident | "Access lane blocked 24 s. Six vehicles queued." |
| RESPONSE | live | arrow | Responding | "Diversion approved. Marshals dispatched." |
| CLEARED | ok | check | Cleared | "Lane reopened. Timeline closed." |

## Decoration rules
- **CRT scanlines:** allowed only as a faint (under 4% opacity) overlay behind the map. Off under `prefers-reduced-motion`, `prefers-contrast: more` and on the marshal page. Never over text.
- **Glow:** none on text. A single soft glow on the active incident marker is allowed.
- **Motion:** the diversion line's dash animation and the incident marker pulse only. Everything stops under `prefers-reduced-motion`.
- No gradients on text, no glassmorphism cards, no emoji as icons, no stat cards with decorative numbers, no stock hero blocks, no drawn-from-scratch window chrome or fake scrollbars, no italic headings.

## Anti-slop gate (run before every screenshot, demo and deck export)
Score each axis 1 to 5. Any axis under 3 means revise before showing anyone. These six axes are our own working version of the JEBAT critique gate, not a copy of an external standard.

| Axis | Question | Fail looks like |
|---|---|---|
| Task flow | Can a new operator find the next action in 5 seconds? | Equal visual weight on everything |
| Hierarchy | Is the state banner the loudest thing when something is wrong? | Decorative elements competing with the alert |
| Data honesty | Is every number measured, labelled synthetic, or marked n/a? | A "99%" tile with no source |
| State coverage | Are all eight states designed for each control? | Buttons that look enabled but do nothing |
| Accessibility | Contrast, focus ring, keyboard path, reduced motion, text alternatives? | Colour-only status, no visible focus |
| Distinctiveness | Does it look like U-Jaga!, not a dashboard template? | Default card grid with random gradients |

Record the scores and fixes in the PR or commit message when a screen changes.

## Deck
Reuse the same tokens. Dark slides, one idea per slide, the live console screenshot as the hero on the demo slide, numbers only with a source line ("measured by eval harness, SYNTHETIC" or "measured on phone, U Mobile 5G, date").
