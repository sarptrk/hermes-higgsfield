# `auto`: the model that picks itself

Most people do not want to memorise 35 model ids to find out which one takes a source image and
sound. Set `image_model: auto` (or `video_model: auto`, `/higgsfield model image auto`) and the
plugin picks per request — visibly, and by rules you can read. Every result it produces carries
`auto_reason`: the router's one-line explanation of the pick, the same sentence `auto explain`
prints.

1. **Filter by what the request needs.** Reference images (and how many), sound, aspect ratio,
   duration. A model that cannot serve the request is dropped with a named reason, never
   silently; a model that takes fewer source images than the call carries is dropped with
   `takes at most N source images; M were given`, and when nothing fits the refusal names the
   route's limit.
2. **Order by price, or by the benchmark ladder.** `auto_quality: standard` (the default) picks the
   cheapest qualifying model on the same price basis the cap check uses: the price for the
   requested duration when it is known, else the model's documented default, else its shortest
   listed duration, else its lower bound; an undocumented price ranks last, and the curated
   ladder only breaks ties. For a price *range* that basis is the range's floor — its
   lowest-resolution rate — while the payload goes out at the model's default resolution, so a
   range-priced model can cost more than its rank suggests (Wan 3.0 ranks at its 480p rate but is
   sent at 720p); with a cap, the live estimate still decides what is submitted. `high` walks the
   curated ladder in `auto.py` from the best end down; it is ranked by public benchmark, not by
   price (see below). A discovered (unverified) id never outranks a curated rung.
3. **Check the route's own cap.** The API route checks `max_cost_usd`, the CLI route checks
   `max_credits`, and neither reads the other's cap. On the CLI route a candidate whose credit
   price for this request is unknown or above `max_credits` is dropped. On the API route only a
   candidate whose lowest documented USD price is above `max_cost_usd` is dropped; unknown and
   range-spanning prices stay, and the live `/estimate` before submitting decides. The walk then
   continues to the best model that still fits under the cap: over-cap candidates are dropped,
   never silently sent. The pick's reason names every model the cap ruled out and its price
   (for example `skipped over your $0.10 cap: recraft/v4.1/pro/text-to-image ($0.21)`), in the
   route's own unit. Only when nothing fits is the answer a refusal, naming the model the walk
   would have picked and the cheapest qualifying alternative; the cap itself is never exceeded.

## How the `high` ladder is ranked

The order is public human-preference Elo, read **2026-11-28**: **Artificial Analysis**
(AA-Image-T2I, AA-Image-Editing, AA-Video-T2V and AA-Video-I2V v2.1) first, with **Arena**
as the second opinion where AA has no entry. AA's two image boards share one anchor
(FLUX.2 [dev] at 1000) and so do its two video boards (Kling 3.0 Pro 1080p at 1000), so a
text-to-image score compares with an editing score, and a text-to-video score with an
image-to-video one. Within **12 Elo** (about one AA image interval) the **faster** rung wins;
then the cheaper. A model that does both sides of a kind is scored on the mean of its two
boards.

A rung no board scores sits below every benchmarked model of its task and its pick's reason
says `no public benchmark` instead of implying a measured win. That is the four Higgsfield
Soul ids, Kling 2.5 Turbo Standard (720p), the unmeasured Kling 3.0 Standard/Turbo tiers and
Wan 2.7 image-to-video. An unmeasured tier with a measured sibling (Standard and Turbo below
Pro) is placed just below it; a model AA omits but Arena scores (Kling 2.5 Turbo, Hailuo 2.3)
is placed by its Arena *rank* next to the nearest AA-scored model — never by comparing an
Arena Elo with an AA Elo.

`standard` is unaffected: it still sorts by price and uses the ladder only to break ties. The
speed figure in each rung's comment is the ladder's own estimate, because AA publishes
generation time only inside client-side charts; the tie-break between equal-Elo rungs is
therefore an estimate, not a measurement.

Sources, all read 2026-11-28:

- Artificial Analysis image leaderboards: [text-to-image](https://artificialanalysis.ai/image/leaderboard/text-to-image), [editing](https://artificialanalysis.ai/image/leaderboard/editing)
- Artificial Analysis video leaderboards: [text-to-video](https://artificialanalysis.ai/video/leaderboard/text-to-video), [image-to-video](https://artificialanalysis.ai/video/leaderboard/image-to-video)
- Artificial Analysis [image methodology](https://artificialanalysis.ai/methodology/image) (Elo from pairwise votes; generation time)
- Arena: [text-to-image](https://arena.ai/leaderboard/image/text-to-image), [image edit](https://arena.ai/leaderboard/image/image-edit/single-image), [text-to-video](https://arena.ai/leaderboard/video/text-to-video), [image-to-video](https://arena.ai/leaderboard/video/image-to-video)
- Arena's full ranked tables, as republished by [The Known Good](https://theknowngood.com/arenas/image/) ([video](https://theknowngood.com/arenas/video/))

The choice is made offline from the catalog already in hand: no extra network call, no model
round-trip, and the same request always picks the same model. Under `auto` the host is told the
model is `auto`: `default_model()` returns `auto`, and `capabilities()` describes the union of
the route's candidates — editing and image-to-video included, the largest reference count, audio
if any candidate has it — so Hermes' tool schema can express a request any candidate could serve.
An explicit model id this route can run still wins over `auto`; a foreign id is ignored and does
not turn the router off.

```sh
hermes higgsfield auto explain image --reference --aspect 16:9
hermes higgsfield auto explain video --audio --duration 8 --quality high
```

`auto explain` prints the filter result, the order it walks and the pick with its reason, and
sends nothing; `--quality` defaults to the configured `auto_quality`. `status` shows `auto` as
`auto (picked per request)` plus a separate `pick (empty request): <id>` line, never as if a
model were pinned. Explicit ids keep exactly the behaviour they had before; `auto` is opt-in and
changes no default.

On the API route, Wan 3.0 is the one video model with an audio switch: `audio=True` or `False`
is sent as `generate_audio`. The other API video models have no switch in the catalog — some
produce sound by their own default, others are silent — so `video_model: auto` with audio picks
Wan 3.0 when it fits and refuses otherwise instead of pretending.

`auto` also skips models that failed live, and `auto explain` gives the reason. Right now that is `pixverse/v6/image-to-video` (see [Known limitations](design.md#known-limitations)). Pin it by id to use it anyway.
