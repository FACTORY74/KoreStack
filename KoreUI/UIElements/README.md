# UIElements

## Overview

UIElements is the shared UI shell layer for the Kore suite. It is not a runnable process — it is a static asset
library served by the KoreStack host and consumed by every Kore microservice.

Each app loads the shell via two includes:

```html
<link rel="stylesheet" href="/ui-elements/assets/css/chrome.css">
<script type="module" src="/ui-elements/assets/js/chrome.js"></script>
```

`chrome.css` and `chrome.js` are the single entry points. They re-export everything below so apps never need
to import individual files.

**Rule:** No UIElement component should be duplicated inside an application's own CSS or JS. UIElements takes
precedence. If an app needs a variant, it should be added here.

## Consistency rules

All browser pages in the suite should follow these baseline rules:

- import shared shell behavior through `/ui-elements/assets/js/chrome.js`
- use the shared shell CSS rather than redefining suite tokens locally
- initialize the top bar and app bar through the shared entry points
- pass shared suite URLs from `/suite-config.js` into the shell
- prefer event listeners over inline HTML event handlers

## Architecture summary

UIElements owns the outer shell and shared interaction language for the suite.

- shared: shell chrome, tabs, app bar, top bar, panels, workspace layout, token baseline, shell typography roles
- not shared: domain-specific editors, grids, canvases, or app-specific result rendering

Same shell, same tokens, same panel language. Different products keep their internals local.


---

## Asset Structure

```
KoreUI/UIElements/assets/
  css/
    chrome.css        ← bundle: @imports all CSS below
    tokens.css        ← design tokens (colors, typography, spacing, radii)
    topbar.css        ← top bar shell
    appbar.css        ← application bar shell
    app-menu.css      ← slide-out or dropdown app menu
    panels.css        ← kcui-panel / kcui-panel-header / kcui-panel-body
    forms.css         ← fields, buttons and inline toolbars
    content.css       ← responsive form grids, tables and feedback
    tabs.css          ← kcui-tab bar
    workspace.css     ← kcui-workspace split-pane layout
    tags.css          ← kcui-tag component
  js/
    chrome.js         ← bundle: re-exports all JS below
    suiteMeta.js      ← suite version constant
    icons.js          ← SUITE_ICONS SVG map + resolveIcon()
    svgicons.js       ← external icon-pack URL/image/gallery helpers
    theme.js          ← per-service accent color map + applyTheme()
    topbar.js         ← initTopbar()
    appbar.js         ← initAppBar()
    appMenu.js        ← app menu open/close
    tabs.js           ← renderTabs() + tab routing
    panels.js         ← panel resize helpers
    workspace.js      ← splitter drag behavior
    tags.js           ← createTag() + updateTag()
  icons/
    dazzle-line/      ← imported external SVG pack(s)
    README.md         ← import + usage instructions

KoreUI/UIElements/SVGicons/
  dazzle-line/        ← downloaded icon source files + manifest
  README.md           ← source folder workflow
  fonts/
    RobotoMono-*.ttf  ← suite typeface (Regular, Medium, SemiBold, Bold)
```

---

## Design Tokens (`tokens.css`)

All layout measurements, colors, and typography are defined as CSS custom properties on `:root`.

