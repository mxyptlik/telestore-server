# TeleStore brand assets

The shared folder/T monogram used by the web app, favicons and application icons.

| File | Use |
|---|---|
| `logo-mark.svg` | Primary scalable mark |
| `logo-mark-mono.svg` | Single-colour mark |
| `logo-wordmark.svg`, `logo-wordmark.png` | Horizontal logo lockup |
| `favicon.svg`, `favicon.ico`, `favicon-16.png`, `favicon-32.png`, `favicon-48.png` | Browser icons |
| `apple-touch-icon.png` | Apple touch icon |
| `icon-192.png`, `icon-512.png` | Application icons |

Use the canonical SVG for larger surfaces and prepared PNG/ICO variants for small icons. Preserve the proportions and leave clear space around the mark. The palette is forest green and warm white; avoid stretching, adding badges or replacing the mark with a generic symbol.

[frontend/index.html](../../index.html) connects the browser icons. The [Brand component](../../src/components/Brand.tsx) uses the mark with the application wordmark. These assets alone do not provide offline/PWA functionality; this checkout has no web app manifest.

Project-authored assets are covered by the repository's [MIT licence](../../../LICENSE). Bundled fonts retain their [separate licence notices](../fonts/README.md).
