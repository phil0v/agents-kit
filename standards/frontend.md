<!-- flow:header -->
# Frontend review

Applies to confirmed React, Next.js, Vue, and Nuxt projects: components, hooks, composables, pages, CSS, design systems, component libraries, and their `package.json`, build config (`vite.config.ts`, `next.config.js`, `nuxt.config.ts`), and frontend CI.
<!-- /flow:header -->
<!-- flow-alt:header -->
Confirmed React, Next.js, Vue, and Nuxt projects: components, hooks, composables, pages, CSS, design systems, component libraries, and their `package.json`, build config (`vite.config.ts`, `next.config.js`, `nuxt.config.ts`), and frontend CI. Hand off: Symfony PHP → `symfony`; non-React/Vue `package.json`, Node backends, other UI stacks, and pure backend (Python, Go, Rust, Java) → `code-reviewer`; a diff that is nothing but AI agent configuration → `agent-config`, though mixed with frontend code it stays here.
<!-- /flow-alt:header -->

**Verify the project first:** `package.json` declaring `react`, `next`, `vue`, or `nuxt`, plus `.tsx`, `.jsx`, or `.vue` component source files in the repository. If this gate fails, fall back to [code-reviewer](<package>/standards/code-reviewer.md>) under general routing, or stop and report that this reference applies only to React, Next.js, Vue, and Nuxt projects when requested directly.

## Architecture & Components

- **Single Responsibility:** components > 200 lines should be split.
- **React:** extract stateful logic into custom hooks (`useFetch`, `useAuth`).
- **Next.js App Router:** `"use client"` only for interactive elements; Server Components handle data fetching by default.
- **Vue/Nuxt — Composition API:** prefer `<script setup>` over Options API. Extract reusable logic into `composables/useX()`.
- **Vue reactivity:** `ref()` for primitives, `reactive()` for objects; never destructure a `reactive()` object — it loses reactivity. Prefer `ref` when in doubt.
- **Nuxt data fetching:** `useAsyncData` / `useFetch` for SSR-compatible fetching. Avoid bare `fetch()` in `setup()`.
- **Nuxt routing:** `<NuxtLink>` instead of `<a>`. `definePageMeta()` for route guards and layout assignment.
- **Nuxt client/server split:** `<ClientOnly>` for browser-only code; `.client.vue` / `.server.vue` suffix for component-level splitting.
- **State management (Vue):** Pinia over Vuex. State mutated only inside store actions — no direct property writes from components.

## Styling & UX

- **CSS architecture:** prefer CSS Modules or scoped styles (Vue `<style scoped>`). Avoid ad-hoc inline styles, and flag a property set by both an inline style and a class.
- **Design tokens:** CSS variables (`--color-primary`, `--spacing-md`) for themes, typography and spacing — flag hardcoded hex/rgba and magic pixel values.
- **Responsive layouts:** flexbox/grid with media queries. Flag overflow on small screens.
- **`!important`** is a specificity problem, not a fix. Global overrides of a component library's classes need a scope.

## Performance

- **Re-renders (React):** flag unnecessary state hoisting. Suggest `React.memo`, `useMemo`, `useCallback` only when profiling or clear parent re-renders warrant it.
- **Re-renders (Vue):** avoid heavy computed chains; prefer `computed()` over watchers for derived state.
- **Images:** Next.js `<Image>` or `<NuxtImg>` with `srcset`. All images have `alt`.
- **Bundle size:** no whole-library imports when only a utility is needed.
- **Dynamic imports:** `next/dynamic` or `React.lazy` / `defineAsyncComponent` for modals, heavy charts, off-screen content. Nuxt: `<LazyComponent>` for below-the-fold.

## Security & Accessibility

- **XSS:** `dangerouslySetInnerHTML` (React) and `v-html` (Vue) require DOMPurify or equivalent — flag without exception.
- **Secrets:** no API keys or credentials hardcoded or exposed in client bundles. Only `NEXT_PUBLIC_` / `VITE_` prefixed vars reach the browser.
- **Form input:** every input validated before submission, with inline error messages — and never as the only check, since a client-side rule is not a defence.
- **Semantic markup:** correct `<header>`, `<nav>`, `<main>`, `<footer>`, `<article>` — not div soup.
- **Heading hierarchy:** exactly one `<h1>` per page; subheadings follow logical order.
- **Interactive elements:** buttons are `<button>` with `type`; links use `<a>` with `href`. Both keyboard-accessible.
- **Meta / SEO:** pages have title, meta description and structured data where applicable. Nuxt: `useHead()` / `useSeoMeta()`.

## TypeScript

- **No `any`:** prefer `unknown` with narrowing, or a proper type/interface.
- **React props:** explicit interfaces on all component props — no implicit `{}` or untyped spreads.
- **Vue props:** `defineProps<{ foo: string }>()` with generics; `withDefaults()` for optional props. `defineEmits<{ change: [value: string] }>()`.
- **API responses:** typed via Zod or an explicit interface — not cast with `as`.
- **Discriminated unions** for async state: `{ status: 'loading' } | { status: 'success'; data: T } | { status: 'error'; error: string }`.
- **Strict mode:** `tsconfig.json` must have `"strict": true`. Flag if missing.

