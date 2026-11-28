# Catalog screenshots

Images for the plugin catalog listing, made 2026-11-28 from real runs. No API keys or personal paths appear in any of them.

- [`page.png`](page.png): the Higgsfield page in the Hermes Desktop app sidebar (`Higgsfield` in the nav, route `/higgsfield`), with live data from the plugin's dashboard API (`dashboard/plugin_api.py`) after one free *Estimate* ($0.004); Generate was not pressed. Four stat cards lead — route (`API`, API key stored), the per-generation cap (`$1`), image models (`10`, `auto: higgsfield-ai/soul/st…`) and video models (`25`, `auto: minimax/hailuo-2.3/…`) — then the generate form (what to make, image model, video model, aspect ratio, prompt) with Estimate and Generate. Made by bundling the real page (`desktop/plugin.js`) with esbuild against a stubbed `@hermes/plugin-sdk` and a throwaway-home `hermes dashboard` (127.0.0.1), shot in Chromium at 1.5x. The host window around it is a stub, because the page only renders inside Hermes Desktop.
- [`outputs.jpg`](outputs.jpg): four real live-test outputs, captioned with the model id: `higgsfield-ai/soul/v2/standard`, `alibaba/qwen-image-3/edit` (edit of `assets/banner.jpg`), and frames at 1.0 s of `wan/v2.7/text-to-video` and `alibaba/wan-3.0/text-to-video` (audio on). Frames cut with ffmpeg, grid built with Pillow.
- [`doctor.png`](doctor.png): `hermes higgsfield doctor` and the first lines of `hermes higgsfield models`, run in a throwaway `HERMES_HOME` and rendered to an image with Pillow (home path shortened to `~`; the model list is cut after 6 video entries, marked with `…`).
- [`auto-explain.png`](auto-explain.png): `hermes higgsfield auto explain video --duration 5`, same throwaway home, rendered the same way, on the code that skips `pixverse/v6/image-to-video` (line 9).

`assets/` holds the catalog card image (`banner.jpg`), `demo.gif` and `edit-before-after.jpg`.
