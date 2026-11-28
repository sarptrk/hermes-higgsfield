# Catalog screenshots

Images for the plugin catalog listing, made 2026-11-28 from real runs. No API keys or personal paths appear in any of them.

- [`page.png`](page.png): the Higgsfield page in the real Hermes Desktop app, taken by the maintainer on 2026-11-28 and cropped to the sidebar (the `Higgsfield` entry outlined) and the page. Four stat cards: route (`API`, API key stored), the per-generation cap (`$1`, checked before upload), image models (`10`, with the `auto` pick) and video models (`25`, with the `auto` pick); then the generate form (what to make, model, aspect ratio, prompt) with Estimate and Generate. Taken on 0.2.1, which showed both model selects; since 0.3.0 the form shows only the select for the kind being made.
- [`outputs.jpg`](outputs.jpg): four real live-test outputs, captioned with the model id: `higgsfield-ai/soul/v2/standard`, `alibaba/qwen-image-3/edit` (edit of `assets/banner.jpg`), and frames at 1.0 s of `wan/v2.7/text-to-video` and `alibaba/wan-3.0/text-to-video` (audio on). Frames cut with ffmpeg, grid built with Pillow.
- [`doctor.png`](doctor.png): `hermes higgsfield doctor` and the first lines of `hermes higgsfield models`, run in a throwaway `HERMES_HOME` and rendered to an image with Pillow (home path shortened to `~`; the model list is cut after 6 video entries, marked with `…`).
- [`auto-explain.png`](auto-explain.png): `hermes higgsfield auto explain video --duration 5` on 0.3.0, same throwaway home (`auth_mode: api`, `max_cost_usd: 0.5`), rendered the same way: `pixverse/v6/image-to-video` is skipped (line 2), and the pick names the two models the cap ruled out.

`assets/` holds the catalog card image (`banner.jpg`), `demo.gif` and `edit-before-after.jpg`.
