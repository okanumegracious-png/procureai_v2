---
name: ProcureAI
description: Procurement control from request to PO for construction, engineering and industrial teams.
colors:
  navy: "#101b2d"
  navy-deep: "#0e1622"
  surface-dark: "#16202e"
  surface-dark-raised: "#1d2939"
  ink-dark: "#e4e9f1"
  muted-dark: "#98a6b8"
  field-dark: "#101a27"
  green: "#4fc99c"
  green-soft: "#7ddbb4"
  green-ink: "#08130e"
  green-deep: "#167a58"
  green-edge: "#1f4a39"
  green-light-mode: "#15966c"
  green-bg-dark: "#122a20"
  amber: "#e3b567"
  blue: "#8ab4f8"
  red: "#f09191"
  faint-dark: "#8595a9"
  paper: "#f6f8fb"
  paper-surface: "#ffffff"
  ink: "#182438"
  muted: "#5c6a7d"
  line: "#e3e9f0"
typography:
  display:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "56px"
    fontWeight: 800
    lineHeight: 1.02
    letterSpacing: "-0.035em"
  headline:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "38px"
    fontWeight: 800
    lineHeight: 1.08
    letterSpacing: "-0.03em"
  headline-min:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "27px"
    fontWeight: 800
    lineHeight: 1.08
    letterSpacing: "-0.03em"
  display-min:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "32px"
    fontWeight: 800
    lineHeight: 1.02
    letterSpacing: "-0.035em"
  display-mid:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "44px"
    fontWeight: 800
    lineHeight: 1.02
    letterSpacing: "-0.035em"
  title:
    fontFamily: "Manrope, Segoe UI, sans-serif"
    fontSize: "16px"
    fontWeight: 700
    lineHeight: 1.3
  body:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.6
  body-app:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
  small:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
  caption:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.45
  micro:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "11px"
    fontWeight: 700
    lineHeight: 1.4
    letterSpacing: "0.09em"
  micro-tight:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "10px"
    fontWeight: 700
    lineHeight: 1.3
    letterSpacing: "0.08em"
  micro-min:
    fontFamily: "DM Sans, Segoe UI, sans-serif"
    fontSize: "8px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "0.08em"
  mono:
    fontFamily: "ui-monospace, Cascadia Code, Consolas, monospace"
    fontSize: "11px"
    fontWeight: 400
    lineHeight: 1.4
rounded:
  xs: "4px"
  control: "8px"
  fragment: "10px"
  plate: "12px"
  panel: "14px"
  pill: "20px"
spacing:
  xs: "6px"
  sm: "10px"
  md: "18px"
  lg: "28px"
  xl: "44px"
  section: "92px"
components:
  button-primary:
    backgroundColor: "{colors.green-deep}"
    textColor: "#ffffff"
    rounded: "{rounded.control}"
    padding: "11px 17px"
  button-primary-hover:
    backgroundColor: "#126b4d"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.ink-dark}"
    rounded: "{rounded.control}"
    padding: "9px 16px"
  field:
    backgroundColor: "{colors.field-dark}"
    textColor: "{colors.ink-dark}"
    rounded: "{rounded.control}"
    height: "42px"
  record-card:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.ink-dark}"
    rounded: "{rounded.panel}"
    padding: "20px 22px"
---

# Design System: ProcureAI

## Overview

**Creative North Star: "The Procurement Record"**

ProcureAI looks like the working record of an industrial procurement team: a navy operations ledger with a green pen. The interface is dense with real codes, budgets, approval steps and supplier names, but it is arranged with editorial calm, so a buyer or project lead can find the next decision without hunting. Marketing surfaces inherit the same discipline: the landing page is a record resolving from a messy WhatsApp message into an accountable chain, not a SaaS pitch with cards.

The system carries two complete themes. Dark is the primary art direction for public surfaces: deep navy ground, elevated slate surfaces, desaturated green, off-white ink. Light is the daylight register for the workspace: paper ground, white surfaces, navy ink, the same green doing the same jobs. Neither theme is a filter over the other; both are drawn.

**Key Characteristics:**
- Deep navy ground with elevated surfaces; elevation is tonal, not shadow-heavy.
- One green accent family, desaturated on dark, deepened on light.
- Off-white ink on dark (never pure white), navy ink on light.
- Hairline borders and tabular registers over rounded card walls.
- Manrope display against DM Sans body; micro labels are tracked uppercase at 11px minimum.

## Colors

A two-register palette: navy and slate carry the ground, green carries state and action, amber and blue annotate.

