# Roamies Three-Mode Model Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve Roamies v0.1.53 behavior while adding explicit Local, Hybrid, and Cloud inference modes backed by a selected local model and OpenRouter model.

**Architecture:** Add a small pure policy module beside the existing `route.mjs`, then make `sidekick.mjs` use it to constrain the existing model-routing, fallback, subagent, and one-shot paths. Keep the existing “Hybrid models” heavy-job feature intact; the new top-level “AI location” profile controls which providers it may use. Extend the existing Model panel and settings protocol rather than introducing a second settings system.

**Tech Stack:** Node.js 22 ES modules, `@kenkaiiii/gg-agent`/`gg-core`, plain browser JavaScript/CSS, Tauri 2/Rust packaging, Node `assert` tests.

**Spec:** `docs/superpowers/specs/2026-11-28-roamies-three-mode-model-routing-design.md`

## Global Constraints

- Baseline upstream Roamies v0.1.53 commit `8f0adaab9092c9676752d6560598d6bfc9970925`.
- Preserve original overlay, voice, memory, skills, jobs, subagents, native helpers, and safety behavior.
- `local` never invokes a non-local AI provider, including fallbacks and background/one-shot calls.
- `cloud` uses OpenRouter for every AI-model call; local speech recognition and Windows automation stay local.
- `hybrid` uses local by default and OpenRouter for image/precise-grounding or configured heavy jobs, subject to consent.
- No new dependency and no credentials in settings, logs, tests, or Git.
- First Windows deliverable remains x64 and may run through Windows ARM64 emulation; native ARM64/NPU work is deferred.
- Keep the existing upstream “Hybrid models” feature; label the new selector “AI location” to avoid conflating the two concepts.

## Review Focus

- A stale cloud backup or named-model instruction must not escape Local mode; Task 1 tests provider filtering across every candidate source.
- Switching modes with a disconnected selected model must fail without partially changing active routing; Task 2 tests atomic validation.
- Text-only session consent must not authorize a later screenshot upload; Task 3 tests consent by content class.
- A cloud error during Local mode must never trigger a cloud retry; Task 3 tests the failure path at the invocation boundary.
- Existing saved settings without the new fields must migrate deterministically and preserve their selected model; Task 2 tests both local and cloud migrations.

---

### Task 1: Pure inference-mode policy

**Files:**
- Create: `Roamies/showcase/tauri/sidecar/modelmode.mjs`
- Create: `Roamies/showcase/tauri/sidecar/test/modelmode.test.mjs`
- Modify: `Roamies/showcase/tauri/sidecar/test/run.mjs`

**Interfaces:**
- Consumes: provider/model specs in existing `{ provider, model, spec, slot }` shape from `route.mjs`.
- Produces: `MODES`, `normalizeMode(value)`, `inferMode(config)`, `modelClass(pick)`, `allowedPick(mode, pick)`, `filterPicks(mode, picks)`, `requiredDisclosure({ mode, image, grounding, localCapable })`, and `modeConfigValid({ mode, localPick, cloudPick, canRun })`.

- [ ] **Step 1: Write the failing policy tests**

Add assertions proving: missing/invalid mode migrates from the active provider (`local` → local, anything else → cloud); Local retains only provider `local`; Cloud retains only provider `openrouter`; Hybrid permits only those two; filtering applies equally to defaults, backups, heavy-job picks, named picks, and subagent picks; Hybrid selects disclosure `text` or `screenshot` as specified; configuration validation requires local only, OpenRouter only, or both according to mode.

- [ ] **Step 2: Run the focused test and verify failure**

Run: `cd showcase/tauri/sidecar && node test/modelmode.test.mjs`

Expected: FAIL with `ERR_MODULE_NOT_FOUND` for `modelmode.mjs`.

- [ ] **Step 3: Implement the pure policy**

Implement the exported interfaces in `modelmode.mjs`. Use exact mode values `local`, `hybrid`, and `cloud`; classify `provider === 'local'` as local and `provider === 'openrouter'` as cloud. Return new arrays from filtering and do not mutate config or picks.

- [ ] **Step 4: Register and run tests**

Add `modelmode.test.mjs` to the existing test runner in the same ordering style as neighboring tests.

