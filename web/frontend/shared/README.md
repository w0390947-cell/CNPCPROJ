# Frontend shared layer

## Responsibility and ownership

- **Owner:** frontend maintainers; simulation domain maintainers review changes that alter displayed domain terminology.
- **Responsibilities:** stable cross-feature API adapters, presentation helpers, and reusable page chrome or UI components.
- **Non-responsibilities:** electrical calculations, control or safety decisions, feature workflows, and duplicate API contract models.

## Public modules

- `api/`: generated or shared API access and contract-facing helpers.
- `lib/region-presentation.ts`: the single Web presentation mapping from stable internal region codes to user-facing names.
- `lib/execution-display-text.ts`: formats source/boundary prose at render sites. It removes repeated comparisons with field measurements and shortens observation/execution labels while retaining numerical assumptions and technical conclusions. Stored metadata, API values, replay inputs and exports retain their original text; never apply this helper to identifiers or entire result objects. Platform/page names and service connection labels retain their existing simulation terminology.
- `ui/scientific-workspace.module.css` supplies the page grid, headings, tabs and plot colors. Apply its `palette` class directly to portaled controls so they inherit the workspace colors when rendered outside the grid.
- `ui/typography.css` defines the shared system font stacks, text sizes, line heights, control height and keyboard focus ring. Use the text size tokens in feature styles. Desktop forms use the shared control height and results use compact text with aligned digits.
- `ui/result-panel.tsx`, `ui/evidence-chart.tsx`, `ui/run-verdict.tsx` and `ui/execution-controls.module.css` supply common result panels, curves, verdicts and playback styling for single-grid and cluster workspaces. Each workspace supplies its own recorded data and navigation actions.
- `ui/platform-chrome.tsx`: common page header and navigation.

  The main navigation links to the single-grid and cluster dashboards, the device lab, and the research workspace. The legacy `/patent2` route redirects to the cluster dashboard and preserves the simulation identifier. The home route and the legacy `/single-microgrid` route redirect to `/single-optimization`, preserving historical simulation links. The cluster dashboard includes the overview.
- `lib/simulation-pages.ts`: labels and destinations for the three general simulation scenarios, shared by navigation and device-lab task links. A task link includes its simulation ID on the corresponding dashboard.

User-facing region names use the shared presentation mapping instead of maintaining duplicate code-to-name lists.

## Dependency and compatibility rules

- `shared` must not import from `features`, page entry points, or application composition code.
- Internal identifiers, API payloads, equipment IDs, and bus IDs continue to use raw region codes.
- Unknown region codes are displayed unchanged so newly introduced backend values are not mislabeled or hidden.
- The listed regions are parameterized synthetic demonstration models; their display names must not imply a verified field network.

## Verification

- Unit tests for shared presentation helpers live in `tests/`.
- Run `node tests/e2e/workspace-theme.mjs` against the local frontend with `RESEARCH_CHROME_URL` set to a test browser debugging origin. It checks the reference palette, responsive layout, research navigation and popups.
- Consumers are covered by TypeScript checks, frontend linting, and the production build.
