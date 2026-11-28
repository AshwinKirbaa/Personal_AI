# Roamies: primary-source research and Windows build assessment

Research date: 2026-11-28  
Repository revision inspected: [`8f0adaab9092c9676752d6560598d6bfc9970925`](https://github.com/KenKaiii/Roamies/tree/8f0adaab9092c9676752d6560598d6bfc9970925) (Roamies 0.1.53)

## Executive summary

Roamies is a cross-platform, always-on-top desktop companion and general AI agent. Its visible character, speech bubbles, cards, diagrams, pointer rings, and ask bar are HTML/CSS/JavaScript drawn in transparent Tauri WebViews; the agent loop runs in a bundled Node.js sidecar; Windows speech recognition and computer control live in separate Rust executables. It is therefore feasible to build on a normal Windows 10/11 x64 development laptop, but reproducing the full product is substantially more involved than drawing a pet overlay.

The fastest realistic path is to install the published Windows release and use a cloud model/API. Building upstream unchanged requires Git Bash, Rust, Node 22+, Microsoft C++ Build Tools, WebView2, and the repository's Bash build pipeline. Running the *AI model locally* is a separate hardware question: Roamies requires vision, tool calling, accurate GUI grounding, and at least 32k context. Upstream recommends Qwen3-VL 8B as the smallest worthwhile local option (~6 GB at 4-bit), while its stronger 30B/32B recommendations need roughly 20 GB just for quantized model weights. On an ordinary 16 GB laptop without a capable discrete GPU, cloud/OpenRouter is the credible route; local 8B may run slowly or with reduced grounding quality.

## What a user can actually see and do

The public feature set is unusually broad:

- Speak by holding `Ctrl+Alt`, or type into a small field opened with `Ctrl+Shift`; on Windows, the user can circle part of the screen while speaking so the request includes that visual region.
- Hear spoken replies through Fish Audio or a selected Gemini voice. Windows input transcription is local, using NVIDIA Parakeet TDT 0.6B v3 through an ONNX export; the roughly 670 MB model downloads during setup rather than shipping in the installer.
- Keep memories, one-off and repeating reminders, scheduled background jobs, chats, learned/imported skills, and MCP-style service connections.
- Ask about the current screen. Roamies can show cards, graphs, timelines, images, geometry, quizzes, animated 3D material, and other explanations beside the content.
- Request a walkthrough: it highlights/rings the exact target control, speaks the step, waits for the user's click, then advances.
- Allow it to open apps, websites, and files, and click, type, scroll, or invoke accessible controls. These powers are off by default; risky steps prompt for confirmation.
- Pick among multiple animated characters and three display sizes, including a cursor-sized form that follows the mouse.
- Configure everything in a tray panel; show/hide the companion with `Ctrl+Shift+S`; stop an answer with Escape; receive signature-checked application updates.

These statements come from the upstream [feature description and platform matrix](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#why-roamies), including the [additional panel, safety, jobs, skills, connections, and update behavior](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#also-included). They are also reflected in discrete sidecar modules for [jobs](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/jobs.mjs), [skills](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/skills.mjs), [MCP connections](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/mcp.mjs), [screen drawing](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/draw.mjs), and [safety checks](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/safety.mjs).

## Architecture

### 1. Tauri shell and WebView UI

The native shell is Rust/Tauri 2. It owns global shortcuts, tray behavior, panel and onboarding windows, one overlay WebView per monitor, app lifecycle, updater integration, and the native helpers. The package pins Tauri 2.12.7 and the global-hotkey, single-instance, and updater plugins; its release profile enables LTO and stripping ([Cargo manifest](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/Cargo.toml)). The frontend is plain static web content in `showcase/`, not React or another SPA framework ([desktop entry point](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/desktop.html), [panel](https://github.com/KenKaiii/Roamies/tree/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/panel), [character code](https://github.com/KenKaiii/Roamies/tree/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/roamies)).

### 2. Node.js agent sidecar

The "brain" is a Node 22+ sidecar built around `@kenkaiiii/gg-agent`, `gg-ai`, `gg-core`, `ggcoder`, Anthropic's Claude Agent SDK, and Zod ([sidecar manifest](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/package.json)). The Rust shell launches the bundled Node runtime and `sidekick.mjs`, gives it piped stdin/stdout, and exchanges newline-delimited JSON; stdout is reserved for the protocol and logs go to stderr ([Rust process bridge](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/src/sidecar.rs), [sidecar protocol entry point](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/sidekick.mjs#L1-L4)). This process owns provider/model selection, conversations and memory, prompts, tools, routing and fallbacks, background agents, jobs, voice services, and persistence.

### 3. Windows-native speech and "hands"

The Windows bundle contains three external binaries: bundled Node, `roamies-voice`, and `roamies-hands`; it also ships ONNX Runtime and the Visual C++ runtime DLLs ([Windows Tauri configuration](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/tauri.windows.conf.json)).

- `roamies-voice` captures audio through CPAL and runs Parakeet locally via `parakeet-rs` with a dynamically loaded Microsoft ONNX Runtime ([voice helper manifest](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/voice-win/Cargo.toml)).
- `roamies-hands` uses Windows UI Automation, GDI/`BitBlt`, `PrintWindow`, Windows Media OCR, and keyboard/mouse APIs ([hands helper manifest](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/hands-win/Cargo.toml)). It first reads semantic accessibility trees and can invoke, toggle, select, expand, focus, scroll, or set a control value through UI Automation patterns ([UIA implementation](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/hands-win/src/uia.rs)); it falls back to screenshots and Windows OCR for pixels/text and uses `SendInput` for physical mouse/keyboard actions ([capture](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/hands-win/src/capture.rs), [OCR](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/hands-win/src/ocr.rs), [actions](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/hands-win/src/act.rs)).

## How the overlay and controls work

The main overlay is one borderless, transparent, non-resizable, always-on-top WebView per display. It is hidden from the taskbar, shown on every workspace, initially unfocusable, and normally click-through. JavaScript reports when the cursor is over an interactive bubble/button; Rust then toggles `set_ignore_cursor_events` so only that interaction is captured. On Windows, the shell calls `SetWindowDisplayAffinity(..., WDA_EXCLUDEFROMCAPTURE)` so the overlay does not appear in screenshots, screen shares, or the screenshots Roamies sends to a model ([window creation and click-through code](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/src/main.rs#L1328-L1380), [capture exclusion and hot-region toggle](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/src/main.rs#L262-L289)). The settings panel is a separate transparent, undecorated, always-on-top WebView positioned relative to the tray icon ([panel construction](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/src-tauri/src/main.rs#L794-L867)).

This design is the core reusable pattern for a Windows clone: transparent Tauri/WebView overlays for rendering, dynamic click-through for interaction, a non-overlay panel for settings, and a native capture/automation helper isolated from the model loop.

## Model and API setup

### Cloud providers and OpenRouter

Roamies offers OAuth-style sign-in for Claude and ChatGPT and API-key cards for Anthropic, OpenAI, Gemini, xAI, Kimi/Moonshot, GLM/Z.AI, MiniMax, Xiaomi MiMo, DeepSeek, Sakana, OpenRouter, Hugging Face, and OpenCode variants; these provider-owned key links are explicit in [the provider setup module](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/providers.mjs#L22-L39). It caches OpenRouter's full model catalog and filters selectable primary models to those that support images, because screen screenshots are part of normal operation ([catalog note](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/sidekick.mjs#L395-L398), [image-capability filter](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/providers.mjs#L14-L16)).

For OpenRouter, create a key on its dashboard, paste it into Roamies' Model page, and select a vision- and tool-capable model. OpenRouter documents one OpenAI-compatible base URL (`https://openrouter.ai/api/v1`), bearer-key authentication, multimodal inputs, tool calls, streaming, and provider fallback ([OpenRouter developer platform](https://openrouter.ai/developers), [official support/API summary](https://openrouter.ai/support/)). OpenRouter is an aggregator, so messages/screenshots leave the laptop and are processed under the selected route's policies; it should not be described as a local mode.

The application's AI credentials live in `~/.gg/auth.json`, shared with GG Coder. Voice-provider keys are treated separately: on Windows they are encrypted for the current Windows user with DPAPI and stored as blobs in `~/Roamies/Data/secrets.json`; secrets travel to the helper through stdin rather than command-line arguments, with no plaintext fallback ([credential storage implementation](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/secrets.mjs#L1-L7), [Windows DPAPI branch](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/secrets.mjs#L87-L102)).

### Local models

Roamies discovers Ollama at `http://127.0.0.1:11434`, LM Studio at `http://127.0.0.1:1234/v1`, and user-supplied OpenAI-compatible servers. It normalizes custom addresses to `/v1`, verifies that a server responds before saving it, and admits primary-chat models only if they support both images and tools ([local-server implementation](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/sidecar/local.mjs)). The README additionally requires accurate GUI grounding and at least 32k context, recommending Qwen3-VL 8B as the minimum credible model and Qwen3-VL 30B-A3B when ~20 GB of 4-bit model memory fits ([local model guidance](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#local-models)).

Ollama officially supports native Windows 10 22H2+, serves its API at port 11434, needs at least 4 GB just for installation, and may need tens to hundreds of GB for model files ([Ollama Windows documentation](https://docs.ollama.com/windows)). Its API supports both [vision](https://docs.ollama.com/capabilities/vision) and [tool calling](https://docs.ollama.com/capabilities/tool-calling). Important practical constraint: Ollama defaults to only 4k context below 24 GiB VRAM, while Roamies needs at least 32k; increasing context also increases memory use ([Ollama context-length documentation](https://docs.ollama.com/context-length)).

LM Studio's official Windows recommendation is 16 GB RAM and at least 4 GB dedicated VRAM, with AVX2 required on x64 ([LM Studio system requirements](https://lmstudio.ai/docs/app/system-requirements)). Its Developer page or `lms server start` exposes an OpenAI-compatible localhost server, normally at port 1234, and authentication is optional by default ([server setup](https://lmstudio.ai/docs/developer/core/server), [API quickstart](https://lmstudio.ai/docs/developer/rest/quickstart)). Once the model/runtime files are downloaded, its local server can operate offline and requests stay local ([offline operation](https://lmstudio.ai/docs/app/offline)).

## Platform constraints that matter on Windows

- Published Roamies builds require Windows 10 or later and are x64. The installer is currently unsigned, so SmartScreen warns on first run ([installation instructions](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#get-started)).
- Roamies cannot click or type in applications running elevated as Administrator when Roamies itself is not elevated; Windows input-integrity boundaries apply. Real clicks/keys/scrolling temporarily borrow the user's cursor ([Windows platform note](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#L264-L266)).
- Windows OCR requires an installed Windows language that includes optical character recognition. Accessibility quality varies by target application; canvas/GPU/custom controls may force screenshot/OCR and coordinate-based action instead of semantic UIA.
- Full local speech requires the one-time ~670 MB Parakeet model download. Claude-plan sign-in may additionally download Claude Code (~140 MB) ([setup download note](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#L283-L285)).
- Per-monitor overlay geometry and scaling are nontrivial. The code explicitly creates a window per display and has platform-specific coordinate conversion; any rewrite should preserve this structure rather than begin with one virtual-desktop window.

## Realistic build path on a Windows laptop

### Path A — use it now (lowest risk)

1. Install the published x64 setup executable on Windows 10/11.
2. Complete setup and allow microphone/accessibility-related prompts.
3. Start with OpenRouter or another cloud provider and choose a model whose catalog entry supports both images and tools. This avoids local-model memory pressure while validating the overlay, voice, reminders, and computer-control workflow.
4. Add a Fish Audio or Gemini key only if spoken output is wanted; speech *input* remains local on Windows.

### Path B — build upstream source unchanged

1. Install Git for Windows and run all repository build commands in **Git Bash**, as upstream explicitly requires.
2. Install Node.js 22+, Rust via rustup, and the Tauri Windows prerequisites. Tauri requires Microsoft C++ Build Tools with "Desktop development with C++" and Microsoft Edge WebView2; WebView2 is normally already present on supported Windows 10/11 systems ([Tauri prerequisites](https://v2.tauri.app/start/prerequisites/)).
3. Clone the repository, enter `showcase/tauri`, then run `(cd sidecar && npm ci && npm test)`.
4. Run `./build.sh dev` for a debug binary or `./build.sh` for the Windows installer. The script fetches ONNX Runtime, builds optimized voice and hands helpers, bundles a target-specific Node runtime, and invokes Cargo/Tauri ([upstream build instructions](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/README.md#get-started), [build script](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/showcase/tauri/build.sh)).
5. Expect several gigabytes of toolchains, npm/Cargo caches, runtime downloads, and build artifacts. Internet access is required for first build and first speech-model/provider setup.

### Path C — customize or recreate

Use an incremental vertical slice rather than attempting the full agent first:

1. Build a single transparent click-through Tauri overlay with one animated character, tray panel, and show/hide shortcut.
2. Expand to one overlay per monitor and add capture exclusion, DPI conversion, dynamic interactive regions, and a text ask bar.
3. Add a Node sidecar over newline-delimited JSON and integrate one OpenAI-compatible vision/tool API (OpenRouter is the broadest validation target).
4. Add screenshot capture and model-driven drawing/highlighting, but keep computer actions disabled.
5. Add Windows UI Automation reads and safe semantic actions, then OCR/coordinate fallbacks and explicit risk confirmation.
6. Add local STT, TTS, persistence/reminders/jobs, local-model discovery, skills/connections, self-update, and packaging only after the core loop is reliable.

This order creates a useful product early and keeps the highest-risk surfaces—GUI grounding, arbitrary input injection, credential handling, downloads, and updater security—until their prerequisites are testable. Reusing upstream code also carries the repository's AGPL-3.0-only obligations; review the [license](https://github.com/KenKaiii/Roamies/blob/8f0adaab9092c9676752d6560598d6bfc9970925/LICENSE) before distributing a derivative or operating modified code as a network service.

## Bottom line for a typical laptop

- **Any supported Windows x64 laptop:** published Roamies + a cloud/OpenRouter model is realistic.
- **16 GB RAM, integrated graphics:** source build is realistic; local AI may technically run but 32k context and vision/tool workloads will be slow and memory-constrained. Prefer cloud inference.
- **16 GB RAM + 6–8 GB VRAM:** Qwen3-VL 8B at 4-bit is the plausible entry point, but accurate small-icon grounding remains imperfect and context/KV-cache overhead can exceed the quoted ~6 GB weight size.
- **24–32 GB system RAM + roughly 20–24 GB usable VRAM:** the recommended 30B-A3B/32B class becomes credible; this is workstation/gaming-laptop territory, not a generic laptop assumption.

The upstream project is a valuable implementation reference precisely because it separates UI, agent orchestration, and privileged platform integration. For a personal assistant project, adopting that separation—and initially using OpenRouter rather than forcing local inference—is the most credible route to a working Windows prototype.