Run: `cd showcase/tauri/sidecar && node test/modelmode.test.mjs && npm test`

Expected: focused policy test and full sidecar suite PASS.

- [ ] **Step 5: Commit**

```bash
git add showcase/tauri/sidecar/modelmode.mjs showcase/tauri/sidecar/test/modelmode.test.mjs showcase/tauri/sidecar/test/run.mjs
git commit -m "feat: add inference mode policy"
```

### Task 2: Persist and activate mode profiles atomically

**Files:**
- Modify: `Roamies/showcase/tauri/sidecar/sidekick.mjs:164-222,510-640,2335-2410,2580-2635`
- Modify: `Roamies/showcase/tauri/sidecar/modelmode.mjs`
- Modify: `Roamies/showcase/tauri/sidecar/test/modelmode.test.mjs`

**Interfaces:**
- Consumes: Task 1 policy exports; existing `parseSpec`, `runnableSpec`, `routeBack`, `saveConfig`, and panel `act()` message format.
- Produces: persisted `config.inferenceMode`, `config.localModel`, `config.cloudModel`; panel state `state.inference`; menu actions `inference_mode:<mode>`, `inference_local:<spec>`, and `inference_cloud:<spec>`.

- [ ] **Step 1: Add failing migration and transition tests**

Extend `modelmode.test.mjs` with a pure `applyModeConfig(config, requested, canRun)` contract. Assert migration preserves a current local selection in Local, preserves a current OpenRouter selection in Cloud, rejects a switch when its required pick is unavailable, and returns a complete new config without mutating the old config.

- [ ] **Step 2: Run the focused test and verify failure**

Run: `cd showcase/tauri/sidecar && node test/modelmode.test.mjs`

Expected: FAIL because `applyModeConfig` is not exported.

- [ ] **Step 3: Implement profile state and migration**

Add to `DEFAULTS`: `inferenceMode: null`, `localModel: ''`, `cloudModel: ''`. After loading saved settings, normalize/migrate the fields once: record the current selected model in the matching slot and derive Local for provider `local`, otherwise Cloud. Keep `config.hybrid` and `config.heavy` unchanged because they are the original heavy-job feature.

- [ ] **Step 4: Constrain existing routing without duplicating it**

Use `allowedPick`/`filterPicks` at the shared candidate boundaries: `chainOrder`, `candidates`, named-model selection, heavy-job selection, `agentModel`, and the side-call route used by `brain.mjs`. Local must exclude all cloud backups/mentions; Cloud must exclude all non-OpenRouter picks; Hybrid permits the configured local/OpenRouter pair only. Retain existing limit handling and handoff behavior after filtering.

- [ ] **Step 5: Add atomic panel actions and state**

Handle `inference_local:<spec>` and `inference_cloud:<spec>` only for runnable matching providers. Handle `inference_mode:<mode>` by validating all required selections before changing config; on failure call `panelNote` and retain the prior mode/provider/model. On success activate the mode's primary model (local for Local/Hybrid, OpenRouter for Cloud), clear the current routed agent with `routeBack`, set `agent = null`, save once, and refresh the menu.

- [ ] **Step 6: Run routing and full tests**

Run: `cd showcase/tauri/sidecar && node test/modelmode.test.mjs && node test/route.test.mjs && node test/agents.test.mjs && npm test`

Expected: all PASS; existing hybrid-heavy routing assertions remain unchanged.

- [ ] **Step 7: Commit**

```bash
git add showcase/tauri/sidecar/sidekick.mjs showcase/tauri/sidecar/modelmode.mjs showcase/tauri/sidecar/test/modelmode.test.mjs
git commit -m "feat: persist local hybrid and cloud profiles"
```

### Task 3: Gate Hybrid cloud transmission and prevent forbidden fallback

**Files:**
- Create: `Roamies/showcase/tauri/sidecar/cloudconsent.mjs`
- Create: `Roamies/showcase/tauri/sidecar/test/cloudconsent.test.mjs`
- Modify: `Roamies/showcase/tauri/sidecar/sidekick.mjs:585-640,930-1030,1490-1525`
- Modify: `Roamies/showcase/tauri/sidecar/test/run.mjs`

