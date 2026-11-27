# Model discovery (CLI route)

The plugin ships 14 models by hand; the CLI route also offers the image and video models from the CLI's own list, without waiting for a plugin release. The tables of what is currently offered are on [Models](models.md#all-models).

Two free CLI calls feed it, both cached at `<hermes home>/cache/higgsfield/cli-models.json`: `model list --json` (plus one `--version`) and, for an id that is picked, `model get <id> --json`. When they run:

- never from import, `is_available()`, the capability report, the setup schema or the default model — those read the cache, or ship only the curated 14 when there is none;
- one list call in `hermes higgsfield models --refresh`, in the setup wizard when the CLI route is chosen, and on the first generation of a **discovered** model once the cache is older than `model_cache_ttl_hours` (24 by default; `0` turns discovery off and leaves the curated 14; a curated model never triggers a refresh);
- the free readiness probe behind `status` and `doctor` runs the same `model list --json`; when there is no model cache yet it writes that answer to `cli-models.json`, and it never renews or rewrites a populated cache (that stays the refresh's job);
- one `model get` for a discovered id when you select it with `hermes higgsfield model`, or the first time it runs.

A refresh that fails — no binary, not logged in, `No workspace selected.`, a timeout, unreadable JSON — keeps whatever is cached (stale is fine), logs at debug level and never raises into Hermes; a corrupt cache file is ignored, so the worst case is the curated 14. A curated id that a successful refresh no longer lists is marked `[not listed by Higgsfield on <date>]`, never hidden and never blocked.

**What a discovered model's spec is built from, and from nothing else.** The schema is the whole source, so the plugin advertises only what it can prove:

- aspect ratios: the `aspect_ratio` enum, minus `auto` (the service refuses it without a reference image, so it is never offered);
- resolution: the `resolution` enum, unless every value is digits — a numeric-looking flag value is parsed as a number by the CLI, so those are neither advertised nor sent;
- duration: an integer `duration` enum only. Without one the server's bounds are unknown, so no duration control is offered and no `--duration` is sent; the model's own default duration applies;
- audio: a `generate_audio` / `sound` boolean is sent as `false`, and a `sound` enum of `on` / `off` as `off`, the same way the curated Veo 3.1 Lite is handled;
- source images: `start_image` means one image, sent as `--start-image`; `image_references` means references, sent as `--image-references`, up to the cap the schema's own rule names, or 1 when the schema is silent about it;
- source images and the mode: when the schema names a reference-capable `mode` (`omni_reference`, else `image-to-video`), it is sent only with the source images, because the text-only default refuses reference media;
- nothing else: no seed, negative prompt or other parameter is sent unless the schema names it and you asked for it, and no schema default is sent on your behalf (audio `false` excepted). A field the schema does not name is never sent.

The consequence is the conservatism above and one caveat: the schema's CEL rules are not evaluated. Against the 2026-11-27 list, seven listed ids are excluded because a rule demands a video or audio input the plugin never sends, so they could only ever fail: `ad_multiplier_v2`, `hf_mult_motion_control`, `hf_mult_motion_control_flash`, `hf_mult_replace_object`, `hf_mult_replace_object_flash`, `sam_3_video` and `intone`. Another 27 image and video ids were not offered because they have no string `prompt` (17, upscales and paint/outpaint tools) or a required parameter the plugin cannot fill (10: source media, a style, a mode, an aspect ratio, output dimensions). Of the 125 listed then, 28 are not image or video (13 3D, 11 audio, 3 data, 1 text) and never offered; 13 of the curated 14 are listed. That leaves the 49 in [Models](models.md#all-models) — a snapshot of that day's list. The 76 quoted there is the same list read without schemas: 97 of the 125 listed ids are image or video, 76 of those are offered as stubs until their schema is fetched.

A discovered model is unverified; see [Known limitations](design.md#known-limitations).
