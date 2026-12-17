<!-- flow:header -->
# Frontend review

Applies to confirmed React, Next.js, Vue, and Nuxt projects. It covers components, hooks, composables, pages, CSS, design systems, component libraries, and frontend CI. It also covers their `package.json` and build config (`vite.config.ts`, `next.config.js`, `nuxt.config.ts`).
<!-- /flow:header -->
<!-- flow-alt:header -->
Confirmed React, Next.js, Vue, and Nuxt projects: components, hooks, composables, pages, CSS, design systems, component libraries, and frontend CI. Their `package.json` and build config (`vite.config.ts`, `next.config.js`, `nuxt.config.ts`) are in scope too. Hand off Symfony PHP to `symfony`. Hand off the `package.json` of a project outside React and Vue to `code-reviewer`. Hand off Node backends, other UI stacks, and pure backend (Python, Go, Rust, Java) to `code-reviewer`. Hand off a diff of nothing but AI agent configuration to `agent-config`; mixed with frontend code, it stays here.
<!-- /flow-alt:header -->

**Verify the project first:** confirm that `package.json` declares `react`, `next`, `vue`, or `nuxt`. Also confirm `.tsx`, `.jsx`, or `.vue` component source files in the repository. If this gate fails, fall back to [code-reviewer](<package>/standards/code-reviewer.md>) under general routing. If a caller requested it directly, stop and report that it applies only to React, Next.js, Vue, and Nuxt projects.

## Architecture & Components

- **Single Responsibility:** split components over 200 lines.
- **React:** extract stateful logic into custom hooks (`useFetch`, `useAuth`).
- **Next.js App Router:** `"use client"` only for interactive elements; Server Components handle data fetching by default.
- **Vue and Nuxt — Composition API:** use `<script setup>`, not Options API. Extract reusable logic into `composables/useX()`.
- **Vue reactivity:** `ref()` for primitives and `reactive()` for objects. Never destructure a `reactive()` object; it loses reactivity. Use `ref` when in doubt.
- **Nuxt data fetching:** use `useAsyncData` or `useFetch` for SSR-compatible fetching. Do not call bare `fetch()` in `setup()`.
- **Nuxt routing:** `<NuxtLink>` instead of `<a>`. `definePageMeta()` for route guards and layout assignment.
- **Nuxt client and server split:** `<ClientOnly>` for browser-only code; a `.client.vue` or `.server.vue` suffix for component-level splitting.
- **State management (Vue):** Pinia over Vuex. State mutated only inside store actions — no direct property writes from components.

## Styling & UX

- **CSS architecture:** use CSS Modules or scoped styles (Vue `<style scoped>`). Do not add ad-hoc inline styles. Flag a property that an inline style and a class both set.
- **Design tokens:** CSS variables (`--color-primary`, `--spacing-md`) for themes, typography and spacing — flag hardcoded hex, rgba, or magic pixel values.
- **Responsive layouts:** use flexbox or grid with media queries. Flag overflow on small screens.
- **`!important`** is a specificity problem, not a fix. Global overrides of a component library's classes need a scope.

## Performance

- **Re-renders (React):** flag unnecessary state hoisting. Suggest `React.memo`, `useMemo`, `useCallback` only when profiling or clear parent re-renders warrant it.
- **Re-renders (Vue):** keep computed chains light. Use `computed()` for derived state, not watchers.
- **Images:** Next.js `<Image>` or `<NuxtImg>` with `srcset`. All images have `alt`.
- **Bundle size:** no whole-library imports when only a utility is needed.
- **Dynamic imports:** `next/dynamic` or `React.lazy` / `defineAsyncComponent` for modals, heavy charts, off-screen content. Nuxt: `<LazyComponent>` for below-the-fold.

## Security & Accessibility

- **XSS:** `dangerouslySetInnerHTML` (React) and `v-html` (Vue) need DOMPurify or equivalent — flag without exception.
- **Secrets:** no API keys or credentials hardcoded or exposed in client bundles. Only `NEXT_PUBLIC_` / `VITE_` prefixed vars reach the browser.
- **Form input:** every input validated before submission, with inline error messages — and never as the only check, since a client-side rule is not a defense.
- **Semantic markup:** correct `<header>`, `<nav>`, `<main>`, `<footer>`, `<article>` — not div soup.
- **Heading hierarchy:** exactly one `<h1>` on each page; subheadings follow logical order.
- **Interactive elements:** buttons are `<button>` with `type`; links use `<a>` with `href`. Both keyboard-accessible.
- **Meta / SEO:** pages have title, meta description and structured data where applicable. Nuxt: `useHead()` / `useSeoMeta()`.