### Primary
- **Procurement Green** (#4fc99c dark / #15966c light): active states, emphasis words, status dots, chain markers, positive pills.
- **Field Green** (#167a58 dark / #12845f light): primary buttons and the one saturated action surface. Hover deepens to #126b4d, never lightens.

### Neutral
- **Ledger Navy** (#0e1622): the dark page ground.
- **Register Slate** (#16202e): the first surface, cards and records.
- **Raised Slate** (#1d2939): modals and the next elevation; #243246 for the highest layers.
- **Paper** (#f6f8fb): the light page ground; #ffffff for its surfaces.
- **Off-White Ink** (#e4e9f1): dark-theme text. **Workspace Ink** (#182438): light-theme text.
- **Hairline** (rgba(228,233,241,.13) dark / #e3e9f0 light): every divider and border.

### Named Rules
**The Two-Register Rule.** A surface belongs to dark or light and never borrows the other's ink: no pure-white heading on the light ground, no navy text on the dark ground.

**The Green Does Work Rule.** Green marks state, action or emphasis only. It is never a background wash for decoration.

## Typography

**Display Font:** Manrope (with Segoe UI fallback). **Body Font:** DM Sans (with Segoe UI fallback).

Manrope's closed apertures and sturdy numerals carry headings and money; DM Sans keeps registers, captions and forms readable at small sizes. Codes, hashes and file names may use the system monospace stack.

### Hierarchy
- **Display** (800, clamp 38–56px, 1.02, -0.035em): the landing promise only.
- **Headline** (800, 27–38px, 1.08, -0.03em): section openings.
- **Title** (700, 15–16px, Manrope): panel, record and card titles.
- **Body** (400, 13–15.5px, 1.6): prose and register text; measure capped near 70ch.
- **Micro** (700, 11px, 0.09em uppercase): field labels, chips and table headers. Never below 11px for functional text.

## Layout

The landing container is `min(1240px, 100% - 96px)` (40px gutters below 720px). The workspace uses a fixed 252px sidebar plus a fluid main column capped at 1600px.

- The landing hero is a two-column split: 500px copy against the resolution composition, 64px gap.
- Sections are separated by 1px hairlines with 92px of vertical space (62px on mobile).
- Registers use full-width rows with hairline separators; the pricing tariff is a four-column ledger, not a card grid.
- Breakpoints: 1180px (hero stacks), 960px (nav collapses, tariff reflows), 720px (mobile header, single column), 460px (fragments stack).
- Spacing rhythm: 6 / 10 / 18 / 28 / 44 / 92.

## Elevation & Depth

Depth is tonal first: #0e1622 → #16202e → #1d2939 → #243246. Shadows are neutral and reserved for things that float over the page.

**Shadow Vocabulary**
- `--shadow` (`0 30px 80px rgba(0,0,0,.45)` dark / `0 24px 60px rgba(24,36,56,.12)` light): the hero record and modals.
- `--shadow-soft` (`0 14px 40px rgba(0,0,0,.3)` dark / `0 12px 30px rgba(24,36,56,.08)` light): fragments, plates and panels.

**The No-Glow Rule.** No colored halos or chromatic blurred shadows. If a shadow is visible as a color, it is wrong.

## Shapes

Controls use 8px corners, fragments 10px, screenshot plates 12px, records and panels 14px; pills are fully rounded at 20px. Borders are always 1px hairlines; there are no thick side stripes or inset accent bars. Circular forms are reserved for states (approval nodes, dots, avatars) and marks.

## Components

**Buttons.** Primary is field-green with white text, 8px radius, 11–17px padding, no glow; hover deepens the green. Quiet buttons are transparent with a hairline border and inherit ink; hover turns the border green.

**Fields.** 42px tall, 8px radius, field-dark ground in dark mode and white in light, 1px border; focus turns the border green with a 3px green ring at 16% opacity. Labels are 11px tracked uppercase.

**The Record Card.** The signature component: a raised slate surface holding a code, a title, a state pill, a definition grid of procurement facts and an approval chain. Done nodes are filled green-bg circles with a drawn check; the active node is solid green with a dark numeral.

**Registers.** Tables and chain rows sit directly on the ground with hairline dividers, tracked uppercase headers and no zebra striping. Hover is a green tint at 8% opacity.

**Pills.** Fully rounded 11px labels: green for approved/positive, amber for pending, blue for in-progress, red for rejected, gray for neutral.

**Navigation.** Landing: wordmark, three text links, theme toggle, sign-in link, primary CTA. Workspace: fixed navy sidebar with icon+label items, active item slate with green icon.

## Do's and Don'ts

### Do:
- **Do** keep body text at or above 4.5:1 contrast and functional text at 11px or larger.
- **Do** use off-white #e4e9f1 for dark-theme text and navy #182438 for light.
- **Do** show real product UI and real numbers; label any authored sample data as synthetic.
- **Do** keep one green action per view and let navy carry the rest.
- **Do** prefer hairline registers and definition grids over nested cards.

### Don't:
- **Don't** introduce a second accent hue or a gradient headline.
- **Don't** add colored glows, glass decoration, or hard offset shadows.
- **Don't** use pure white (#fff) as dark-theme body text or pure black as a ground.
- **Don't** imply AI approves, awards or decides procurement; people approve.
- **Don't** publish customer logos, testimonials or savings claims that do not exist.
