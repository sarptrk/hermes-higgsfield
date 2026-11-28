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
2. **Order by price, or by the ladder.** `auto_quality: standard` (the default) picks the
   cheapest qualifying model on the same price basis the cap check uses: the price for the
   requested duration when it is known, else the model's documented default, else its shortest
   listed duration, else its lower bound; an undocumented price ranks last, and the curated
   ladder only breaks ties. For a price *range* that basis is the range's floor — its
   lowest-resolution rate — while the payload goes out at the model's default resolution, so a
   range-priced model can cost more than its rank suggests (Wan 3.0 ranks at its 480p rate but is
   sent at 720p); with a cap, the live estimate still decides what is submitted. `high` walks the
   curated ladder in `auto.py` from the best end down, one price-and-speed comment per rung. A
   discovered (unverified) id never outranks a curated rung.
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
