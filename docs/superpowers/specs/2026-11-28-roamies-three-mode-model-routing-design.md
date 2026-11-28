# Roamies Three-Mode Model Routing Design

## Intent

Fork Roamies and preserve its existing desktop companion, overlay, voice, memory, visual explanation, research, and Windows-control features while making model execution an explicit user choice: fully local, hybrid, or fully cloud. The fork is for personal use on a Qualcomm ARM64 Windows laptop, where local inference is desirable but may not reliably handle demanding vision and GUI-grounding tasks.

## Goals

- Add three clear model modes to the existing Model panel: Local, Hybrid, and Cloud.
- Allow the mode to be changed without rebuilding or restarting the application.
- Reuse Roamies' existing local OpenAI-compatible server support and cloud-provider support.
- Keep ordinary work local in Hybrid mode and escalate only tasks the local model is not suitable for.
- Make it visible when screenshots or prompts will leave the laptop.
- Preserve Roamies' current safety confirmations and protected credential storage.
- Keep the fork close enough to upstream that future Roamies changes remain practical to merge.

## Non-goals

- Training or fine-tuning a model.
- Building a new inference runtime for the Qualcomm NPU.
- Rewriting the overlay, agent framework, native Windows helpers, memory, or tool system.
- Guaranteeing that every local model can perform accurate GUI grounding.
- Removing upstream provider choices or replacing OpenRouter with a custom proxy service.

## Anti-goals

- Silently uploading a screenshot while the interface implies that execution is local.
- Storing API keys in source files, settings committed to Git, logs, or command-line arguments.
- Creating three separate agent implementations that drift apart.
- Falling back from Local mode to cloud under any circumstance.
- Making upstream updates unnecessarily difficult through broad architectural rewrites.

## Constraints

- The initial fork baseline is upstream Roamies v0.1.53 at commit `8f0adaab9092c9676752d6560598d6bfc9970925`. Updating the baseline later requires rechecking the provider-selection seam and state migration before implementation.
- The target machine is Windows on Qualcomm ARM64 with eight logical processors and no detected NVIDIA GPU.
- Upstream's published Windows installer and native helper builds are x64. The first fork build may therefore run as x64 under Windows ARM emulation; native ARM64 packaging is a separate future project.
- Useful Roamies models require vision, tool calling, accurate GUI grounding, and at least 32k context. Local model quality and speed are hardware-dependent.
- Roamies is AGPL-3.0. Distribution or network-service use must follow its license obligations.
- The exposed OpenRouter key must be revoked. Replacement credentials are entered through the application and never included in development artifacts.

## Approaches Considered

### 1. Configuration-only fork

Retain the current provider and model selectors with documentation explaining how to configure each mode. This has almost no maintenance cost, but mode switching remains manual and Hybrid behavior is not a coherent product feature.

### 2. Explicit profiles over one routing layer — selected

Add Local, Hybrid, and Cloud profiles to the existing Model panel. Store one mode plus the selected local and cloud models. Route each request through the existing agent/provider infrastructure. This produces the requested user experience with a small, centralized change and preserves upstream architecture.

### 3. Replace the model subsystem

Build a new model gateway and separate local/cloud agents. This offers maximum policy control but duplicates mature upstream behavior, enlarges the security surface, and makes upstream merges harder. It is not justified for the requested outcome.

## User Experience

The Model panel gains a mode selector and shows the configuration needed by the selected mode:

```text
Model Mode
[ Local ] [ Hybrid ★ ] [ Cloud ]

Local model:    <local server and model>
Cloud model:    <OpenRouter model>
Cloud fallback: Used for eligible tasks in Hybrid

Privacy status
Local:  Content remains on this laptop
Hybrid: Ask before the first cloud escalation
Cloud:  Prompts and screenshots may go to the provider
```

The currently active mode remains visible in the panel. When switching modes, configuration is validated before activation: Local requires a reachable compatible local model; Cloud requires a configured cloud provider; Hybrid requires both.

If Hybrid decides that a task needs cloud processing, it asks before the first escalation that can transmit user content. The confirmation states what will be sent, such as the prompt, screenshot, or both. The user can allow once, allow for the current session, or cancel. “Allow once” covers one user-initiated agent turn, including the provider retries and tool loop required to finish that turn; it does not authorize the next user message. Session consent is scoped by transmitted content class: consent for text does not authorize a later screenshot, while screenshot consent also covers the accompanying text needed to interpret it. Persistent blanket permission is intentionally excluded from the first version.