**Interfaces:**
- Consumes: selected inference mode, chosen pick, request metadata `{ image: boolean, grounding: boolean }`, and existing `ask({ placeholder, choices }, signal)`.
- Produces: `createCloudConsent()` with `authorize(kind, scope)`, `allows(kind, turnId)`, `clearTurn(turnId)`, and `clearSession()`; consent kinds `text` and `screenshot`; scopes `once` and `session`.

- [ ] **Step 1: Write failing consent-state tests**

Assert: no initial authorization; `once` is valid only for the same turn ID; session text consent permits later text but not screenshots; session screenshot consent permits screenshot plus accompanying text; clearing the session removes both; denied/absent consent never returns true.

- [ ] **Step 2: Run focused tests and verify failure**

Run: `cd showcase/tauri/sidecar && node test/cloudconsent.test.mjs`

Expected: FAIL with `ERR_MODULE_NOT_FOUND`.

- [ ] **Step 3: Implement in-memory consent state**

Implement `cloudconsent.mjs` without persistence or dependencies. Do not store prompt text, images, model IDs, or keys.

- [ ] **Step 4: Put the privacy gate before cloud agent construction/invocation**

In Hybrid mode, after the route is selected but before `readyAgent()` constructs or warms a cloud agent, ask with choices `Allow once`, `Allow for this session`, and `Cancel`. Use screenshot wording when an image will be sent and text wording otherwise. A cancellation routes back to local when the local model can handle the request; otherwise stop the turn with a concise privacy message. Local and Cloud modes do not display this Hybrid escalation prompt.

- [ ] **Step 5: Enforce provider boundaries on retry and background calls**

Filter limit retries, backup chains, subagents, memory/summary/lesson/skill one-shot routes, and scheduled/background agents through the mode policy immediately before credentials/provider invocation. Add injected-call tests or assertions proving a local failure yields no OpenRouter invocation and Hybrid denial yields no OpenRouter credentials lookup.

- [ ] **Step 6: Run consent, routing, agent, and full suites**

Run: `cd showcase/tauri/sidecar && node test/cloudconsent.test.mjs && node test/route.test.mjs && node test/agents.test.mjs && node test/brain.test.mjs && npm test`

Expected: all PASS.

- [ ] **Step 7: Commit**

```bash
git add showcase/tauri/sidecar/cloudconsent.mjs showcase/tauri/sidecar/test/cloudconsent.test.mjs showcase/tauri/sidecar/sidekick.mjs showcase/tauri/sidecar/test/run.mjs
git commit -m "feat: require consent for hybrid cloud routing"
```

### Task 4: Add the AI-location controls to the existing Model panel

**Files:**
- Modify: `Roamies/showcase/panel/panel.js:564-670,1310-1440`
- Modify: `Roamies/showcase/panel/panel.css`
- Create: `Roamies/showcase/tauri/sidecar/test/modelpanel.test.mjs`
- Modify: `Roamies/showcase/tauri/sidecar/test/run.mjs`

**Interfaces:**
- Consumes: Task 2 `state.inference = { mode, local, cloud, valid, note }` and action IDs.
- Produces: accessible “AI location” Local/Hybrid/Cloud selector, local-model selector, OpenRouter-model selector, privacy copy, and disabled/validation states.

- [ ] **Step 1: Add a failing static panel contract test**

Create `modelpanel.test.mjs` following existing source-contract tests. Assert the panel contains the labels `AI location`, `Local`, `Hybrid`, and `Cloud`; emits all three `inference_mode:` actions; uses `inference_local:` and `inference_cloud:` selections; and does not rename/remove the existing `Use hybrid models` control.

- [ ] **Step 2: Run the focused test and verify failure**

Run: `cd showcase/tauri/sidecar && node test/modelpanel.test.mjs`

Expected: FAIL on missing `AI location`.

- [ ] **Step 3: Render the controls using existing panel primitives**

At the top of the Model page's Default tab, use existing `picks`, `modelSelect`, `group`, and status styles. Filter the local selector to provider `local` and the cloud selector to provider `openrouter`. Show exact status copy: Local “AI requests stay on this computer”; Hybrid “Local first; asks before using OpenRouter”; Cloud “AI requests use OpenRouter.” Do not change Accounts, original Hybrid models, Subagents, Backups, or Lite mode.

