# Catalog screenshots

Images for the plugin catalog listing, made 2026-11-28 from real runs. No API keys or personal paths appear in any of them.

- [`pane.png`](pane.png): the Higgsfield pane (`desktop/plugin.js`) with live data from the plugin's dashboard API (`dashboard/plugin_api.py`), after one free *Estimate* ($0.004); Generate was not pressed. Made by bundling the real pane with esbuild against a stubbed `@hermes/plugin-sdk` and a throwaway-home `hermes dashboard` (127.0.0.1), shot in Chromium at 1.5x. Cropped to the pane itself; the host window around it was a stub, because the pane only renders inside Hermes Desktop.
- [`outputs.jpg`](outputs.jpg): four real live-test outputs, captioned with the model id: `higgsfield-ai/soul/v2/standard`, `alibaba/qwen-image-3/edit` (edit of `assets/banner.jpg`), and frames at 1.0 s of `wan/v2.7/text-to-video` and `alibaba/wan-3.0/text-to-video` (audio on). Frames cut with ffmpeg, grid built with Pillow.
- [`doctor.png`](doctor.png): `hermes higgsfield doctor` and the first lines of `hermes higgsfield models`, run in a throwaway `HERMES_HOME` and rendered to an image with Pillow (home path shortened to `~`; the model list is cut after 6 video entries, marked with `…`).
- [`auto-explain.png`](auto-explain.png): `hermes higgsfield auto explain video --duration 5`, same throwaway home, rendered the same way, on the code that skips `pixverse/v6/image-to-video` (line 9).

`assets/` holds the catalog card image (`banner.jpg`), `demo.gif` and `edit-before-after.jpg`.