| Category | Key tokens |
|---|---|
| Heights | `--kcui-tab-h` (38px), `--kcui-appbar-h` (42px) |
| Radii | `--kcui-radius-sm` (0), `--kcui-radius-md` (2px) |
| Surfaces | `--bg`, `--bg-2`, `--panel`, `--surface`, `--surface-2` |
| Borders | `--border` (#1e2233), `--border-2` (#2b3148) |
| Text | `--text`, `--text-2`, `--text-dim` |
| Semantic colors | `--accent` (#4af77a), `--success`, `--warning` (#f08a24), `--danger` (#ff5f5f), `--info` (#6eb5ff) |
| Typography | `--kcui-text-body` (13px), `--kcui-text-label` (11px), `--kcui-text-caption` (10px) |
| Font stacks | `--kcui-font-ui`, `--kcui-font-code`, `--kcui-font-topbar` (all Roboto Mono → Cascadia Code → monospace) |

---

## Top Bar (`topbar.css` / `topbar.js`)

The top bar is the primary cross-suite navigation strip. It is fixed at the top of every page.

```
┌──────────────────────────────────────────────────────────────────────┐
│  [KoreStack] [KoreAgent] [KoreChat] [KoreData] … [KoreComms] │
└──────────────────────────────────────────────────────────────────────┘
```

Each entry is a `.ktopbar-item` link. The active service gets `.is-active` which draws a 2px accent underline
colored by that service's theme accent (`--topbar-accent`).
Register new service accents in `tokens.css` and reference the same token in `theme.js`, the Stack dashboard and the service UI. Without a theme entry the shared top bar inherits the host page's accent.

**Initialization:**

```js
import { initTopbar } from '/ui-elements/assets/js/chrome.js';

initTopbar({ currentService: 'koreagent' });
```

**Options:**

| Option | Default | Description |
|---|---|---|
| `mountId` | `'topbar'` | ID of the `<div>` to render into |
| `currentService` | `null` | Service key for active highlight |
| `urls` | `{}` | Override URL per service key |
| `iconSize` | `14` | SVG icon size in px |

---

## Application Bar (`appbar.css` / `appbar.js`)

The application bar sits directly below the top bar. It contains:
- **Left — brand block** (`.kappbar-brand`): service icon + overline label + title. Accent-tinted background.
- **Right — content area**: status values, page/tab navigation, or action controls — defined per app.

```
┌──────────────────────────────────────────────────────────────────────┐
│  [▣ KORE / KoreAgent]  │  [tab: Chat]  [tab: Tasks]  [tab: Log]     │
└──────────────────────────────────────────────────────────────────────┘
```

**Initialization:**

```js
import { initAppBar } from '/ui-elements/assets/js/chrome.js';

initAppBar({
  mountId:        'appbar',
  currentService: 'koreagent',
  tabs: [
    { label: 'Chat',  href: '#chat'  },
    { label: 'Tasks', href: '#tasks' },
  ],
});
```

---

## Tags (`tags.css` / `tags.js`)

The `kcui-tag` component is a small bordered label or toggle button used suite-wide to show status, type, or
mode. It replaces all legacy `.badge`, `.pill`, and `.kc-tag` patterns.

**HTML-only usage (primary):**

```html
<span  class="kcui-tag kcui-tag--accent">active</span>
<span  class="kcui-tag kcui-tag--warning kcui-tag--pill">pending</span>
<button class="kcui-tag kcui-tag--dim is-on" type="button">wrap</button>
```

**JS helper (optional):**

```js
import { createTag, updateTag } from '/ui-elements/assets/js/chrome.js';

const tag = createTag({ text: 'live', color: 'accent', interactive: true, active: true });
updateTag(tag, { color: 'dim', active: false });
```

**Modifiers:**

| Class | Effect |
|---|---|
| `kcui-tag--accent` | Green (#4af77a) |
| `kcui-tag--success` | Green (#4af77a) |
| `kcui-tag--warning` | Orange (#f08a24) |
| `kcui-tag--danger` | Red (#ff5f5f) |
| `kcui-tag--info` | Blue (#6eb5ff) |
| `kcui-tag--dim` | Muted (#4e5466) |
| `kcui-tag--pill` | Optional for passive labels; never rounds a button |
| `kcui-tag--filled` | 12% background tint from current color |
| `is-on` | 14% background tint — active state for button tags |
| `is-off` | Resets to dim + transparent |

**Suite-wide shape rule:** Passive status labels have rounded pill ends.
Buttons, including toggle tags, icon buttons and links styled as buttons,
have square ends. Do not override button radii in application styles.

---

## Other Components

### Panels (`panels.css`)
`.kcui-panel` + `.kcui-panel-header` + `.kcui-panel-body` — standard panel frame used in KoreAgent and
KoreChat split layouts.

### Page Composition (`panels.css`)
Use `.kcui-stack` or `.kcui-inline` for ordinary spacing and alignment before adding page-specific layout
rules. Gap modifiers (`--xs`, `--sm`, `--md`, `--lg`) and responsive `.kcui-grid-2`, `.kcui-grid-3`, and
`.kcui-grid-4` support common page layouts.

### Forms and Toolbars (`forms.css`)
Use `.kcui-field` with `.kcui-field__label`, `.kcui-field__hint`, and `.kcui-field__error` for labelled
controls. Use `.kcui-toolbar`, `.kcui-toolbar__group`, and `.kcui-toolbar__spacer` for action rows rather
than local flexbox rules.
Use `.kcui-field-action-row` with a `.kcui-field` and a `kcui-field-action-row__actions kcui-toolbar`
container for a grouped toolbar beside one or more fields.

For a field with one or two actions that should stack on narrow screens, use
`.kcui-grid-input-action` or `.kcui-grid-input-2action` from `content.css`.
Keep the label and control together in the first grid cell. Put hints below the row.

```html
<div class="kcui-grid-input-2action">
  <label class="kcui-field">
    <span class="kcui-field__label">Collection</span>
    <select name="collection"><option>Local</option></select>
  </label>
  <button type="submit" class="kcui-btn kcui-btn-primary">Search</button>
  <a class="kcui-btn" href="/ui/library/collections">Manage collections</a>
</div>
```

Both buttons and action links need the base `.kcui-btn` class. It uses the same
`--kcui-control-height` as inputs and selects. Reserve `.kcui-btn-sm` for
uniformly compact groups such as table rows, not actions beside regular fields.
Use `.kcui-stack` for matching vertical spacing across parallel forms.
Specify `type="text"` on text inputs. The shell styles match explicit input
types; omitting the attribute leaves a browser-sized field.

Use `.kcui-panel-toolbar` only for a full-width panel chrome row; it intentionally has a background, border, and
minimum height, unlike the inline `.kcui-toolbar` action layout.
Use `.kcui-btn-muted` for light-grey button text and borders, based on the shared
`--text-2` token. It preserves the normal button sizing and square shape.

### Icon Buttons (`forms.css`)
Source icons from the [Dazzle Line pack](assets/icons/README.md); that guide records
the SVG Repo source, download provenance and the explicitly approved Pan-hand exception.
Use `.kcui-icon-button` or `.kcui-btn-icon` for an icon-only action. The shared control uses the standard
button and glyph sizes from `tokens.css`; add `kcui-icon-button--compact` for dense pagination or toolbars.
Place the `.kcui-icon`, SVG or image directly inside the button so it is centered and scaled automatically;
an extra inline wrapper introduces baseline alignment and bypasses the shared glyph sizing.
Service-specific exceptions should override
the `--kcui-icon-button-current-size` and `--kcui-icon-button-current-glyph-size` variables, not dimensions.
Use `.kcui-icon--nav-previous` and `.kcui-icon--nav-next` for visible, accessible previous/next controls rather
than Unicode triangle characters.

### Tables and Feedback (`content.css`)
Wrap wide tables in `.kcui-table-wrap`; add `.kcui-table--dense` or `.kcui-table--sticky-head` when needed.
Use `.kcui-alert` (`--success`, `--warning`, or `--danger`) for feedback and `.kcui-empty-state` for empty
content. These components are included automatically by `chrome.css`.

### Number Steppers (`forms.css` / `steppers.js`)
Use `.num-stepper` or `.kcui-num-stepper` for compact numeric inputs with inline increment/decrement buttons.
The shared pattern keeps the control to a single line height with horizontal arrow buttons after the input.

Primary markup:

```html
<div class="num-stepper">
  <input type="number" min="1" max="365" step="1">
  <div class="stepper-btns">
    <button type="button" tabindex="-1" onmousedown="event.preventDefault()" onclick="stepNum(this,1)">▲</button>
    <button type="button" tabindex="-1" onmousedown="event.preventDefault()" onclick="stepNum(this,-1)">▼</button>
  </div>
</div>
```

Shared JS usage:

```js
import { installNumberStepperGlobals } from '/ui-elements/assets/js/chrome.js';

installNumberStepperGlobals();
```

Apps that need a theme variation should override the stepper tokens instead of duplicating the whole component:
- `--kcui-stepper-focus-border`
- `--kcui-stepper-button-color`
- `--kcui-stepper-button-hover-bg`
- `--kcui-stepper-button-hover-color`

### Tabs (`tabs.css` / `tabs.js`)
`.kcui-tab-bar` with `renderTabs()` — used in the application bar and in multi-page apps such as KoreData.

### Workspace (`workspace.css` / `workspace.js`)
`.kcui-workspace` split-pane grid with draggable `.kcui-workspace__splitter` dividers. Used in KoreAgent's
three-panel log / chat / input layout.

### App Menu (`app-menu.css` / `appMenu.js`)
Slide-out or dropdown menu anchored to the top bar. Provides cross-service navigation on smaller viewports.

### External Icon Packs
External SVG packs are stored under `KoreUI/UIElements/SVGicons/<set-name>/` and mirrored to
`KoreUI/UIElements/assets/icons/<set-name>/` for browser use.

JS helpers are exported by `svgicons.js` and re-exported from `chrome.js`:
- `svgIconUrl(iconName, setName)`
- `svgIconImg(iconName, { setName, size, className, alt })`
- `mountSvgIcon(element, iconName, options)`
- `renderSvgIconGallery(container, iconNames, options)`

Import downloaded icon zips with:

```bash
python tools/import_icon_pack.py --zip <path-to-zip> --set dazzle-line
```
