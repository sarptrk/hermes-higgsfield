"""Model catalogs for the two Higgsfield routes.

The routes do not share model ids. The official CLI takes a ``job_set_type``
(``gpt_image_2_5``, ``kling3_0``); the Cloud API takes a model path
(``kling-video/v2.5-turbo/pro/text-to-video``). A model id is therefore only
valid inside the route it came from, and every lookup here is route-scoped.

CLI ids and their flags come from the CLI's ``MODELS.md`` (generated from
``higgsfield model list``) and README, checked against ``higgsfield model get
<id> --json`` (recorded in ``tests/fixtures/cli_models/``, CLI 1.2.2, 2026-11-27).
Duration bounds the schema does not list (it says only ``integer``) were probed
with ``generate cost`` on the same day. API paths and payload fields come from
``https://docs.higgsfield.ai/docs/openapi.json`` and the per-model pages under
``https://docs.higgsfield.ai/docs/models/`` (``llms-full.txt`` has them all); the
console holds the full catalog, so API coverage is deliberately small and marked
``verify_live`` where the docs disagree with each other or the model may not be
enabled for every account.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Hermes' three abstract image ratios. Anything else the tool sends is treated
# as an explicit ratio and kept when the model documents it.
ASPECT_TO_RATIO = {"landscape": "16:9", "square": "1:1", "portrait": "9:16"}

IMAGE = "image"
VIDEO = "video"


@dataclass
class ModelSpec:
    """One selectable model: what it accepts and what to do with the inputs."""

    id: str
    display: str
    kind: str
    aspect_ratios: tuple[str, ...] = ()
    modalities: tuple[str, ...] = ("text",)
    max_reference_images: int = 0
    resolutions: tuple[str, ...] = ()
    default_resolution: str = ""
    durations: tuple[int, ...] = ()
    min_duration: int = 0
    max_duration: int = 0
    #: API video only: the endpoint's documented default duration. It is sent when
    #: the caller gives none (LTX 2.5 marks ``duration`` required), and it lets the
    #: per-second price check fall back to the documented default.
    default_duration: int = 0
    supports_audio: bool = False
    supports_negative_prompt: bool = False
    supports_seed: bool = False
    params: dict[str, Any] = field(default_factory=dict)
    #: CLI route only: params that replace ``params`` entries when the call
    #: carries source images (Seedance 2.5 needs ``mode: omni_reference`` for any
    #: reference media; its default ``t2v`` refuses them).
    reference_params: dict[str, Any] = field(default_factory=dict)
    speed: str = ""
    strengths: str = ""
    #: What one call costs, as documented: plan credits on the CLI route, the live
    #: USD estimate on the API route. Empty when no price was recorded; never guessed.
    price: str = ""
    verify_live: bool = False
    #: API route only: the request field that carries source images, and whether it
    #: takes one URL (``image_url``) or an ordered list (``image_urls``).
    reference_key: str = "image_url"
    reference_list: bool = False

    @property
    def max_sources(self) -> int:
        """Total source images one call may carry: ``image_url`` + references.

        ``max_reference_images`` in this catalog is the endpoint's own cap on
        all inputs, as the CLI help and the API docs state it.
        """
        if "image" not in self.modalities:
            return 0
        return max(1, self.max_reference_images)

    @property
    def extra_references(self) -> int:
        """What Hermes calls ``max_reference_images``: references on top of ``image_url``.

        The host's tool schemas offer ``image_url`` plus up to this many
        ``reference_image_urls`` (``image_generation_tool`` / ``video_generation_tool``).
        """
        return max(0, self.max_sources - 1)

    def source_count_problem(self, count: int) -> str:
        """Why ``count`` source images are too many for this model (``""`` when fine)."""
        limit = self.max_sources
        if count <= limit or limit == 0:
            return ""
        extra = limit - 1
        shape = (
            "image_url only, no reference_image_urls"
            if extra == 0
            else f"image_url plus up to {extra} reference_image_urls"
        )
        return (
            f"{self.id} takes at most {limit} source image"
            f"{'s' if limit != 1 else ''} ({shape}); {count} were given. "
            "Nothing was sent: drop some images or pick a model that takes more."
        )

    def row(self) -> dict[str, Any]:
        """Picker row. Keys mirror what the in-tree providers publish."""
        row: dict[str, Any] = {"id": self.id, "display": self.display}
        if self.speed:
            row["speed"] = self.speed
        if self.strengths:
            row["strengths"] = self.strengths
        if self.price:
            row["price"] = self.price
        if self.modalities:
            row["modalities"] = list(self.modalities)
        return row

    def pick_aspect(self, value: str | None) -> str:
        """Map Hermes' abstract ratios (or a raw ratio) onto this model's enum."""
        raw = (value or "").strip()
        wanted = ASPECT_TO_RATIO.get(raw.lower(), raw) or "16:9"
        if not self.aspect_ratios:
            return wanted
        if wanted in self.aspect_ratios:
            return wanted
        # Landscape-family fallback, then whatever the model prefers first.
        for candidate in (ASPECT_TO_RATIO["landscape"], ASPECT_TO_RATIO["square"]):
            if candidate in self.aspect_ratios:
                return candidate
        return self.aspect_ratios[0]

    def clamp_duration(self, value: int | None) -> int | None:
        """Snap a requested duration to the model's enum or its documented bounds.

        ``None`` means "the caller did not choose": it stays ``None`` unless the
        endpoint documents a default that must be sent (``default_duration``,
        LTX 2.5's required ``duration``), in which case that default is used.
        """
        if value is None:
            return self.default_duration or None
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return None
        if self.durations:
            return min(self.durations, key=lambda d: (abs(d - seconds), d))
        if self.min_duration and self.max_duration:
            return max(self.min_duration, min(self.max_duration, seconds))
        return seconds

    def pick_resolution(self, value: str | None) -> str | None:
        """Map a requested resolution onto the model's enum, case-insensitively.

        Hermes' image tool sends ``1K`` / ``2K``: an exact (case-insensitive) or
        same-digits match wins, anything else falls back to the model's default,
        and a model without resolutions gets ``None`` (nothing sent; the service
        decides). The image provider advertises the control only for models
        that list ``1k`` or ``2k`` (see ``providers._takes_hermes_resolution``).
        """
        raw = (value or "").strip()
        if not self.resolutions:
            return None
        if not raw:
            return self.default_resolution or None
        lowered = raw.lower()
        for allowed in self.resolutions:
            if allowed.lower() == lowered:
                return allowed
        # "2K" vs "2k", "1080p" vs "1080": compare the digits and unit.
        digits = "".join(ch for ch in lowered if ch.isdigit())
        for allowed in self.resolutions:
            allowed_digits = "".join(ch for ch in allowed.lower() if ch.isdigit())
            if digits and digits == allowed_digits:
                return allowed
        return self.default_resolution or None


# --- CLI route (higgsfield job_set_type) ------------------------------------

_CLI_IMAGE_ASPECTS = (
    "1:1", "3:2", "2:3", "4:3", "3:4", "4:5", "5:4", "9:16", "16:9", "21:9",
)

CLI_IMAGE_MODELS: dict[str, ModelSpec] = {
    "gpt_image_2_5": ModelSpec(
        id="gpt_image_2_5", display="GPT Image 2.5", kind=IMAGE,
        aspect_ratios=("auto",) + _CLI_IMAGE_ASPECTS + ("27:16", "16:27", "9:8", "8:9"),
        modalities=("text", "image"), max_reference_images=16,
        resolutions=("1k", "2k", "4k"), default_resolution="1k",
        params={"quality": "low", "variant": "flare"},
        speed="~30-60s", strengths="Recommended default: design, infographics and on-image text.",
        price="0.25 credits",
    ),
    "nano_banana_2": ModelSpec(
        id="nano_banana_2", display="Nano Banana Pro", kind=IMAGE,
        aspect_ratios=_CLI_IMAGE_ASPECTS, modalities=("text", "image"),
        max_reference_images=14, resolutions=("1k", "2k", "4k"), default_resolution="2k",
        speed="~20-40s", strengths="Photoreal and reference-guided editing.",
        price="2 credits",
    ),
    "nano_banana_flash": ModelSpec(
        id="nano_banana_flash", display="Nano Banana 2", kind=IMAGE,
        aspect_ratios=_CLI_IMAGE_ASPECTS, modalities=("text", "image"),
        max_reference_images=8, resolutions=("1k", "2k", "4k"), default_resolution="1k",
        speed="~8-15s", strengths="Fast iteration.",
        price="1.5 credits",
    ),
    "seedream_v4_5": ModelSpec(
        id="seedream_v4_5", display="Seedream 4.5", kind=IMAGE,
        aspect_ratios=("1:1", "4:3", "16:9", "3:2", "21:9", "3:4", "9:16", "2:3"),
        modalities=("text", "image"), max_reference_images=14,
        params={"quality": "basic"}, speed="~15-30s",
        strengths="Styled illustration and posters.", price="1 credit",
    ),
    "text2image_soul_v2": ModelSpec(
        id="text2image_soul_v2", display="Higgsfield Soul V2", kind=IMAGE,
        aspect_ratios=("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3"),
        # No ``resolution`` param: the size is ``quality`` (1.5k/2k, default 2k),
        # which has no 1K, so Hermes' 1K/2K control is not offered.
        modalities=("text", "image"), max_reference_images=1,
        speed="~20-40s", strengths="Higgsfield's own character/portrait model.",
        price="0.12 credits",
    ),
    "flux_2": ModelSpec(
        id="flux_2", display="FLUX.2", kind=IMAGE,
        aspect_ratios=("1:1", "4:3", "3:4", "16:9", "9:16"),
        modalities=("text", "image"), max_reference_images=8,
        resolutions=("1k", "2k"), default_resolution="1k",
        params={"variant": "pro"}, speed="~15-40s",
        strengths="Typography-light, texture-heavy renders.", price="1 credit",
    ),
}

_CLI_VIDEO_ASPECTS = ("16:9", "9:16", "1:1")

CLI_VIDEO_MODELS: dict[str, ModelSpec] = {
    "seedance_2_5": ModelSpec(
        id="seedance_2_5", display="Seedance 2.5", kind=VIDEO,
        aspect_ratios=("auto", "16:9", "9:16", "4:3", "3:4", "1:1", "21:9"),
        modalities=("text", "image"), max_reference_images=9,
        resolutions=("480p", "720p", "1080p"), default_resolution="1080p",
        min_duration=4, max_duration=30, supports_audio=True,
        params={"mode": "t2v", "bitrate_mode": "high"},
        reference_params={"mode": "omni_reference"}, speed="~1-3 min",
        strengths="SOTA general video (CLI README default).", verify_live=True,
        price="28 credits",
    ),
    "kling3_0": ModelSpec(
        id="kling3_0", display="Kling v3.0", kind=VIDEO,
        aspect_ratios=_CLI_VIDEO_ASPECTS, modalities=("text", "image"),
        max_reference_images=1, min_duration=3, max_duration=15, supports_audio=True,
        params={"mode": "std", "sound": "on"}, speed="~2-5 min",
        strengths="Cinematic motion, native sound, start image.",
        price="6 credits",
    ),
    "kling3_0_turbo": ModelSpec(
        id="kling3_0_turbo", display="Kling 3.0 Turbo", kind=VIDEO,
        aspect_ratios=_CLI_VIDEO_ASPECTS, modalities=("text", "image"),
        max_reference_images=1, min_duration=3, max_duration=15,
        resolutions=("720p", "1080p"),
        default_resolution="720p", speed="~1-2 min", strengths="Fast Kling.",
        price="4.5 credits",
    ),
    "veo3_1": ModelSpec(
        id="veo3_1", display="Google Veo 3.1", kind=VIDEO,
        aspect_ratios=("16:9", "9:16"), modalities=("text", "image"),
        # No audio switch in its schema (no sound/generate_audio): none is sent.
        max_reference_images=1, durations=(4, 6, 8),
        params={"quality": "basic", "variant": "veo-3-1-fast"}, speed="~2-5 min",
        strengths="Google's flagship video model.",
        price="16 credits",
    ),
    "veo3_1_lite": ModelSpec(
        id="veo3_1_lite", display="Google Veo 3.1 Lite", kind=VIDEO,
        aspect_ratios=("auto", "16:9", "9:16"), modalities=("text", "image"),
        max_reference_images=1, durations=(4, 6, 8), supports_audio=True,
        params={"generate_audio": False}, speed="~1-3 min", strengths="Cheapest Veo tier.",
        price="6 credits",
    ),
    # No aspect_ratio param. Its resolution is a *string* enum of digits
    # ("512", "768", "1080") and the CLI parses a numeric-looking flag value as
    # a number ("should be string, got number"), so it cannot be sent at all:
    # the CLI default (768) applies and no resolution is advertised.
    "minimax_hailuo": ModelSpec(
        id="minimax_hailuo", display="Minimax Hailuo", kind=VIDEO,
        modalities=("text", "image"), max_reference_images=1, durations=(6, 10),
        params={"variant": "minimax-2.3"}, speed="~1-3 min",
        strengths="Expressive character motion.", price="6 credits",
    ),
    "seedance_2_0": ModelSpec(
        id="seedance_2_0", display="Seedance 2.0", kind=VIDEO,
        aspect_ratios=("auto", "16:9", "9:16", "4:3", "3:4", "1:1", "21:9"),
        modalities=("text", "image"), max_reference_images=9,
        resolutions=("480p", "720p", "1080p", "4k"), default_resolution="720p",
        min_duration=4, max_duration=15, supports_audio=True,
        # Its ``mode`` is the speed tier (std|fast) and takes references in
        # either; unlike Seedance 2.5 there is no t2v/omni_reference switch.
        params={"mode": "std", "generate_audio": True}, speed="~1-3 min",
        strengths="Multi-reference video with audio.",
        price="18 credits",
    ),
    "wan2_7": ModelSpec(
        id="wan2_7", display="Wan 2.7", kind=VIDEO,
        aspect_ratios=("16:9", "9:16", "1:1", "4:3", "3:4"),
        modalities=("text", "image"), max_reference_images=1,
        resolutions=("720p", "1080p"), default_resolution="720p",
        min_duration=2, max_duration=15, speed="~1-3 min",
        strengths="Alibaba's open family; start frame only (no end frame via the plugin).",
        price="3 credits",
    ),
}

# --- API route (model path) -------------------------------------------------
#
# Every entry below is checked against the per-model page on docs.higgsfield.ai
# (not only the openapi, which lists nine paths). An empty ``aspect_ratios`` or
# ``resolutions`` means the endpoint has no such field and the plugin must not
# send it.

# Soul: the model pages list these seven ratios and the 720p/1080p tiers for both
# ``soul/standard`` and ``soul/v2/standard``. The published openapi.json instead
# lists 2K/4K and three more ratios for ``soul/standard``; only the ratios common to
# both are offered, and resolution is not sent for ``soul/standard`` at all.
_SOUL_ASPECTS = ("1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16")
_GROK_IMAGE_ASPECTS = (
    "auto", "1:1", "1:2", "2:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16",
)
_QWEN_IMAGE_ASPECTS = (
    "1:1", "2:3", "3:2", "3:4", "4:3", "7:9", "9:7", "9:16", "16:9", "21:9",
)
#: Recraft V4.1: both tiers list the same fourteen ratios, in this order.
_RECRAFT_ASPECTS = (
    "1:1", "2:1", "1:2", "3:2", "2:3", "4:3", "3:4", "5:4", "4:5",
    "6:10", "14:10", "10:14", "16:9", "9:16",
)
#: Ideogram 4.0's full enum, including the tall poster ratios.
_IDEOGRAM_ASPECTS = (
    "1:1", "1:2", "2:1", "2:3", "3:2", "4:5", "5:4", "9:16", "16:9", "5:8",
    "8:5", "3:4", "4:3", "9:22", "22:9", "9:23", "23:9", "3:8", "8:3",
    "5:12", "12:5", "1:3", "3:1",
)

API_IMAGE_MODELS: dict[str, ModelSpec] = {
    "higgsfield-ai/soul/v2/standard": ModelSpec(
        id="higgsfield-ai/soul/v2/standard", display="Soul V2 Standard", kind=IMAGE,
        aspect_ratios=_SOUL_ASPECTS, modalities=("text",),
        resolutions=("720p", "1080p"),
        speed="~20-40s", strengths="Soul V2: the model the docs' quickstarts use.",
        price="$0.004",
    ),
    "higgsfield-ai/soul/standard": ModelSpec(
        id="higgsfield-ai/soul/standard", display="Soul Standard", kind=IMAGE,
        aspect_ratios=_SOUL_ASPECTS, modalities=("text",),
        speed="~20-40s", strengths="Higgsfield's own portrait/character model.",
        price="$0.094",
        verify_live=True,  # model page and openapi disagree on resolution/batch fields
    ),
    "xai/grok-imagine-image-2.0": ModelSpec(
        id="xai/grok-imagine-image-2.0", display="Grok Imagine Image 2.0", kind=IMAGE,
        aspect_ratios=_GROK_IMAGE_ASPECTS, modalities=("text", "image"),
        max_reference_images=10, resolutions=("1k", "2k"),
        reference_key="image_urls", reference_list=True,
        strengths="Text-to-image and editing with up to 10 reference images.",
        price="$0.080 text / $0.070 edit",
        verify_live=True,  # docs: model availability depends on the account
    ),
    "alibaba/qwen-image-3/edit": ModelSpec(
        id="alibaba/qwen-image-3/edit", display="Qwen Image 3 (edit)", kind=IMAGE,
        aspect_ratios=_QWEN_IMAGE_ASPECTS, modalities=("image",),
        max_reference_images=3, resolutions=("1k", "2k"),
        supports_negative_prompt=True, supports_seed=True,
        reference_key="image_urls", reference_list=True,
        strengths="Instruction-based editing of 1-3 source images (source required).",
        price="not documented",  # docs/models.md has no price for this path
        verify_live=True,  # docs: model availability depends on the account
    ),
    "alibaba/qwen-image-3/text-to-image": ModelSpec(
        id="alibaba/qwen-image-3/text-to-image", display="Qwen Image 3 (t2i)",
        kind=IMAGE, aspect_ratios=_QWEN_IMAGE_ASPECTS, modalities=("text",),
        resolutions=("1k", "2k"), default_resolution="1k",
        supports_negative_prompt=True, supports_seed=True,
        speed="~10-30s",
        strengths="Alibaba's Qwen text-to-image; prompt enhancement on by default.",
        price="$0.040",
    ),
    "recraft/v4.1/text-to-image": ModelSpec(
        id="recraft/v4.1/text-to-image", display="Recraft V4.1 (t2i)", kind=IMAGE,
        aspect_ratios=_RECRAFT_ASPECTS, modalities=("text",),
        resolutions=("1k",), default_resolution="1k",
        speed="~10-30s",
        strengths="Vector-minded design and brand illustration; 1k only.",
        price="$0.035",
    ),
    "recraft/v4.1/pro/text-to-image": ModelSpec(
        id="recraft/v4.1/pro/text-to-image", display="Recraft V4.1 Pro (t2i)",
        kind=IMAGE, aspect_ratios=_RECRAFT_ASPECTS, modalities=("text",),
        resolutions=("2k",), default_resolution="2k",
        speed="~20-40s",
        strengths="Recraft's higher-detail tier; 2k only.",
        price="$0.21",
    ),
    "ideogram/v4.0": ModelSpec(
        id="ideogram/v4.0", display="Ideogram 4.0", kind=IMAGE,
        aspect_ratios=_IDEOGRAM_ASPECTS, modalities=("text",),
        speed="~10-30s",
        strengths="Typography-heavy posters and logos; text-to-image only here.",
        price="$0.060",
    ),
    "z-image/turbo": ModelSpec(
        id="z-image/turbo", display="Z-Image Turbo", kind=IMAGE,
        aspect_ratios=_QWEN_IMAGE_ASPECTS, modalities=("text",),
        resolutions=("1k", "2k"), default_resolution="1k",
        supports_seed=True, speed="~5-20s",
        strengths="Cheapest fast image tier.", price="$0.015",
    ),
    "higgsfield-ai/soul/cinema": ModelSpec(
        id="higgsfield-ai/soul/cinema", display="SOUL Cinema", kind=IMAGE,
        aspect_ratios=_SOUL_ASPECTS, modalities=("text",),
        resolutions=("720p", "1080p"), default_resolution="720p",
        supports_seed=True, speed="~20-40s",
        strengths="Higgsfield's fixed cinematic style; batch_size 1 or 4.",
        price="$0.004",
        verify_live=True,  # docs: may be absent from model discovery
    ),
}

# Kling 2.5 Turbo and Hailuo 2.3 Standard: the pages state "does not expose a sound
# or aspect_ratio field"; Hailuo also has a fixed 768P output (no resolution field).
#
# The entries below follow the same rule: a field is set only where that endpoint's
# page documents it, so most image-to-video paths carry no aspect ratio (framing
# comes from the source image). ``default_duration`` records the page's documented
# default: it is always sent for LTX 2.5, whose schema marks ``duration`` required,
# and it is the fallback the per-second price check uses when a payload has none.
_SEEDANCE_ASPECTS = ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9")
_KLING_ASPECTS = ("16:9", "9:16", "1:1")
_MINIMAX_H3_ASPECTS = ("auto", "adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
_PIXVERSE_ASPECTS = ("16:9", "4:3", "1:1", "3:4", "9:16")
_WAN30_ASPECTS = ("16:9", "4:3", "1:1", "3:4", "9:16", "adaptive")
_WAN27_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4")
_WAN27_RESOLUTIONS = ("720p", "1080p")

API_VIDEO_MODELS: dict[str, ModelSpec] = {
    "kling-video/v2.5-turbo/pro/text-to-video": ModelSpec(
        id="kling-video/v2.5-turbo/pro/text-to-video", display="Kling 2.5 Turbo Pro (t2v)",
        kind=VIDEO, modalities=("text",), durations=(5, 10),
        supports_negative_prompt=True, params={"cfg_scale": 0.5},
        speed="~2-5 min", strengths="Kling quality tier, text-to-video.",
        price="$0.0525/s",
    ),
    "kling-video/v2.5-turbo/pro/image-to-video": ModelSpec(
        id="kling-video/v2.5-turbo/pro/image-to-video", display="Kling 2.5 Turbo Pro (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1, durations=(5, 10),
        supports_negative_prompt=True, params={"cfg_scale": 0.5},
        speed="~2-5 min", strengths="Animate a still at the quality tier (source required).",
        price="$0.0525/s",
    ),
    "kling-video/v2.5-turbo/standard/image-to-video": ModelSpec(
        id="kling-video/v2.5-turbo/standard/image-to-video",
        display="Kling 2.5 Turbo Standard (i2v)", kind=VIDEO,
        modalities=("image",), max_reference_images=1, durations=(5, 10),
        supports_negative_prompt=True, params={"cfg_scale": 0.5},
        speed="~1-3 min", strengths="Cheaper Kling image-to-video (source required).",
        price="$0.0315/s",
    ),
    "minimax/hailuo-2.3/standard/text-to-video": ModelSpec(
        id="minimax/hailuo-2.3/standard/text-to-video", display="Hailuo 2.3 (t2v)",
        kind=VIDEO, modalities=("text",), durations=(6, 10),
        params={"prompt_optimizer": True}, speed="~1-3 min",
        strengths="Expressive motion, prompt optimizer on by default.",
        price="$0.28 (6 s)",
    ),
    "minimax/hailuo-2.3/standard/image-to-video": ModelSpec(
        id="minimax/hailuo-2.3/standard/image-to-video", display="Hailuo 2.3 (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1, durations=(6, 10),
        params={"prompt_optimizer": True}, speed="~1-3 min",
        strengths="Animate a still with Hailuo (source required).",
        price="$0.28 (6 s)",
    ),
    # -- Kling 3.0 (Standard / Pro / Turbo) --------------------------------
    "kling-video/v3.0/std/text-to-video": ModelSpec(
        id="kling-video/v3.0/std/text-to-video", display="Kling 3.0 Standard (t2v)",
        kind=VIDEO, aspect_ratios=_KLING_ASPECTS, modalities=("text",),
        min_duration=3, max_duration=15, default_duration=5,
        params={"cfg_scale": 0.5, "sound": "on"}, speed="~2-5 min",
        strengths="Kling 3.0 Standard with native sound; text-to-video.",
        price="$0.0714/s",
    ),
    "kling-video/v3.0/std/image-to-video": ModelSpec(
        id="kling-video/v3.0/std/image-to-video", display="Kling 3.0 Standard (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1,
        min_duration=3, max_duration=15, default_duration=5,
        params={"cfg_scale": 0.5, "sound": "on"}, speed="~2-5 min",
        strengths="Animate a still with Kling 3.0 Standard (source required).",
        price="$0.0714/s",
    ),
    "kling-video/v3.0/pro/text-to-video": ModelSpec(
        id="kling-video/v3.0/pro/text-to-video", display="Kling 3.0 Pro (t2v)",
        kind=VIDEO, aspect_ratios=_KLING_ASPECTS, modalities=("text",),
        min_duration=3, max_duration=15, default_duration=5,
        params={"cfg_scale": 0.5, "sound": "on"}, speed="~2-6 min",
        strengths="Kling's best 3.0 tier with native sound; text-to-video.",
        price="$0.0962/s",
    ),
    "kling-video/v3.0/pro/image-to-video": ModelSpec(
        id="kling-video/v3.0/pro/image-to-video", display="Kling 3.0 Pro (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1,
        min_duration=3, max_duration=15, default_duration=5,
        params={"cfg_scale": 0.5, "sound": "on"}, speed="~2-6 min",
        strengths="Animate a still with Kling 3.0 Pro (source required).",
        price="$0.0962/s",
    ),
    "kling-video/v3.0-turbo/text-to-video": ModelSpec(
        id="kling-video/v3.0-turbo/text-to-video", display="Kling 3.0 Turbo (t2v)",
        kind=VIDEO, aspect_ratios=_KLING_ASPECTS, modalities=("text",),
        resolutions=("720p", "1080p"), default_resolution="720p",
        min_duration=3, max_duration=15, default_duration=5,
        speed="~1-3 min", strengths="Faster, cheaper Kling 3.0; no sound field.",
        price="$0.0839–$0.1049/s",
    ),
    "kling-video/v3.0-turbo/image-to-video": ModelSpec(
        id="kling-video/v3.0-turbo/image-to-video", display="Kling 3.0 Turbo (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1,
        resolutions=("720p", "1080p"), default_resolution="720p",
        min_duration=3, max_duration=15, default_duration=5,
        speed="~1-3 min", strengths="Fast Kling animation of a still (source required).",
        price="$0.0839–$0.1049/s",
    ),
    # -- Seedance 2.5 / 2.0 ------------------------------------------------
    "bytedance/seedance-2.5/text-to-video": ModelSpec(
        id="bytedance/seedance-2.5/text-to-video", display="Seedance 2.5 (t2v)",
        kind=VIDEO, aspect_ratios=_SEEDANCE_ASPECTS, modalities=("text",),
        resolutions=("480p", "720p", "1080p"), default_resolution="720p",
        min_duration=4, max_duration=30, default_duration=5,
        params={"bitrate_mode": "high", "generate_audio": True},
        speed="~2-6 min", strengths="SOTA general video with native audio.",
        price="$0.1177–$0.6518/s",
    ),
    "bytedance/seedance-2.5/image-to-video": ModelSpec(
        id="bytedance/seedance-2.5/image-to-video", display="Seedance 2.5 (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1,
        resolutions=("480p", "720p", "1080p"), default_resolution="720p",
        min_duration=4, max_duration=30, default_duration=5,
        params={"bitrate_mode": "high", "generate_audio": True},
        speed="~2-6 min", strengths="Animate a still with Seedance 2.5 (source required).",
        price="$0.1177–$0.6518/s",
    ),
    "bytedance/seedance-2.0/text-to-video": ModelSpec(
        id="bytedance/seedance-2.0/text-to-video", display="Seedance 2.0 (t2v)",
        kind=VIDEO, aspect_ratios=_SEEDANCE_ASPECTS, modalities=("text",),
        resolutions=("480p", "720p", "1080p", "4k"), default_resolution="720p",
        min_duration=4, max_duration=15, default_duration=5,
        params={"generate_audio": True}, speed="~1-4 min",
        strengths="Multi-reference successor with sound; text-to-video.",
        price="$0.0804–$0.8907/s",
    ),
    "bytedance/seedance-2.0/image-to-video": ModelSpec(
        id="bytedance/seedance-2.0/image-to-video", display="Seedance 2.0 (i2v)",
        kind=VIDEO, modalities=("image",), max_reference_images=1,
        resolutions=("480p", "720p", "1080p", "4k"), default_resolution="720p",
        min_duration=4, max_duration=15, default_duration=5,
        params={"generate_audio": True}, speed="~1-4 min",
        strengths="Animate a still with Seedance 2.0 (source required).",
        price="$0.0804–$0.8907/s",
    ),
    # -- MiniMax H3 --------------------------------------------------------
    "minimax/h3/text-to-video": ModelSpec(
        id="minimax/h3/text-to-video", display="MiniMax H3 (t2v)", kind=VIDEO,
        aspect_ratios=_MINIMAX_H3_ASPECTS, modalities=("text",),
        resolutions=("2K",), default_resolution="2K",
        min_duration=5, max_duration=15, default_duration=5,
        speed="~2-5 min", strengths="MiniMax's H3; fixed 2K output, text-to-video.",
        price="$0.65 (5 s)",
    ),
    "minimax/h3/image-to-video": ModelSpec(
        id="minimax/h3/image-to-video", display="MiniMax H3 (i2v)", kind=VIDEO,
        modalities=("image",), max_reference_images=1,
        resolutions=("2K",), default_resolution="2K",
        min_duration=5, max_duration=15, default_duration=5,
        speed="~2-5 min",
        # No aspect_ratio here: the page says output follows the input keyframe
        # even when one is supplied, so offering the control would mislead.
        strengths="Animate a still with H3; 2K, framing from the image.",
        price="$0.65 (5 s)",
    ),
    # -- PixVerse V6 -------------------------------------------------------
    "pixverse/v6/text-to-video": ModelSpec(
        id="pixverse/v6/text-to-video", display="PixVerse V6 (t2v)", kind=VIDEO,
        aspect_ratios=_PIXVERSE_ASPECTS, modalities=("text",),
        resolutions=("360p", "540p", "720p", "1080p"), default_resolution="720p",
        min_duration=1, max_duration=15, default_duration=5,
        supports_negative_prompt=True, supports_seed=True,
        params={"generate_audio": True}, speed="~1-3 min",
        strengths="PixVerse V6; negative prompt and seed, text-to-video.",
        price="$0.30 (5 s)",
    ),
    "pixverse/v6/image-to-video": ModelSpec(
        id="pixverse/v6/image-to-video", display="PixVerse V6 (i2v)", kind=VIDEO,
        modalities=("image",), max_reference_images=1,
        resolutions=("360p", "540p", "720p", "1080p"), default_resolution="720p",
        min_duration=1, max_duration=15, default_duration=5,
        supports_negative_prompt=True, supports_seed=True,
        params={"generate_audio": True}, speed="~1-3 min",
        strengths="Animate a still with PixVerse V6 (source required).",
        price="$0.30 (5 s)",
    ),
    # -- LTX-2.5 Fast ------------------------------------------------------
    "lightricks/ltx-2.5/text-to-video/fast": ModelSpec(
        id="lightricks/ltx-2.5/text-to-video/fast", display="LTX-2.5 Fast (t2v)",
        kind=VIDEO, aspect_ratios=("16:9", "9:16"), modalities=("text",),
        resolutions=("720p", "1080p", "2k", "4k"), default_resolution="720p",
        durations=(6, 8, 10), default_duration=6,
        params={"generate_audio": True}, speed="~1-3 min",
        strengths="Fast LTX-2.5; duration is required, so 6 s is sent by default.",
        price="$0.54 (6 s)",
    ),
    "lightricks/ltx-2.5/image-to-video/fast": ModelSpec(
        id="lightricks/ltx-2.5/image-to-video/fast", display="LTX-2.5 Fast (i2v)",
        kind=VIDEO, aspect_ratios=("16:9", "9:16"), modalities=("image",),
        max_reference_images=1,
        resolutions=("720p", "1080p", "2k", "4k"), default_resolution="720p",
        durations=(6, 8, 10), default_duration=6,
        params={"generate_audio": True}, speed="~1-3 min",
        strengths="Animate a still with LTX-2.5 Fast; 6 s is sent by default.",
        price="$0.54 (6 s)",
    ),
    # -- Wan 3.0 -----------------------------------------------------------
    "alibaba/wan-3.0/text-to-video": ModelSpec(
        id="alibaba/wan-3.0/text-to-video", display="Wan 3.0 (t2v)", kind=VIDEO,
        aspect_ratios=_WAN30_ASPECTS, modalities=("text",),
        resolutions=("480p", "720p", "1080p"), default_resolution="1080p",
        min_duration=2, max_duration=30, default_duration=5,
        supports_audio=True, supports_seed=True, params={"generate_audio": True},
        speed="~2-5 min",
        strengths="Alibaba's Wan 3.0 with native audio; text-to-video.",
        price="$0.0375–$0.1500/s",
    ),
    "alibaba/wan-3.0/image-to-video": ModelSpec(
        id="alibaba/wan-3.0/image-to-video", display="Wan 3.0 (i2v)", kind=VIDEO,
        aspect_ratios=_WAN30_ASPECTS, modalities=("image",), max_reference_images=1,
        resolutions=("480p", "720p", "1080p"), default_resolution="1080p",
        min_duration=2, max_duration=30, default_duration=5,
        supports_audio=True, supports_seed=True, params={"generate_audio": True},
        speed="~2-5 min",
        strengths="Animate a still with Wan 3.0 (source required).",
        price="$0.0375–$0.1500/s",
    ),
    # -- Wan 2.7 -----------------------------------------------------------
    "wan/v2.7/text-to-video": ModelSpec(
        id="wan/v2.7/text-to-video", display="Wan 2.7 (t2v)", kind=VIDEO,
        aspect_ratios=_WAN27_ASPECTS, modalities=("text",),
        resolutions=_WAN27_RESOLUTIONS, default_resolution="720p",
        min_duration=2, max_duration=15, default_duration=5,
        supports_negative_prompt=True, supports_seed=True,
        speed="~1-3 min", strengths="Wan 2.7; negative prompt and seed, text-to-video.",
        price="$0.0750–$0.1125/s",
    ),
    "wan/v2.7/image-to-video": ModelSpec(
        id="wan/v2.7/image-to-video", display="Wan 2.7 (i2v)", kind=VIDEO,
        modalities=("image",), max_reference_images=1,
        resolutions=_WAN27_RESOLUTIONS, default_resolution="720p",
        min_duration=2, max_duration=15, default_duration=5,
        supports_negative_prompt=True, supports_seed=True,
        speed="~1-3 min", strengths="Animate a still with Wan 2.7 (source required).",
        price="$0.0750–$0.1125/s",
    ),
}

# The API's audio switch is the endpoint's own param: ``sound`` (Kling 3.0) or
# ``generate_audio`` (Seedance, PixVerse, LTX, Wan). A model that documents one
# makes sound by default, so it is audio-capable and the API path sets that key;
# a model with neither is silent and ``audio=True`` is refused. Derived rather
# than hand-copied so the flag and the field cannot drift apart — the same rule
# discovery applies to the CLI's schemas.
def _mark_audio_capable() -> None:
    for spec in API_VIDEO_MODELS.values():
        spec.supports_audio = bool({"sound", "generate_audio"} & set(spec.params))


_mark_audio_capable()

CLI_DEFAULT_IMAGE = "gpt_image_2_5"
# Veo 3.1 Lite (confirmed live 2026-11-27): 6 credits for 4 s; Seedance 2.5 costs 28, and the
# CLI route has no cost cap. Veo is not on the API, so the API default stays Hailuo.
CLI_DEFAULT_VIDEO = "veo3_1_lite"
API_DEFAULT_IMAGE = "higgsfield-ai/soul/standard"
# Hailuo, not Kling: the estimate endpoint prices Hailuo in USD ($0.28 for 6s, live
# 2026-11-27) but answers Kling 2.5 Turbo with a per-second description only, so a
# default that a max_cost_usd cap refuses every time would be a bad first run.
API_DEFAULT_VIDEO = "minimax/hailuo-2.3/standard/text-to-video"


def catalog(mode: str, kind: str) -> dict[str, ModelSpec]:
    """The models one route exposes for one media kind."""
    if mode == "api":
        return API_IMAGE_MODELS if kind == IMAGE else API_VIDEO_MODELS
    return CLI_IMAGE_MODELS if kind == IMAGE else CLI_VIDEO_MODELS


def default_model(mode: str, kind: str) -> str:
    if mode == "api":
        return API_DEFAULT_IMAGE if kind == IMAGE else API_DEFAULT_VIDEO
    return CLI_DEFAULT_IMAGE if kind == IMAGE else CLI_DEFAULT_VIDEO