## Mode Semantics

### Local

- Every model request uses the configured local server and model.
- Network use by unrelated features such as update checks or explicitly installed connections remains governed by existing Roamies behavior; the label refers specifically to AI inference.
- No cloud fallback occurs on failure, timeout, unsupported capability, or low confidence.
- Failures explain the missing capability or connection and offer a link back to Model settings.

### Cloud

- Every AI-model request, including background memory extraction, summarization, planning, and metadata generation, uses the configured cloud model. Non-model local helpers such as speech recognition and Windows automation remain local.
- Version one exposes OpenRouter as the cloud backend for the three-mode profile. Existing upstream providers remain intact and usable through their existing configuration, but generalizing the new profile UI to every provider is deferred.
- Existing local speech recognition, memory storage, native control helpers, and safety checks remain local.
- The panel clearly distinguishes local supporting components from cloud AI inference.

### Hybrid

- Normal text conversation, memory extraction, summarization, and simple tool selection use the configured local model when it satisfies the request's required capabilities.
- Screen interpretation, visual explanation, GUI grounding, and other image-bearing requests may use cloud when the local model is unavailable, lacks the required capability, or fails a bounded attempt.
- Web research does not automatically imply cloud-model inference: tools may access the web under existing permissions while reasoning can remain local. The UI describes inference privacy separately from tool/network activity.
- A request is handled by one primary model at a time. The first version does not split a single reasoning turn across multiple models.

## Routing Design

Introduce a single mode-policy decision point immediately before the existing model invocation. It accepts request metadata already known to the agent layer—whether images are attached, whether precise pointing is required, required tool support, and the configured model capabilities—and returns the selected existing model/provider configuration.

The initial Hybrid policy is deterministic:

1. Use local for requests without images when the local model supports the required tools and context.
2. Use local for image requests only when the model catalog marks it vision-capable.
3. Prefer cloud for requests explicitly requiring precise pointing/GUI grounding unless the selected local model is marked as an approved grounding model.
4. If a local attempt fails because of connection, context, malformed tool calls, or unsupported image input, permit one cloud escalation after the required privacy confirmation.
5. Do not interpret a merely undesirable answer as permission to resend user content to cloud. Quality-based automatic retries are excluded initially because they are difficult to make predictable and private.

The approved-local-grounding marker can initially be derived from upstream's existing supported model metadata/name handling. No new benchmarking framework is part of this change.

## State and Configuration

Persist only:

- `modelMode`: `local`, `hybrid`, or `cloud`.
- The existing selected local server/model identifiers.
- The existing selected cloud provider/model identifiers.
- Session-scoped cloud-escalation consent remains in memory and is cleared on restart.

Continue using upstream credential mechanisms. OpenRouter/API credentials remain in the existing auth store; voice credentials remain protected through the existing Windows DPAPI path. Mode settings contain identifiers, never secrets.

When upgrading an existing installation, preserve its selected model and default to Cloud if it currently uses a cloud provider, or Local if it currently uses a local server. Do not silently choose Hybrid during migration.

## Safety and Privacy

- Existing file, command, URL, app-control, send, delete, and payment safeguards remain unchanged and run independently of model mode.
- Every cloud escalation in Hybrid must pass the privacy-consent gate before the provider call is constructed.
- Logs record the selected mode/provider, routing reason, timing, and error class, but not raw prompts, screenshots, tokens, or keys.
- Local mode must be covered by a test proving that no cloud provider invocation occurs after local failure.
- Hybrid tests cover text-local routing, image/capability routing, consent denial, one-time/session consent, and bounded fallback.
- Cloud tests verify direct routing and accurate privacy labeling.

## Builder Decisions

The implementer should locate the narrowest existing provider-selection seam in the pinned upstream revision and use current panel component/style conventions. Exact filenames, internal type names, and test fixture structure should follow the forked source at implementation time. The implementer may refine error wording and model-capability detection as long as mode semantics and privacy guarantees above remain intact.

## Delivery Sequence

1. Fork/clone upstream and establish a buildable x64-on-ARM development baseline.
2. Add persisted mode state and migration behavior.
3. Add the centralized routing policy with unit tests.
4. Add privacy consent for Hybrid escalation.
5. Add the three-mode Model-panel interface and validation.
6. Run sidecar tests, Rust/native-helper checks available on the laptop, and a manual Windows smoke test of all three modes.

Native ARM64 packaging, Qualcomm NPU acceleration, model benchmarking, and automatic quality scoring remain separate follow-up projects.