## TypeScript

- **No `any`:** use `unknown` with narrowing, or a proper type or interface.
- **React props:** explicit interfaces on all component props — no implicit `{}` or untyped spreads.
- **Vue props:** `defineProps<{ foo: string }>()` with generics; `withDefaults()` for optional props. `defineEmits<{ change: [value: string] }>()`.
- **API responses:** type them through Zod or an explicit interface. Do not cast with `as`.
- **Discriminated unions** for async state: `{ status: 'loading' } | { status: 'success'; data: T } | { status: 'error'; error: string }`.
- **Strict mode:** `tsconfig.json` must have `"strict": true`; flag if missing. Use `"noUncheckedIndexedAccess": true` and `"exactOptionalPropertyTypes": true` where the codebase supports them.

## Testing

- **Test behavior, not implementation:** assert what the user sees — not internal state.
- **React:** `@testing-library/react`. Use `getByRole` or `getByLabelText`, not `getByTestId`. Use `findBy*` or `waitFor` for async.
- **Vue:** `@testing-library/vue` or Vitest + `@vue/test-utils`. Use `getByRole`, not `wrapper.find('.class')`.
- **Snapshots:** only for intentionally stable UI primitives — not logic components.
- **Coverage goal:** critical user flows (auth, form submission, data loading states) over 100% line coverage.
- **Tests:** Assert every added or changed behavior through user-visible output. Include empty, loading, error, and disabled states. Band missing coverage as 🟠 Major on a newly introduced path and as 🟡 Minor on a widened path. Band a test that still passes with the change reverted as 🟡 Minor. Tag findings `[tests]` and name the assertion to add or the test to delete. Delegate test substance, bug-fix regressions, isolation, green-suite rules, and legacy exemptions to [test quality](<package>/standards/test-quality.md>). Delegate test shape to [code style](<package>/standards/code-style.md>).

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

🔴 **Critical** — XSS, exposed secret, broken behavior, accessibility blocker; fix before merge. 🟠 **Major** — re-render bug, missing type safety, bad practice, layout regression risk; fix before merge if the author did not explicitly accept it. <!-- flow:band-style -->🔵 **Style** — style, naming, comments, test shape, imports following [code style](<package>/standards/code-style.md>); report with a concrete suggested correction and stay read-only. <!-- /flow:band-style --><!-- flow-alt:band-style -->Style, naming, comments, test shape, and imports belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here. <!-- /flow-alt:band-style -->🟡 **Minor** — micro-optimization, missed abstraction; address if easy. 🟢 **Trivial** — formatting nit; omit if noisy.

<!-- flow:verdict-line -->
Open with a verdict line — `1 Critical, 3 Major, 1 Style, 2 Minor` — then the findings.
<!-- /flow:verdict-line -->
<!-- flow-alt:verdict-line -->
Use the verdict and return format in `<package>/roles/reviewer.toml` (`Critical`, `Major`, and `Minor` counts only).
<!-- /flow-alt:verdict-line -->

**Rules:**
- Number, cite, and close findings following the `## Findings format` section of the [review protocol](<package>/standards/review-protocol.md>).

## Conventions

- Split components over 200 lines; React: extract stateful logic into custom hooks.
- Next.js App Router: `"use client"` only for interactive elements; Server Components fetch data by default.
- Vue and Nuxt: Composition API with `<script setup>`; never destructure a `reactive()` object.
- State management (Vue): Pinia, state mutated only inside store actions.
- CSS Modules or scoped styles; design tokens (CSS variables) over hardcoded hex or pixel values.
- `dangerouslySetInnerHTML` and `v-html` need DOMPurify or equivalent, with no exceptions.
- No `any` — `unknown` with narrowing or a proper type; explicit prop interfaces, no untyped spreads.
- `tsconfig.json` must have `"strict": true`.
- Test behavior, not implementation: `@testing-library`. Use `getByRole`, not `getByTestId` or `wrapper.find`.
- Every behavior the change adds or alters gets a test through what the user sees, its states included. A test that passes with the change reverted proves nothing.
- No whole-library imports when only a utility is needed; dynamic import for modals, heavy charts, off-screen content.
