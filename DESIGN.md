# Design: AgentKernel

The locked system for this local execution console.

## System
- Genre: modern-minimal, app screen.
- Theme: Coral, warm editorial enterprise workbench.
- Signature: the real execution ledger, run status, policy decisions and credit balance.
- Audience: developers and security engineers. No synthetic marketing numbers or stock imagery.
- Light is default; the existing dark mode remains.

## Tokens
Source of truth: agentkernel/static/tokens.css. Paper is warm ivory, navigation is warm gray, records are cotton white, ink is charcoal. Coral marks the selected workspace action or focus, and semantic colors apply only to status and feedback. Dark mode uses warm charcoal surfaces with re-derived contrast. System sans and mono are local fallbacks (no external font fetch); body 16px, 4px spacing scale. Record radius 8px; controls 6px.

## Controls
- Primary: charcoal fill, paper ink, 40px minimum, 44px on narrow screens.
- Secondary: paper fill and neutral border; text actions underlined.
- Keyboard focus uses coral ring; disabled fill, ink and cursor differ.
- Preserve native forms, selects, dialogs, tabular numerals and horizontal table scrolling.

## Motion
Static work surfaces. Press feedback only; reduced motion removes transforms/animations.

## Screens
- Sign in: editorial copy alongside a compact, accessible form.
- Overview: flat status strip, demo entry, execution ledger, then status and credit panels.
- Registry, executions, approvals, policies, audit and workers: table-first.
- Settings: neutral capacity strip and existing configuration forms.

## Exports
agentkernel/static/tokens.css, base.css, styles.css. All nine views share the same system.
