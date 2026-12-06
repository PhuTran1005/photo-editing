# Design notes: from the specification to the built app

The reference document (`Local_Portrait_Studio_Desktop_UIUX_Design_Specification.docx`) defines twelve
screens, interaction contracts, a state model and a privacy data contract. The app implements all of
them. This note records where the interface deliberately departs from the mockups and why, so the
changes can be cited in the term report.

## Principles kept from the spec

* **Truthful status.** No "READY" without evidence. Readiness comes from a validated model folder, the
  status pill says *installed* vs *ready (loaded)*, and the network badge shows a live count of blocked
  attempts.
* **The original is immutable.** It is opened read-only, never copied, and only referenced by path plus
  a SHA-256 for safe resume.
* **Explicit export, consent-driven cleanup.** Both are separate user actions with confirmations, and
  cleanup reports per-file outcomes.
* **Bounded privacy claims.** Every privacy surface also states its limits (app-level guard, not an OS
  firewall; macOS features outside the app's control).

## Changes to the reference UI

| Reference | Built app | Why |
|---|---|---|
| Separate *Files* and *Privacy* nav items | One **Privacy & files** page | Both answered "what is on my disk"; one place is easier to find (study task T3) |
| "T5" avatar in the top bar | Removed | An account-like avatar contradicts "no account" |
| Brush/Eraser/Clear duplicated in toolbar and inspector | Tools in the toolbar; inspector holds the numbered task flow (Frame → Area → Describe → Options) | One control per function; the inspector reads as a checklist |
| Modal "Generating" dialog | **Inline progress** in the inspector + live preview on the canvas | The user can keep inspecting, zooming and comparing; Cancel stays one click away; the result appears where the user is looking |
| Pre-flight on every run | Pre-flight by default, with "Show this summary before every generation" | Keeps the research checkpoint without forcing it on repeat use |
| Static "Identity preservation: High" | **Protect detected face** (and *Keep hair unchanged*) shown as a mint overlay on the canvas, **bit-exact compositing** outside the mask, and a warning before an edit would redraw the face | A concrete, inspectable mechanism instead of an unverifiable promise. Protected pixels and pixels outside the mask are copied back exactly |
| Manual painting only | **Smart select → Clothing / Background** (local portrait analysis, with face detection + GrabCut as a fallback) and *Invert* | The two primary tasks in the brief become a single click; the brush stays for refinement |
| Free crop | **Square frame**, auto-centered on the face (head-and-shoulders proportions) | Profile photos are square; edits are generated inside the frame, which is also the export crop |
| Fixed temporary workspace | Per-session choice: **private session folder** or **memory only** | Memory-only sessions write nothing until export, which is the strongest privacy option |
| Network toggle in Settings | **Always on**, shown as locked | The editor has no feature that needs the network, so an "off" switch would only be a foot-gun |
| Light theme only | **Light / Dark / System** | A dark, neutral surround is standard for judging photo color; follows macOS appearance |
| — | **Prompt idea chips**, a 500-character counter, and a disabled Generate button that states its reason | Lowers the blank-prompt barrier; the spec's "inline explanation names the missing condition" |
| — | **Research study mode** (consent, participant ID, *Lifecycle* vs *Minimal badge* condition, acceptability rating, local JSONL log without images or prompt text) | Implements the spec's HCI evaluation hooks (contributions 2–3, tasks T1–T4) inside the artifact |

## Interaction details worth noting

* The **Generate** button is disabled until there is a non-empty mask inside the frame, a non-empty
  prompt and a usable engine. The text below it says which condition is missing. Without a model it
  becomes *Set up a local model* and opens the recovery sheet (S12).
* **Undo/redo** covers mask strokes, smart select, invert, clear, frame changes and version switches.
  Text fields keep their own native undo.
* **Compare** opens automatically after a generation, with the split at 50%. ← → move it and labels
  stay visible. The mask overlay hides so the result can be judged.
* The **versions strip** always keeps the read-only Original first. Each version shows steps and
  runtime, and its menu offers compare, reuse prompt, export and delete (with confirmation and the
  exact files named).
* **Errors** appear inline in the inspector with a category (memory, model files, numerical,
  dependency, engine stopped) and a concrete next step. They always end with "Your photo, mask and
  existing versions are unchanged."
* **Keyboard**: everything in the spec's shortcut table, plus ⌘↩ generate, ⌘. cancel and ⌘/ help.
  Single-letter tools only act while the canvas has focus. Visible focus rings come from the theme.
* **Accessibility**: status is never color-only (icon + text pills); text tokens were checked for
  ≥4.5:1 contrast; there is a reduced-motion setting that follows macOS; controls have accessible names.
* **Responsive**: the home and settings grids stack below ~1080 px, and the editor toolbar drops labels
  in two steps (minimum window 1120 × 720).

## Engineering decisions behind the UX

* **Separate engine process** (multiprocessing *spawn*, as on macOS). The UI never blocks. Cancellation
  is checked at every denoising step. A crash or out-of-memory kill becomes an inline error, and the
  engine exits by itself if the editor is force-quit.
* **Generate where the edit is, keep everything else.** The model sees the selected area plus some
  context at its native resolution (non-square when the selection is wide or tall), so a small edit is
  generated with more detail. The result is color- and grain-matched to the untouched surroundings,
  hair edges against a new background are color-corrected, and it is blended back only inside the
  feathered mask. The face and the rest of the photo stay at the original working resolution (long
  edge ≤ 2048 px).
* **Checkpoint compatibility** is enforced: a base text-to-image checkpoint (4-channel UNet) is rejected
  with an explanation, as the spec warns.
* **Offline by construction**: `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE` and telemetry opt-outs are set
  before any import, models load with `local_files_only=True`, and the socket guard blocks and logs
  anything that still tries to connect.

## Known limitations

* Smart select and pixel-precise face/hair protection use a face-parsing model (CelebAMask-HQ), whose
  license allows non-commercial research and educational use only. Without it the app falls back to a
  Haar face detector, a protective oval and GrabCut, which need brush refinement.
* In very tight ID-style crops there is almost no clothing to select. The app reports "No clothing
  found" instead of guessing.
* Generation speed depends on the Mac and was not measured on Apple Silicon during development. On a
  server CPU, one 512 px result at 30 steps took about 2–2.5 minutes; the Apple GPU (MPS) should be much
  faster. Measure on the study Mac before setting task time limits.
* The live preview is a fast linear projection of the latents, so it looks noisy until the last steps.
* Launching through `run.sh` or the generated `.app` shows "Python" in the macOS menu bar title. A fully
  self-contained, signed `.app` would need PyInstaller/py2app and code signing, which is outside this
  prototype's scope.