- [ ] **Step 4: Add minimal responsive/accessibility styling**

Reuse existing segmented-pick and setting-row CSS where possible. Add only styles necessary to prevent long model names from overflowing at the current panel width. Preserve keyboard navigation, labels, focus styles, and existing reduced-motion behavior.

- [ ] **Step 5: Run panel contract and full tests**

Run: `cd showcase/tauri/sidecar && node test/modelpanel.test.mjs && npm test`

Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add showcase/panel/panel.js showcase/panel/panel.css showcase/tauri/sidecar/test/modelpanel.test.mjs showcase/tauri/sidecar/test/run.mjs
git commit -m "feat: add AI location selector"
```

### Task 5: Preserve original behavior, document setup, and build the Windows fork

**Files:**
- Modify: `Roamies/README.md`
- Modify: `Roamies/PRIVACY.md`
- Modify: `Roamies/showcase/tauri/sidecar/about.mjs`
- Modify: `Roamies/showcase/tauri/sidecar/test/about.test.mjs`

**Interfaces:**
- Consumes: complete mode UI and routing behavior from Tasks 1–4.
- Produces: user-facing local/Hybrid/OpenRouter setup instructions and privacy disclosure matching runtime behavior.

- [ ] **Step 1: Update the about contract first**

Extend `about.test.mjs` to require that Model-page help explains AI location separately from the existing Hybrid models feature, says Local never falls back to cloud, and says Hybrid asks before sending text/screenshots to OpenRouter.

- [ ] **Step 2: Run the focused test and verify failure**

Run: `cd showcase/tauri/sidecar && node test/about.test.mjs`

Expected: FAIL because the new AI-location explanation is absent.

- [ ] **Step 3: Update in-app and repository documentation**

Document: connecting Ollama/LM Studio/custom OpenAI-compatible local servers; selecting a vision/tool model with 32k context; connecting OpenRouter without placing keys in files; exact semantics of all three modes; text-versus-screenshot Hybrid consent; x64-on-ARM limitation; and how to revoke/replace a compromised key. Preserve all original Roamies feature documentation.

- [ ] **Step 4: Verify sidecar and native helper baselines**

Run in Git Bash from `Roamies/showcase/tauri/sidecar`:

```bash
npm ci
npm test
npm run build
```

Run from each helper directory supported by the host:

```bash
cargo test --manifest-path ../src-tauri/hands-win/Cargo.toml
cargo test --manifest-path ../src-tauri/voice-win/Cargo.toml
```

Expected: all supported tests PASS and sidecar bundle completes. If ARM64 host tooling cannot execute a target-specific check, record the exact command/error and retain CI as the required x64 verification.

- [ ] **Step 5: Build and manually smoke-test the fork**

Run from `Roamies/showcase/tauri` in Git Bash: `./build.sh dev`.

Verify on Windows: original overlay/voice/panel/control flows still work; Local succeeds with the local server offline error path and never contacts OpenRouter; Hybrid routes ordinary text locally and asks before cloud transmission; denying screenshot consent leaves it unsent; Cloud uses OpenRouter; changing modes does not restart the app or lose conversation history.

- [ ] **Step 6: Run final clean verification**

Run: `cd showcase/tauri/sidecar && npm test && npm run build`

Run: `git status --short` and confirm only intended fork changes and the design/plan documentation are present.

- [ ] **Step 7: Commit**

```bash
git add README.md PRIVACY.md showcase/tauri/sidecar/about.mjs showcase/tauri/sidecar/test/about.test.mjs
git commit -m "docs: explain local hybrid and cloud modes"
```

## Self-Review Results

- Spec coverage: mode semantics, migration, routing, consent, panel UX, safety, credentials, tests, documentation, x64-on-ARM delivery, and deferred native ARM64 work are assigned to Tasks 1–5.
- Step scan: each implementation step names one module boundary or integration action; algorithms are delegated to tests and signatures rather than transcribed.
- Type consistency: modes are always `local | hybrid | cloud`; providers are `local | openrouter`; consent kinds are `text | screenshot`; panel action IDs match Task 2.
- Review focus: each listed failure mode has a named test in its owning task.
- Proportion: the plan reuses upstream routing and UI primitives and adds only two focused modules plus tests; it avoids redesigning Roamies.
