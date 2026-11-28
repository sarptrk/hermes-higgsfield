"""Deterministic model routing behind ``image_model: auto`` / ``video_model: auto``.

``auto`` is an *entry beside* the explicit ids, never a silent default: it runs
only when a user sets it (or passes ``model="auto"``). This module answers one
question — *which catalog model fits this request?* — and nothing else. It does
no I/O, reads no settings and imports no provider, so the same arguments always
produce the same choice; ``hermes higgsfield auto explain`` and the providers
both call it, and a test can pin its output.

The rules are deliberately plain:

* **Drop first, never guess.** A model that fails a stated requirement is
  dropped with a reason naming the requirement, not silently skipped. A
  requirement left empty is not applied.
* **Order by a curated ladder.** :data:`IMAGE_LADDER` / :data:`VIDEO_LADDER` are
  one ordered list per kind, from the cheap/fast end to the best end, with each
  rung's price and speed in a comment. ``quality='standard'`` walks the ladder
  forward, ``quality='high'`` backward. Ties break on the model id, so dict
  order never leaks into the answer.
* **Caps drop, then keep walking.** A candidate whose price the active route's
  cap cannot stand behind is dropped with a reason, and the walk continues to the
  best model that fits under the cap. The pick's reason names the dropped models
  and their prices, so the choice is never a silent downgrade. Only when nothing
  fits is the answer a refusal, naming the model the walk would have picked and
  the cheapest alternative. On the CLI route an unknown price is dropped under a
  cap (the cap cannot be verified); on the API route the provider's live estimate
  has the final word (D-CAP-3/D-CAP-4).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .catalog import ASPECT_TO_RATIO, IMAGE, VIDEO, ModelSpec

#: The config value (and `model <kind> auto` argument) this module implements.
AUTO = "auto"

QUALITY_LEVELS = ("standard", "high")

#: One line per kind, shown beside ``auto`` in `hermes higgsfield models`.
AUTO_SUMMARY = {
    IMAGE: (
        "picks the cheapest image model that fits the request (references, aspect); "
        "see `hermes higgsfield auto explain image`"
    ),
    VIDEO: (
        "picks the cheapest video model that fits the request (references, audio, "
        "aspect, duration); see `hermes higgsfield auto explain video`"
    ),
}

# -- quality ladders --------------------------------------------------------
#
# Cheap/fast end first. Each rung notes what it buys: price (the catalog's own
# unit: plan credits on the CLI route, USD on the API route) and speed/quality.
# Every id in CLI_*_MODELS and API_*_MODELS appears exactly once; a test pins
# that, so a new catalog entry cannot be silently unranked. Ids the ladder does
# not know (a model discovered from the CLI list) rank after the ladder, in id
# order, and say so in the pick's reason.

IMAGE_LADDER: tuple[str, ...] = (
    # API $0.004, ~20-40s — the model the docs' quickstarts use
    "higgsfield-ai/soul/v2/standard",
    # CLI 0.12 credits, ~20-40s — cheapest CLI portrait, one source image
    "text2image_soul_v2",
    # API $0.015, ~5-20s — the fastest cheap tier
    "z-image/turbo",
    # API $0.035, ~10-30s — vector/brand illustration, 1k only
    "recraft/v4.1/text-to-image",
    # API $0.040, ~10-30s — Qwen text-to-image
    "alibaba/qwen-image-3/text-to-image",
    # API $0.060, ~10-30s — typography and posters
    "ideogram/v4.0",
    # API price not documented, ~? — instruction editing of 1-3 sources
    "alibaba/qwen-image-3/edit",
    # API $0.080 text / $0.070 edit — up to 10 reference images
    "xai/grok-imagine-image-2.0",
    # API $0.094, ~20-40s — Soul Standard
    "higgsfield-ai/soul/standard",
    # API $0.004, ~20-40s — cheapest still, but a fixed cinematic style
    "higgsfield-ai/soul/cinema",
    # CLI 0.25 credits, ~30-60s — best on-image text and infographics
    "gpt_image_2_5",
    # API $0.21, ~20-40s — Recraft's higher-detail 2k tier
    "recraft/v4.1/pro/text-to-image",
    # CLI 1 credit, ~15-30s — styled illustration
    "seedream_v4_5",
    # CLI 1 credit, ~15-40s — texture-heavy renders
    "flux_2",
    # CLI 1.5 credits, ~8-15s — fastest CLI iteration
    "nano_banana_flash",
    # CLI 2 credits, ~20-40s — photoreal and reference-guided editing
    "nano_banana_2",
)

VIDEO_LADDER: tuple[str, ...] = (
    # CLI 3 credits, ~1-3 min, 2-15s — cheapest CLI, start frame only, no audio
    "wan2_7",
    # API $0.0315/s (~$0.16 per 5 s), ~1-3 min — cheapest API, i2v only
    "kling-video/v2.5-turbo/standard/image-to-video",
    # CLI 4.5 credits, ~1-2 min, 3-15s — fast Kling, no audio
    "kling3_0_turbo",
    # API $0.0375-0.1500/s, ~2-5 min — Wan 3.0 with native audio, text-to-video
    "alibaba/wan-3.0/text-to-video",
    # API $0.0375-0.1500/s, ~2-5 min — Wan 3.0 on a still, source required
    "alibaba/wan-3.0/image-to-video",
    # API $0.0525/s (~$0.26 per 5 s), ~2-5 min — Kling quality tier, text-to-video
    "kling-video/v2.5-turbo/pro/text-to-video",
    # API $0.0525/s, ~2-5 min — Kling quality tier on a still, source required
    "kling-video/v2.5-turbo/pro/image-to-video",
    # CLI 6 credits, ~2-5 min — cinematic motion plus native sound
    "kling3_0",
    # CLI 6 credits, ~1-3 min — cheapest Veo tier, with audio
    "veo3_1_lite",
    # CLI 6 credits, ~1-3 min, 6 or 10 s — expressive character motion
    "minimax_hailuo",
    # API $0.28 per 6 s, ~1-3 min — Hailuo with the prompt optimizer
    "minimax/hailuo-2.3/standard/text-to-video",
    # API $0.28 per 6 s, ~1-3 min — Hailuo on a still, source required
    "minimax/hailuo-2.3/standard/image-to-video",
    # API $0.30 per 5 s, ~1-3 min — negative prompt and seed, text-to-video
    "pixverse/v6/text-to-video",
    # API $0.30 per 5 s, ~1-3 min — PixVerse on a still, source required
    "pixverse/v6/image-to-video",
    # API $0.0714/s (~$0.36 per 5 s), ~2-5 min — Kling 3.0 Standard, sound
    "kling-video/v3.0/std/text-to-video",
    # API $0.0714/s, ~2-5 min — Kling 3.0 Standard on a still, source required
    "kling-video/v3.0/std/image-to-video",
    # API $0.0750-0.1125/s, ~1-3 min — Wan 2.7, negative prompt and seed
    "wan/v2.7/text-to-video",
    # API $0.0750-0.1125/s, ~1-3 min — Wan 2.7 on a still, source required
    "wan/v2.7/image-to-video",
    # API $0.0804-0.8907/s, ~1-4 min — Seedance 2.0 with audio, text-to-video
    "bytedance/seedance-2.0/text-to-video",
    # API $0.0804-0.8907/s, ~1-4 min — Seedance 2.0 on a still, source required
    "bytedance/seedance-2.0/image-to-video",
    # API $0.0839-0.1049/s, ~1-3 min — fast Kling 3.0, no sound field
    "kling-video/v3.0-turbo/text-to-video",
    # API $0.0839-0.1049/s, ~1-3 min — fast Kling 3.0 on a still, source required
    "kling-video/v3.0-turbo/image-to-video",
    # API $0.0962/s (~$0.48 per 5 s), ~2-6 min — Kling's best 3.0 tier
    "kling-video/v3.0/pro/text-to-video",
    # API $0.0962/s, ~2-6 min — Kling's best 3.0 tier on a still, source required
    "kling-video/v3.0/pro/image-to-video",
    # API $0.54 per 6 s, ~1-3 min — LTX-2.5 Fast with audio, text-to-video
    "lightricks/ltx-2.5/text-to-video/fast",
    # API $0.54 per 6 s, ~1-3 min — LTX-2.5 Fast on a still, source required
    "lightricks/ltx-2.5/image-to-video/fast",
    # API $0.65 per 5 s, ~2-5 min — MiniMax H3, fixed 2K, text-to-video
    "minimax/h3/text-to-video",
    # API $0.65 per 5 s, ~2-5 min — MiniMax H3 on a still, source required
    "minimax/h3/image-to-video",
    # API $0.1177-0.6518/s, ~2-6 min — SOTA general video with native audio
    "bytedance/seedance-2.5/text-to-video",
    # API $0.1177-0.6518/s, ~2-6 min — Seedance 2.5 on a still, source required
    "bytedance/seedance-2.5/image-to-video",
    # CLI 16 credits, ~2-5 min — Google's flagship, 4/6/8 s only
    "veo3_1",
    # CLI 18 credits, ~1-3 min — multi-reference video with audio
    "seedance_2_0",
    # CLI 28 credits, ~1-3 min — SOTA general video (CLI README default)
    "seedance_2_5",
)

LADDERS: dict[str, tuple[str, ...]] = {IMAGE: IMAGE_LADDER, VIDEO: VIDEO_LADDER}

#: Models ``auto`` never picks, with the reason it shows. They stay on the ladder
#: and in the catalog, so pinning one by id still works.
AUTO_SKIP: dict[str, str] = {
    "pixverse/v6/image-to-video": (
        "failed live three times on Higgsfield's side (1 s and 5 s on 2026-11-27; "
        "5 s with generate_audio off on 2026-11-28); pin it by id to try it"
    ),
}


# -- prices -----------------------------------------------------------------

_CREDITS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*credits?\b")
#: ``$0.0839–$0.1049/s`` — the en dash is the catalog's, a hyphen is tolerated.
_USD_PER_S_RE = re.compile(r"\$(\d+(?:\.\d+)?)(?:\s*[–-]\s*\$(\d+(?:\.\d+)?))?\s*/\s*s\b")
#: ``$0.28 (6 s)`` — one documented clip price, not a rate.
_USD_CLIP_RE = re.compile(r"\$(\d+(?:\.\d+)?)(?:\s*[–-]\s*\$(\d+(?:\.\d+)?))?\s*\((\d+(?:\.\d+)?)\s*s\)")
_USD_RE = re.compile(r"\$(\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class Price:
    """What one call is documented to cost, in the catalog's own unit.

    ``value`` is the number a cap is checked against: the upper bound of a
    documented range, so a cap is never talked past by a range's cheap end.
    ``low`` is the range's lower bound (equal to ``value`` for a flat price);
    the API route uses it to drop only models whose *floor* is over the cap and
    leaves the rest to the live estimate. ``value is None`` means *not known
    for this exact request* (no price at all, or a clip price that only covers
    a different duration) — never zero.
    """

    value: float | None
    currency: str  # "credits", "usd", or "" when unknown
    text: str
    low: float | None = None

    @property
    def known(self) -> bool:
        return self.value is not None


def _money(value: float) -> str:
    """``$0.30``, ``$0.004``, ``$0.5245``: at least two decimals, never trailing zeros."""
    whole, _, fraction = f"{value:.4f}".partition(".")
    fraction = fraction.rstrip("0")
    return f"${whole}.{(fraction + '00')[:2] if len(fraction) < 2 else fraction}"


def _credits(value: float) -> str:
    return f"{value:g} credit{'s' if value != 1 else ''}"


def assumed_duration(spec: ModelSpec, duration_s: int | None = None) -> int | None:
    """The length a per-second price is estimated at when the caller gave none.

    The request wins; then the endpoint's documented default; then the shortest
    duration it lists, then its lower bound. No invented number, so a model
    whose length is entirely unknown is priced as unknown.
    """
    if duration_s:
        return int(duration_s)
    if spec.default_duration:
        return spec.default_duration
    if spec.durations:
        return min(spec.durations)
    return spec.min_duration or None


def price_of(spec: ModelSpec, duration_s: int | None = None) -> Price:
    """The catalog's documented price for ``spec`` at ``duration_s``.

    Parses the four shapes the catalog uses — ``6 credits``, ``$0.094``,
    ``$0.0525/s`` and ``$0.28 (6 s)`` — and keeps the rest as "not documented".
    A per-second rate is multiplied by the request's duration (or
    :func:`assumed_duration`); a clip price only answers for its own duration.
    """
    raw = (spec.price or "").strip()
    # A catalog entry may spell the absence out (`alibaba/qwen-image-3/edit` does
    # upstream). It is the same as no price at all, never a parsable one.
    if not raw or raw.casefold() == "not documented":
        return Price(None, "", "no documented price")

    credits = _CREDITS_RE.search(raw)
    if credits:
        value = float(credits.group(1))
        return Price(value, "credits", _credits(value), low=value)

    clip = _USD_CLIP_RE.search(raw)
    if clip:
        high = float(clip.group(2) or clip.group(1))
        clip_seconds = int(float(clip.group(3)))
        per_clip = f"{_money(high)} per {clip_seconds} s"
        if duration_s and int(duration_s) != clip_seconds:
            return Price(None, "usd", f"{per_clip} only; {int(duration_s)} s is not priced")
        return Price(high, "usd", per_clip, low=high)

    per_second = _USD_PER_S_RE.search(raw)
    if per_second:
        low = float(per_second.group(1))
        high = float(per_second.group(2) or per_second.group(1))
        seconds = assumed_duration(spec, duration_s)
        rate_text = raw[: per_second.end()].replace("/s", "").strip()
        if not seconds:
            return Price(None, "usd", f"{rate_text}/s; the duration is unknown, so the total is not")
        # A range shows both ends: the pick can be the cheapest at its cheap end
        # while the cap is checked against the dear end.
        total = (
            _money(high * seconds)
            if low == high
            else f"{_money(low * seconds)}-{_money(high * seconds)}"
        )
        return Price(
            high * seconds,
            "usd",
            f"{total} at {rate_text}/s for {int(seconds)} s",
            low=low * seconds,
        )

    amounts = [float(value) for value in _USD_RE.findall(raw)]
    if amounts:
        # ``$0.080 text / $0.070 edit``: the dearer of the documented modes is
        # what a cap has to cover.
        return Price(max(amounts), "usd", raw, low=min(amounts))

    return Price(None, "", f"no documented price ({raw})")


# -- requirements -----------------------------------------------------------


@dataclass(frozen=True)
class Requirements:
    """What the request needs. An empty field is not a requirement."""

    needs_reference: bool = False
    wants_audio: bool = False
    aspect: str = ""
    duration_s: int | None = None
    #: How many source images the call carries (``image_url`` included). 0
    #: applies no count requirement; a non-zero count drops a model that takes
    #: fewer, so the router never picks one the provider must then refuse.
    reference_count: int = 0

    def summary(self, kind: str) -> str:
        """One line for `auto explain`: the requirements actually applied."""
        if self.needs_reference:
            if self.reference_count > 1:
                parts = [f"{self.reference_count} source images"]
            else:
                parts = ["a source image"]
        else:
            parts = ["text-to-video" if kind == VIDEO else "text-to-image"]
        if kind == VIDEO:
            parts.append("audio" if self.wants_audio else "no audio")
        if self.aspect:
            parts.append(f"{self.aspect} framing")
        if kind == VIDEO and self.duration_s:
            parts.append(f"{int(self.duration_s)} s")
        return " · ".join(parts)


def coerce_requirements(value: Requirements | Mapping[str, Any] | None) -> Requirements:
    """Accept a :class:`Requirements` or a plain mapping of its fields."""
    if isinstance(value, Requirements):
        return value
    if not value:
        return Requirements()
    fields = {
        "needs_reference": bool(value.get("needs_reference", False)),
        "wants_audio": bool(value.get("wants_audio", False)),
        "aspect": str(value.get("aspect") or "").strip(),
    }
    duration = value.get("duration_s")
    fields["duration_s"] = int(duration) if duration else None
    count = value.get("reference_count")
    fields["reference_count"] = max(0, int(count)) if count else 0
    return Requirements(**fields)


# -- results ----------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """One catalog model, kept or dropped, with its ladder position and price."""

    model_id: str
    rank: int
    price: str = ""
    dropped: str = ""

    @property
    def kept(self) -> bool:
        return not self.dropped


@dataclass(frozen=True)
class Choice:
    """The pick, or a refusal. ``model_id`` is ``""`` whenever ``refused`` is set."""

    model_id: str
    reason: str
    candidates: tuple[Candidate, ...]
    refused: str = ""
    #: ``invalid_input`` (nothing qualifies) or ``cost_limit`` (a cap refused).
    refused_kind: str = ""


# -- filtering --------------------------------------------------------------


def _aspect_wanted(spec: ModelSpec, value: str) -> str:
    """The ratio ``value`` means for ``spec`` (Hermes' abstract ratios included)."""
    raw = (value or "").strip()
    return ASPECT_TO_RATIO.get(raw.lower(), raw)


def _drop_reason(spec: ModelSpec, kind: str, req: Requirements) -> str:
    """Why ``spec`` cannot honour ``req``; ``""`` when it can. One named reason."""
    if spec.kind != kind:
        return f"it is a {spec.kind} model, not {kind}"
    if spec.id in AUTO_SKIP:
        return AUTO_SKIP[spec.id]

    takes_images = "image" in spec.modalities
    if req.needs_reference and not takes_images:
        return "text-to-image only: it takes no source image"
    if not req.needs_reference and "text" not in spec.modalities:
        # The inverse must hold too: a pick that needs a source image would be
        # refused later by the provider, so it is dropped here with the reason.
        return "it needs a source image (image editing / image-to-video only)"

    if req.needs_reference and req.reference_count > spec.max_sources:
        limit = spec.max_sources
        return (
            f"takes at most {limit} source image{'s' if limit != 1 else ''}; "
            f"{req.reference_count} were given"
        )

    if kind == VIDEO and req.wants_audio and not spec.supports_audio:
        return "no audio switch: the video would be silent"

    if req.aspect:
        wanted = _aspect_wanted(spec, req.aspect)
        if not spec.aspect_ratios:
            # An image-to-video endpoint takes its framing from the source image
            # and documents no aspect_ratio field; that is not a mismatch.
            if not req.needs_reference:
                return "no aspect_ratio field: the framing comes from the source image"
        elif wanted not in spec.aspect_ratios:
            return f"no {wanted} framing; it offers {', '.join(spec.aspect_ratios)}"

    if kind == VIDEO and req.duration_s:
        seconds = int(req.duration_s)
        if spec.durations:
            if seconds not in spec.durations:
                listed = ", ".join(f"{value} s" for value in spec.durations)
                return f"does not run {seconds} s; it offers {listed}"
        elif spec.min_duration or spec.max_duration:
            if seconds < spec.min_duration or seconds > spec.max_duration:
                return f"runs {spec.min_duration}-{spec.max_duration} s, not {seconds} s"
    return ""


def _nothing_qualifies(
    kind: str, req: Requirements, total: int, max_sources: int | None = None
) -> str:
    if (
        req.needs_reference
        and req.reference_count
        and max_sources is not None
        and req.reference_count > max_sources
    ):
        return (
            f"No {kind} model on this route takes {req.reference_count} source images; "
            f"the limit is {max_sources}. Nothing was sent: drop some images or pick "
            "another model."
        )
    wanted: list[str] = []
    if req.needs_reference:
        wanted.append("a source image")
    if kind == VIDEO and req.wants_audio:
        wanted.append("audio")
    if req.aspect:
        wanted.append(f"{req.aspect} framing")
    if kind == VIDEO and req.duration_s:
        wanted.append(f"{int(req.duration_s)} s")
    needs = f" with {', '.join(wanted)}" if wanted else ""
    return (
        f"No {kind} model on this route fits the request{needs} "
        f"(all {total} were dropped for the reasons listed)."
    )


def _cheapest_alternative(
    pick: str, price: Price, cap_name: str, cap: float, kept: list[ModelSpec], req: Requirements
) -> str:
    """The sentence naming the cheapest other qualifying model and its price."""
    priced: list[tuple[float, str, Price]] = []
    for spec in kept:
        if spec.id == pick:
            continue
        other = price_of(spec, req.duration_s)
        if other.currency == price.currency and other.value is not None:
            priced.append((other.value, spec.id, other))
    if not priced:
        return "no other qualifying model has a documented price"
    value, model_id, other = min(priced, key=lambda row: (row[0], row[1]))
    sentence = f"the cheapest qualifying alternative is {model_id} at {other.text}"
    if value > cap:
        sentence += f", which also exceeds {cap_name} {cap:g}"
    return sentence


def _inferred_route(specs: list[ModelSpec]) -> str:
    """``cli``/``api`` from the catalog's own price unit; ``""`` when it has none."""
    currencies = {price_of(spec).currency for spec in specs}
    if "credits" in currencies:
        return "cli"
    if "usd" in currencies:
        return "api"
    return ""


def _walking_order(
    specs: list[ModelSpec],
    req: Requirements,
    rank_of: Mapping[str, int],
    ladder_len: int,
    quality: str,
) -> list[ModelSpec]:
    """The pick order: cheapest documented price for ``standard``, ladder end for ``high``.

    ``standard`` walks by the same price basis the cap check uses (D-CAP-5), so
    a range is ranked by its cheap end; an unknown price sorts last. ``high``
    walks the curated ladder backward, then the unranked ids.
    """
    if quality == "standard":
        def key(spec: ModelSpec) -> tuple[float, int, str]:
            price = price_of(spec, req.duration_s)
            basis = price.low if price.low is not None else (
                price.value if price.value is not None else float("inf")
            )
            return (basis, rank_of.get(spec.id, ladder_len), spec.id)

        return sorted(specs, key=key)
    ranked = [spec for spec in specs if spec.id in rank_of]
    unranked = [spec for spec in specs if spec.id not in rank_of]
    return list(reversed(ranked)) + unranked


def _cap_drop_reason(
    spec: ModelSpec, req: Requirements, route: str, cap_name: str, cap: float
) -> str:
    """Why ``spec`` cannot be stood behind under the route's cap (``""`` when it can).

    D-CAP-3 (CLI): a known credit price above ``max_credits``, or an unknown
    price, is dropped. D-CAP-4 (API): only a known USD floor above
    ``max_cost_usd`` is dropped; unknown and range-spanning prices stay for the
    provider's live ``/estimate`` guard. A cap in the other currency is ignored.
    """
    if not cap_name:
        return ""
    price = price_of(spec, req.duration_s)
    if route == "cli" or (not route and cap_name == "max_credits"):
        if not price.known or price.currency != "credits":
            return (
                f"its price is not documented in credits for this request "
                f"({price.text}), so {cap_name} {cap:g} cannot be verified"
            )
        if price.value > cap:
            return f"costs {price.text}, over {cap_name} {cap:g}"
        return ""
    if price.currency == "usd" and price.known and price.low is not None:
        if price.low > cap:
            return (
                f"its lowest documented price {_money(price.low)} is over "
                f"{cap_name} {cap:g}"
            )
        return ""
    if not price.known and route != "api":
        return (
            f"its price is not documented for this request ({price.text}), "
            f"so {cap_name} {cap:g} cannot be verified"
        )
    return ""


def _cap_label(cap_name: str, cap: float) -> str:
    """The cap in the route's own unit: ``$0.10`` or ``0.58-credit``."""
    if cap_name == "max_cost_usd":
        return _money(cap)
    return f"{cap:g}-credit"


def _skipped_sentence(
    cap_reasons: Mapping[str, str],
    kept: list[ModelSpec],
    req: Requirements,
    rank_of: Mapping[str, int],
    ladder_len: int,
    quality: str,
    cap_name: str,
    cap: float,
) -> str:
    """Name every model the cap ruled out, with its price (M1).

    A downgrade the user cannot see is the failure mode a cap must not have: the
    pick's reason says which models were skipped and what they cost.
    """
    if not cap_reasons:
        return ""
    order = _walking_order(
        [spec for spec in kept if spec.id in cap_reasons], req, rank_of, ladder_len, quality
    )
    named = ", ".join(
        f"{spec.id} ({price_of(spec, req.duration_s).text})" for spec in order
    )
    return f"; skipped over your {_cap_label(cap_name, cap)} cap: {named}"


def choose(
    kind: str,
    requirements: Requirements | Mapping[str, Any] | None,
    candidates: Mapping[str, ModelSpec] | Iterable[ModelSpec],
    cap_credits: float | None = None,
    cap_usd: float | None = None,
    quality: str = "standard",
    route: str = "",
) -> Choice:
    """Pick one model, or refuse with a reason. Deterministic in every argument.

    ``candidates`` is the active route's catalog (``{id: ModelSpec}``); its dict
    order is never used. ``cap_credits`` / ``cap_usd`` are the plugin's spending
    caps (``0``/``None`` mean off) and only the active route's cap applies
    (``route``: ``"cli"`` → ``max_credits``, ``"api"`` → ``max_cost_usd``; when
    it is empty the catalog's price unit decides).
    """
    if kind not in LADDERS:
        raise ValueError(f"unknown kind {kind!r}; expected 'image' or 'video'")
    if quality not in QUALITY_LEVELS:
        raise ValueError(f"unknown quality {quality!r}; expected one of {QUALITY_LEVELS}")
    req = coerce_requirements(requirements)
    ladder = LADDERS[kind]
    rank_of = {model_id: index for index, model_id in enumerate(ladder)}
    specs = list(candidates.values()) if isinstance(candidates, Mapping) else list(candidates)
    # Ladder position first, id second: the answer never depends on dict order.
    ordered = sorted(specs, key=lambda spec: (rank_of.get(spec.id, len(ladder)), spec.id))

    rows: list[Candidate] = []
    kept: list[ModelSpec] = []
    for spec in ordered:
        rank = rank_of.get(spec.id, len(ladder))
        price = price_of(spec, req.duration_s)
        why = _drop_reason(spec, kind, req)
        rows.append(
            Candidate(
                model_id=spec.id,
                rank=rank,
                price=price.text if why == "" else "",
                dropped=why,
            )
        )
        if not why:
            kept.append(spec)

    if not kept:
        limit = max((spec.max_sources for spec in specs), default=0)
        reason = _nothing_qualifies(kind, req, len(ordered), limit)
        return Choice("", reason, tuple(rows), refused=reason, refused_kind="invalid_input")

    # D-CAP-1: only the active route's cap applies. Direct callers that name no
    # route get it inferred from the catalog's own currency.
    route = (route or _inferred_route(specs)).lower()
    cap_name, cap = "", 0.0
    if route == "cli" and cap_credits:
        cap_name, cap = "max_credits", float(cap_credits)
    elif route == "api" and cap_usd:
        cap_name, cap = "max_cost_usd", float(cap_usd)
    elif not route and (cap_usd or cap_credits):
        cap_name = "max_cost_usd" if cap_usd else "max_credits"
        cap = float(cap_usd or cap_credits or 0.0)

    # D-CAP-3 / D-CAP-4: a candidate the cap cannot stand behind is dropped
    # with its reason; the walk then continues over what remains. The CLI route
    # drops an unknown credit price too; the API route keeps unknown and
    # range-spanning prices for the provider's live /estimate guard.
    cap_reasons = {
        spec.id: why
        for spec in kept
        if (why := _cap_drop_reason(spec, req, route, cap_name, cap))
    }
    if cap_reasons:
        rows = [
            Candidate(row.model_id, row.rank, "", cap_reasons[row.model_id])
            if row.model_id in cap_reasons
            else row
            for row in rows
        ]
    affordable = [spec for spec in kept if spec.id not in cap_reasons]
    word = "cheapest" if quality == "standard" else "best"

    if not affordable:
        # Every qualifying model is over the cap (or unpriced on the CLI):
        # refuse, naming the model the walk would have picked and the cap.
        pick = _walking_order(kept, req, rank_of, len(ladder), quality)[0]
        price = price_of(pick, req.duration_s)
        wanted_currency = "usd" if cap_name == "max_cost_usd" else "credits"
        if price.known and price.currency == wanted_currency:
            alternative = _cheapest_alternative(pick.id, price, cap_name, cap, kept, req)
            refused = (
                f"{pick.id} costs {price.text}, over {cap_name} {cap:g}; {alternative}. "
                "Nothing was sent: raise the cap or pin a model."
            )
        else:
            refused = (
                f"{pick.id} is the {word} qualifying model, but its price for this "
                f"request is not documented ({price.text}), so {cap_name} {cap:g} "
                "cannot be verified; nothing was sent. Pin an explicit model to override."
            )
        return Choice("", refused, tuple(rows), refused=refused, refused_kind="cost_limit")

    pick = _walking_order(affordable, req, rank_of, len(ladder), quality)[0]
    price = price_of(pick, req.duration_s)
    unranked = "" if pick.id in rank_of else " (not on the quality ladder)"
    reason = (
        f"{pick.id} is the {word} of {len(affordable)} qualifying {kind} model"
        f"{'s' if len(affordable) != 1 else ''}{unranked} ({price.text})"
    )
    skipped = _skipped_sentence(
        cap_reasons, kept, req, rank_of, len(ladder), quality, cap_name, cap
    )

    if price.value is None:
        if cap_name:
            # API route (D-CAP-4): the provider's live estimate decides.
            reason += (
                f"; its price is unknown, so the live estimate checks it against "
                f"{cap_name} {cap:g}"
            )
        else:
            # No cap to check: keep the pick, but say plainly that its price is unknown.
            reason += "; its price is unknown, so the total is not"
        return Choice(pick.id, reason + skipped, tuple(rows))

    if cap_name and price.currency == ("usd" if cap_name == "max_cost_usd" else "credits"):
        if price.value is not None and price.value > cap and price.low is not None:
            # Only an API range-spanning price can get here: its floor fits,
            # its ceiling does not, and /estimate has the final word.
            reason += (
                f"; its lowest documented price {_money(price.low)} is under "
                f"{cap_name} {cap:g}, so the live estimate decides"
            )
        else:
            reason += f", under {cap_name} {cap:g}"
    return Choice(pick.id, reason + skipped, tuple(rows))