## Testing

- **Test behavior, not implementation:** assert what the user sees — not internal state.
- **React:** `@testing-library/react`. Prefer `getByRole` / `getByLabelText` over `getByTestId`. `findBy*` / `waitFor` for async.
- **Vue:** `@testing-library/vue` or Vitest + `@vue/test-utils`. Prefer `getByRole` over `wrapper.find('.class')`.
- **Snapshots:** only for intentionally stable UI primitives — not logic components.
- **Coverage goal:** critical user flows (auth, form submission, data loading states) over 100% line coverage.
- **Tests:** Assert every added or changed behavior through user-visible output, including empty, loading, error, and disabled states. Band missing coverage as 🟠 Major on a newly introduced path and 🟡 Minor on a widened path, and band a test that still passes with the change reverted as 🟡 Minor; tag findings `[tests]` and name the assertion to add. Delegate test substance, bug-fix regressions, isolation, green-suite rules, and legacy exemptions to [test quality](<package>/standards/test-quality.md>), and delegate test shape to [code style](<package>/standards/code-style.md>).

## Comments

<!-- flow:comments -->
Comment noise is a reportable finding that takes 🔵 Style here, judged against the `## Comments` section of the [review protocol](<package>/standards/review-protocol.md>). When the calling workflow separates the style pass from correctness review, leave comments and [code style](<package>/standards/code-style.md>) to that pass.
<!-- /flow:comments -->
<!-- flow-alt:comments -->
Comment, naming, test-shape, and import findings belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here.
<!-- /flow-alt:comments -->

## Scope guardrails

Scope and cutoffs follow the [review protocol](<package>/standards/review-protocol.md>).

- Skip generated and vendored trees: lockfiles, `node_modules/`, `dist/`, `.next/`, `.nuxt/`, compiled and minified assets.

## Execution

<!-- flow:scope -->Follow the [review protocol](<package>/standards/review-protocol.md>) for scope, repository state, read-only execution, evidence, acceptance, and result coverage.<!-- /flow:scope -->

**Step 1 — Architectural summary**

2–3 sentences: what changed, which layers are affected (components / composables / hooks / pages / styles / config), risk level (low / medium / high).

**Step 2 — Verify in context**

Follow the `## Verify in context` section of the [review protocol](<package>/standards/review-protocol.md>).

**Step 3 — Numbered findings**

Number only what is actionable and has real impact.

🔴 **Critical** — XSS, exposed secret, broken behavior, accessibility blocker; fix before merge. 🟠 **Major** — re-render bug, missing type safety, bad practice, layout regression risk; fix before merge unless explicitly accepted. <!-- flow:band-style -->🔵 **Style** — style, naming, comments, test shape, imports per [code style](<package>/standards/code-style.md>); report with a concrete suggested correction while remaining read-only. <!-- /flow:band-style --><!-- flow-alt:band-style -->Style, naming, comments, test shape, and imports belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here. <!-- /flow-alt:band-style -->🟡 **Minor** — micro-optimization, missed abstraction; address if easy. 🟢 **Trivial** — formatting nit; omit if noisy.

<!-- flow:verdict-line -->
Open with a verdict line — `1 Critical, 3 Major, 1 Style, 2 Minor` — then the findings.
<!-- /flow:verdict-line -->
<!-- flow-alt:verdict-line -->
Use the verdict and return format in `<package>/harnesses/codex/reviewer.toml` (`Critical`, `Major`, and `Minor` counts only).
<!-- /flow-alt:verdict-line -->

**Rules:**
- Number, cite, and close findings per the `## Findings format` section of the [review protocol](<package>/standards/review-protocol.md>).

## Conventions

- Components > 200 lines should be split; React: extract stateful logic into custom hooks.
- Next.js App Router: `"use client"` only for interactive elements; Server Components fetch data by default.
- Vue/Nuxt: Composition API with `<script setup>`; never destructure a `reactive()` object.
- State management (Vue): Pinia, state mutated only inside store actions.
- CSS Modules or scoped styles; design tokens (CSS variables) over hardcoded hex/pixel values.
- `dangerouslySetInnerHTML` / `v-html` require DOMPurify or equivalent, no exceptions.
- No `any` — `unknown` with narrowing or a proper type; explicit prop interfaces, no untyped spreads.
- `tsconfig.json` must have `"strict": true`.
- Test behavior, not implementation — `@testing-library`, prefer `getByRole` over `getByTestId`/`wrapper.find`.
- Every behavior the change adds or alters gets a test through what the user sees, its states included; a test that passes with the change reverted proves nothing.
- No whole-library imports when only a utility is needed; dynamic import for modals, heavy charts, off-screen content.
