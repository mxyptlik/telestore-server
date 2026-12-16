# TeleStore visual system — revised

**Direction:** familiar file storage, precise and spacious. Typesafe informs oversized landing typography, playful retro windows and a short authored motion sequence. It does not supply product language or application navigation. The rejected Switchboard identity and hardware campaign are retired.

## Surface contract

| Surface | First viewport | Signature |
|---|---|---|
| Storage | Search, All files, Upload, folders, visible files | Actual file thumbnails, quiet sage navigation, selection controls and preview panel |
| Landing | “A home for everything you keep.” + storage and SDK actions | Original retro file/photo windows enter once, a small upload bar fills once |
| SDK docs | Quickstart, short steps, real Python example | Strands-style task navigation and readable code |
| Admin | System health, four metrics, service rows | Restrained status hierarchy, incidents open on demand |

No CRT hardware hero, switchboard branding, operational jargon, tutorial paragraphs in cards or persistent warning banner.

## Tokens

| Role | Value |
|---|---|
| App background | #F5F6F2 |
| Sidebar | #EDF0E8 |
| Surface | #FFFFFF |
| Text | #202923 |
| Secondary | #69726B |
| Primary | #234F3C |
| Accent | #C0E98A |
| Border | #E4E8E0 |
| Body / display | Geist, weights400–650; display uses the same concise modern voice |
| Code / retro labels | Geist Mono,400–500 |
| App title / section / body | 30px /16px /14px; metadata12px target for production |
| Controls / radius | 42–44px primary targets;7px buttons,9px file tiles |
| Spacing | 4,8,12,16,20,24,32,40 |

Fonts and licenses are self-hosted in `frontend/public/fonts/`. Production brand assets and original landing artwork are in `frontend/public/brand/` and `frontend/public/art/`.

## Motion and layout

Landing window entrance: opacity/translate/brief blur,750ms; stagger120ms. Upload progress illustration completes once in2.2s. File tiles lift2px on hover; controls respond150–200ms. No looping flicker or sounds. OS reduced-motion and account toggle disable animations.

Sidebar222px, header83px, content padding38px. Four file columns at large desktop;3 under1200px,2 under900px. Sidebar drawer under650px. Side inspector300px on wide desktop, overlay320px at smaller widths. Cards never expand page width. Docs retain one reading column with optional navigation/TOC.

## Copy budget

A title, an action, and the content. Use short labels. Empty/error states add one useful sentence. Technical behavior belongs in docs and admin, not repeated across the file library.

## Current implementation

The React application implements these surfaces with real Django APIs. See [frontend guide](../../development/FRONTEND.md) and [BUILD-STATUS](BUILD-STATUS.md) for delivered scope and remaining provider/monitoring checks. No static concept app remains.

## Logo and favicon

Canonical folder/T monogram and favicon variants live in [the production brand pack](../../../frontend/public/brand/README.md). HTML and application lockups already use that pack. Theme tokens live in `frontend/src/app.css`; shared current controls live in `components.css`.
