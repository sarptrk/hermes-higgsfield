"""The two Hermes providers: ``image_generate`` and ``video_generate``.

Both routes end in the same place — a result URL and a cost note — so the
providers share the request shaping and only branch on how a job is submitted
(Cloud API: POST + poll; CLI: one blocking ``--wait`` subprocess).

Declared capabilities are what the *active route's catalog* actually offers, not
a union of every model: the video tool gates ``duration``/``audio``/refs on
these, and claiming a feature a route cannot honour is worse than omitting it.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from agent.image_gen_provider import (
    ImageGenProvider,
    error_response,
    save_url_image,
    success_response,
)
from agent.video_gen_provider import (
    VideoGenProvider,
    save_url_video,
)
from agent.video_gen_provider import (
    error_response as video_error_response,
)
from agent.video_gen_provider import (
    success_response as video_success_response,
)

from . import auto
from .api_client import (
    HiggsfieldAPI,
    _origin,
    estimate_stand_in,
    extract_media,
    job_summary,
    poll_overhead_s,
    prepare_reference,
    submit_worst_case_s,
)
from .catalog import IMAGE, VIDEO, ModelSpec, default_model
from .cli_runner import HiggsfieldCLI
from .discovery import prepare as prepare_discovered
from .errors import HiggsfieldError
from .settings import PROVIDER_NAME, Getter, Settings

logger = logging.getLogger(__name__)

DISPLAY_NAME = "Higgsfield"

# What the host's save helpers can raise when a result URL is not fetchable.
# Falling back to the bare URL is better than failing a job that already ran.
_SAVE_FAILURES = (ValueError, OSError, RuntimeError, httpx.HTTPError)

#: One deadline for everything an API generation does *before* the submit: the
#: price check, the upload ticket, the presigned upload. Overrunning it is a
#: known failure — nothing was submitted, so nothing was charged.
_API_PRESUBMIT_BUDGET_S = 180.0
#: The bound on caching the finished result. Hermes' helpers default to 60 s for
#: an image and 180 s for a video; the plugin passes this one value to both, so
#: the backend's own deadline has a single number to add.
_RESULT_DOWNLOAD_TIMEOUT_S = 180.0


def api_generation_worst_case_s(poll_timeout_s: float) -> float:
    """The longest an API generation can run, in seconds, from the real bounds.

    The sum of the phases the plugin actually allows itself: the pre-submit
    budget, the client's own submit retry budget (attempts x connect+read, plus
    the capped backoffs), the poll deadline, one in-flight status read plus the
    one-attempt cancel, and the result download. The dashboard derives its
    client timeout from this, so the pane cannot give up before the backend
    does (G6).
    """
    return (
        _API_PRESUBMIT_BUDGET_S
        + submit_worst_case_s()
        + max(0.0, float(poll_timeout_s))
        + poll_overhead_s()
        + _RESULT_DOWNLOAD_TIMEOUT_S
    )


class _HiggsfieldBase:
    """Identity, availability and settings shared by both providers."""

    #: ``image`` or ``video``; set by each provider class.
    kind: str = IMAGE

    def __init__(self, get: Getter) -> None:
        self._get = get

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def display_name(self) -> str:
        return DISPLAY_NAME

    def settings(self) -> Settings:
        return Settings.load(self._get)

    def _resolve(self, settings: Settings, requested: str | None = None) -> ModelSpec:
        """The model a call will use. ``default_model()``, ``capabilities()`` and
        ``generate()`` all go through here, so the schema the host builds always
        describes the model that will actually run."""
        return self._resolve_choice(settings, requested)[0]

    def _resolve_choice(
        self,
        settings: Settings,
        requested: str | None = None,
        requirements: auto.Requirements | None = None,
    ) -> tuple[ModelSpec, str, str]:
        """``(spec, refusal, refusal_kind)``. ``auto`` routes by the request; explicit ids do not.

        With ``auto`` the pick depends on what the call needs (source images,
        audio, aspect, duration), which is why the requirement travels with the
        request. A refusal is returned, never a silent downgrade; callers that
        only describe a model (``capabilities()``, ``default_model()``) use the
        route default then, which is what an empty request would route to.
        """
        spec, refusal, refusal_kind, _reason = self._choose(settings, requested, requirements)
        return spec, refusal, refusal_kind

    def _choose(
        self,
        settings: Settings,
        requested: str | None = None,
        requirements: auto.Requirements | None = None,
    ) -> tuple[ModelSpec, str, str, str]:
        """``(spec, refusal, refusal_kind, auto_reason)``; the reason is ``""`` unless ``auto`` ran.

        ``auto_reason`` is the router's own sentence for the pick (A10), so a
        generated result can say why that model ran.
        """
        models = settings.models(self.kind)
        if settings.wants_auto(self.kind, requested):
            choice = auto.choose(
                self.kind,
                auto.coerce_requirements(requirements),
                models,
                cap_credits=settings.max_credits,
                cap_usd=settings.max_cost_usd,
                quality=settings.auto_quality,
                route=settings.route_hint,
            )
            if choice.refused:
                return (
                    models[default_model(settings.route_hint, self.kind)],
                    choice.refused,
                    choice.refused_kind or "invalid_input",
                    "",
                )
            return models[choice.model_id], "", "", choice.reason
        return settings.resolve_model(self.kind, requested), "", "", ""

    def default_model(self) -> str | None:
        """The model ``generate()`` runs when Hermes passes no model of ours.

        Same order as ``generate()``: the host's ``<kind>_gen.model`` (when it is
        in this route's catalog), else the plugin setting, else the route default.
        The host builds the tool schema from ``<kind>_gen.model or
        default_model()``; returning the bare route default here would describe
        a different model than the one ``generate()`` runs. Under ``auto`` the
        honest answer is ``"auto"``: the pick depends on the request, so the
        schema has to describe the whole candidate set (see ``capabilities()``)
        and ``generate()`` has to receive ``auto`` back to route per request.
        """
        settings = self.settings()
        if settings.wants_auto(self.kind):
            return auto.AUTO
        return self._resolve(settings).id

    def list_models(self) -> list[dict[str, Any]]:
        settings = self.settings()
        return [spec.row() for spec in settings.models(self.kind).values()]

    def is_available(self) -> bool:
        """Offline: a stored key, or the binary when ``auth_mode`` is ``cli``. No network, no spawn."""
        return self.settings().mode is not None

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": DISPLAY_NAME,
            "badge": "paid",
            # The host renders this under the name in a picker row: one short line.
            # Route status and the setup command belong in the wizard, not here.
            "tag": "Image and video generation via the Cloud API or the Higgsfield CLI.",
            "env_vars": [
                {
                    "key": "HIGGSFIELD_API_KEY",
                    "prompt": "Higgsfield API key (key_id:key_secret)",
                    "url": "https://console.higgsfield.ai",
                }
            ],
        }

    # -- shared plumbing ----------------------------------------------------

    def _unavailable(self, prompt: str, aspect: str, kind: str) -> dict[str, Any]:
        reason = self.settings().availability()[1]
        return _error(kind, reason, "auth_required", prompt, aspect, "")


def _blank_prompt(kind: str, prompt: str, aspect_ratio: str, model: str) -> dict[str, Any]:
    """Hermes' image tool rejects only ``""``; a whitespace-only prompt reaches us, and must stop here."""
    return _error(kind, f"A prompt is required for {kind} generation.", "invalid_input",
                  prompt, aspect_ratio, model)


def _error(
    kind: str,
    message: str,
    error_type: str,
    prompt: str,
    aspect: str,
    model: str,
    *,
    outcome_unknown: bool = False,
    request_id: str = "",
) -> dict[str, Any]:
    if kind == VIDEO:
        response = video_error_response(
            error=message,
            error_type=error_type,
            provider=PROVIDER_NAME,
            model=model,
            prompt=prompt,
            aspect_ratio=aspect,
        )
    else:
        response = error_response(
            error=message,
            error_type=error_type,
            provider=PROVIDER_NAME,
            model=model,
            prompt=prompt,
            aspect_ratio=aspect,
        )
    # Extra keys are ignored by the tool's own error shape; the desktop backend
    # reads them to make a post-submit failure sticky instead of inviting a retry.
    if outcome_unknown:
        response["outcome_unknown"] = True
        response["request_id"] = request_id
    return response


def _outcome_fields(exc: HiggsfieldError) -> dict[str, Any]:
    """The post-submit classification an error carried, for ``_error``."""
    return {
        "outcome_unknown": bool(getattr(exc, "outcome_unknown", False)),
        "request_id": str(getattr(exc, "request_id", "") or ""),
    }


def _mark_unknown(exc: BaseException, request_id: str = "") -> None:
    """Tag an arbitrary exception raised after a submit as an unknown outcome.

    The dashboard's broad ``except`` cannot know where a provider failed; this
    attribute is the provider's answer. Best effort: a BaseException with no
    ``__dict__`` still propagates unchanged.
    """
    try:
        exc.outcome_unknown = True  # type: ignore[attr-defined]
        if request_id:
            exc.request_id = request_id  # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        pass


def _cap_refusal(kind: str, settings: Settings, prompt: str, aspect: str) -> dict[str, Any] | None:
    """The refusal dict for an unreadable cap, or ``None``.

    D-CAP-2: checked first in both ``generate()`` methods, so a broken cap
    refuses before discovery, any client or any subprocess.
    """
    try:
        _refuse_unreadable_cap(settings)
    except HiggsfieldError as exc:
        return _error(kind, str(exc), exc.kind, prompt, aspect, "")
    return None


def _text_only_message(
    models: dict[str, ModelSpec], spec: ModelSpec, modality: str
) -> str:
    """Explain a modality mismatch and name a model on this route that can do it."""
    alternative = next(
        (
            candidate.id
            for candidate in models.values()
            if modality in candidate.modalities and candidate.id != spec.id
        ),
        "",
    )
    message = f"{spec.id} only generates from text and cannot take a source image."
    if alternative:
        message += f" Use {alternative}, or drop the image."
    return message


def _refuse_unreadable_cap(settings: Settings) -> None:
    """Refuse while a spending cap exists but cannot be read.

    A cap that cannot be enforced is not the same as no cap: the job would be
    submitted unpriced and uncapped. Checked before any client is built.

    The same gate refuses a ``model_params`` entry that would duplicate a flag
    the runner builds itself (F4): that request is not the one the free price
    call described, so it must not be paid for.
    """
    if settings.model_params_error:
        raise HiggsfieldError(
            f"Refusing to generate: {settings.model_params_error}.",
            "invalid_input",
            hint="Fix model_params in the plugin settings, then estimate again.",
        )
    if settings.cap_error:
        raise HiggsfieldError(
            f"Refusing to generate: {settings.cap_error}.",
            "cost_limit",
            hint="Fix the cap in the plugin settings; 0 turns it off.",
        )


def _usd(value: float) -> str:
    """Dollar amount for messages; keeps sub-cent digits so $0.004 never reads as $0.00."""
    if value and abs(value) < 0.01:
        return f"${value:.3f}"
    return f"${value:.2f}"


def _guard_cost(
    settings: Settings,
    client: HiggsfieldAPI,
    model_path: str,
    payload: dict[str, Any],
    kind: str,
    *,
    deadline: float | None = None,
) -> None:
    """Refuse a job priced above ``max_cost_usd`` (0 disables the check).

    * a numeric ``usd`` above the cap → refuse;
    * an answer that cannot be priced (a per-second description whose rate,
      resolution or duration is ambiguous, or token pricing) → refuse too:
      the cap cannot be checked, and nothing has been uploaded or submitted
      yet, so nothing is billed;
    * the estimate call itself failing (network, 429/5xx) → refuse as well. The
      user set a cap, so an unchecked job is not one they agreed to pay for;
      nothing has been submitted, and a retry usually gets a price.
    """
    _refuse_unreadable_cap(settings)
    cap = settings.max_cost_usd
    if not cap:
        return
    estimate = client.estimate(model_path, payload, deadline=deadline)
    if estimate is None:
        answer = client.last_estimate
        if answer is None:
            raise HiggsfieldError(
                f"max_cost_usd is {_usd(cap)}, but the price check for {model_path} "
                "failed, so the cap cannot be applied. Nothing was submitted, uploaded or billed.",
                "cost_limit",
                hint="Try again in a moment, or set max_cost_usd to 0 to skip the price check.",
            )
        pricing = str(answer.get("pricing_description") or "").strip()
        raise HiggsfieldError(
            f"max_cost_usd is {_usd(cap)}, but Higgsfield gave no USD estimate for "
            f"{model_path}"
            + (f"; its pricing is: {pricing}" if pricing else ".")
            + " Nothing was submitted, uploaded or billed.",
            "cost_limit",
            hint=(
                "Set max_cost_usd to 0 to turn the cap off for this model, or pick a "
                "model the estimate endpoint prices in USD."
            ),
        )
    if estimate > cap:
        raise HiggsfieldError(
            f"Estimated {kind} cost {_usd(estimate)} is above max_cost_usd {_usd(cap)}. "
            "Nothing was submitted, uploaded or billed.",
            "cost_limit",
            hint="Raise max_cost_usd in settings, or pick a cheaper model.",
        )


def _source_problem(
    models: dict[str, ModelSpec], spec: ModelSpec, sources: list[str]
) -> str:
    """Why ``sources`` cannot go to ``spec`` (empty when they can).

    Checked in ``generate()`` before anything is uploaded, spawned or sent, on
    both routes.
    """
    if sources and "image" not in spec.modalities:
        return _text_only_message(models, spec, "image")
    too_many = spec.source_count_problem(len(sources))
    if too_many:
        return too_many
    if not sources and "text" not in spec.modalities:
        alternative = next(
            (c.id for c in models.values() if "text" in c.modalities), ""
        )
        message = (
            f"{spec.id} only works on a source image (edit / image-to-video) and "
            "none was given. Pass image_url"
        )
        return message + (f", or switch to {alternative} for text-only prompts." if alternative else ".")
    return ""


def _attach_references(payload: dict[str, Any], spec: ModelSpec, urls: list[str]) -> None:
    """Put source URLs under the field this model documents (``image_url`` or ``image_urls``)."""
    if not urls:
        return
    if spec.reference_list:
        payload[spec.reference_key] = list(urls)
    else:
        payload[spec.reference_key] = urls[0]


def _price_then_attach(
    settings: Settings,
    client: HiggsfieldAPI,
    spec: ModelSpec,
    payload: dict[str, Any],
    sources: list[str],
    kind: str,
    *,
    deadline: float | None = None,
) -> None:
    """Check the references offline, price the job, and only then upload.

    The estimate sees remote URLs as given and every local / ``data:`` reference
    as :data:`ESTIMATE_PLACEHOLDER_URL` (see there for the live evidence that the
    price does not depend on it). A refusal therefore leaves nothing uploaded,
    submitted or billed. Every network call here is bounded by ``deadline``.
    """
    prepared = [prepare_reference(value) for value in sources]
    if settings.cap_error or settings.max_cost_usd:
        priced = dict(payload)
        _attach_references(priced, spec, [estimate_stand_in(ref) for ref in prepared])
        _guard_cost(settings, client, spec.id, priced, kind, deadline=deadline)
    _attach_references(
        payload,
        spec,
        [client.resolve_reference(ref, deadline=deadline) for ref in prepared],
    )


def _presubmit_timeout(kind: str) -> HiggsfieldError:
    """The pre-submit budget ran out: nothing was sent, so nothing was charged."""
    return HiggsfieldError(
        f"The {kind} request was not submitted: pricing and uploads took longer "
        f"than the {int(_API_PRESUBMIT_BUDGET_S)} s the plugin allows before a "
        "submit. Nothing was sent to Higgsfield and nothing was charged.",
        "timeout",
        hint="Retry; if it repeats, check your connection and the size of your references.",
    )


def _pre_submit(
    settings: Settings,
    client: HiggsfieldAPI,
    spec: ModelSpec,
    payload: dict[str, Any],
    sources: list[str],
    kind: str,
) -> None:
    """Price, upload and stop at one deadline; an overrun is a known failure.

    Nothing has been submitted at this point, so a budget overrun (a slow price
    check, a slow upload) is a plain ``timeout`` error — never an unknown
    outcome, and never a reason to hold the dashboard's lock (G6).
    """
    deadline = client.presubmit_deadline(_API_PRESUBMIT_BUDGET_S)
    try:
        _price_then_attach(
            settings, client, spec, payload, sources, kind, deadline=deadline
        )
    except HiggsfieldError as exc:
        if exc.kind == "timeout" and not getattr(exc, "outcome_unknown", False):
            raise _presubmit_timeout(kind) from exc
        raise
    if client.deadline_passed(deadline):
        raise _presubmit_timeout(kind)


def _save(kind: str, url: str) -> str:
    """Cache the result; an unfetchable URL is reported as-is (the job ran)."""
    try:
        if kind == IMAGE:
            path = save_url_image(url, prefix="higgsfield",
                                  timeout=_RESULT_DOWNLOAD_TIMEOUT_S)
        else:
            path = save_url_video(url, prefix="higgsfield",
                                  timeout=_RESULT_DOWNLOAD_TIMEOUT_S)
        return str(path)
    except _SAVE_FAILURES as exc:
        # The URL may be a signed CDN link: log the exception type and the host,
        # never the exception text or the URL itself (G7).
        logger.debug(
            "Higgsfield result could not be cached (%s from %s); returning URL",
            type(exc).__name__,
            _origin(url),
        )
        return url


def _extra(mode: str, spec: ModelSpec, job: dict[str, Any]) -> dict[str, Any]:
    """Job id, route and model, plus ``cost_usd`` on the API route only.

    The API reports USD (estimate, receipt, job body). The CLI prices in plan
    credits with no verified USD ratio, so a ``cost``/``price``/``credits`` field
    in its JSON must never be passed off as dollars.
    """
    extra: dict[str, Any] = {"mode": mode, "route": mode, "model": spec.id}
    summary = job_summary(job)
    if mode != "api":
        summary.pop("cost_usd", None)
    extra.update(summary)
    return extra


def _audio_field(spec: ModelSpec, settings: Settings) -> str:
    """The model's own audio switch: ``sound``, ``generate_audio`` or ``""``.

    ``settings.extra_params`` includes the catalog defaults and the user's
    ``model_params``, so an override that adds the field also makes it present.
    Only a model with one can make sound; a silent one gets no field at all.
    """
    params = settings.extra_params(spec)
    for key in ("sound", "generate_audio"):
        if key in params:
            return key
    return ""


def _with_auto_reason(extra: dict[str, Any], reason: str) -> dict[str, Any]:
    """Add the router's why-this-model line (A10) when ``auto`` ran; nothing when pinned."""
    if reason:
        extra["auto_reason"] = reason
    return extra


def _reported_duration(job: dict[str, Any], seconds: int | None, spec: ModelSpec) -> int | None:
    """The seconds to report for a finished video, or ``None`` when unknown.

    The job body's own ``duration`` wins (the service may clamp or default it),
    then what the call asked for / the documented default, and otherwise the
    duration is genuinely unknown: reporting ``0`` would be a lie.
    """
    value = job.get("duration")
    if not isinstance(value, bool) and value is not None:
        try:
            reported = int(float(value))
        except (TypeError, ValueError):
            reported = 0
        if reported > 0:
            return reported
    if seconds:
        return int(seconds)
    return spec.default_duration or None


#: Hermes' image ``resolution`` creative control is the enum ``["1K", "2K"]``
#: (tools/image_generation_tool.py, ``_CREATIVE_CONTROL_PARAMS``).
_HERMES_IMAGE_RESOLUTIONS = ("1k", "2k")


def _takes_hermes_resolution(spec: ModelSpec) -> bool:
    """Advertise ``resolution`` only for a model that has one of Hermes' values.

    ``pick_resolution`` maps a value case-insensitively onto the model's enum, else
    to the model's default. A model with no resolutions (``soul/standard``) or only
    ``720p``/``1080p`` (Soul V2 on the API) would silently ignore 1K/2K, so it
    does not offer the control; ``model_params`` can still set its own values.
    """
    return any(value.lower() in _HERMES_IMAGE_RESOLUTIONS for value in spec.resolutions)


def _union(groups: Any) -> list[Any]:
    """Every value once, in first-seen order, so the advertised schema is stable."""
    seen: dict[Any, None] = {}
    for group in groups:
        for value in group:
            seen.setdefault(value, None)
    return list(seen)


def _envelope_capabilities(specs: list[ModelSpec], kind: str) -> dict[str, Any]:
    """What the tool schema must advertise while ``auto`` picks per request.

    ``auto`` may run *any* candidate of this route, so the schema has to describe
    the union of what they accept. Describing only the default model would make
    reference editing unreachable from chat: Hermes hides ``image_url`` when the
    advertised model is text-only, and the router never sees the request.
    """
    if not specs:
        return {}
    if kind == IMAGE:
        return {
            "modalities": _union(spec.modalities for spec in specs),
            "max_reference_images": max(spec.extra_references for spec in specs),
            "creative_controls": ["resolution"]
            if any(_takes_hermes_resolution(spec) for spec in specs)
            else [],
        }
    caps: dict[str, Any] = {
        "modalities": _union(spec.modalities for spec in specs),
        "aspect_ratios": _union(spec.aspect_ratios for spec in specs),
        "resolutions": _union(spec.resolutions for spec in specs),
        "supports_audio": any(spec.supports_audio for spec in specs),
        "supports_negative_prompt": any(spec.supports_negative_prompt for spec in specs),
        "supports_seed": any(spec.supports_seed for spec in specs),
        "supports_upscale": False,
        "max_reference_images": max(spec.extra_references for spec in specs),
    }
    lows: list[int] = []
    highs: list[int] = []
    for spec in specs:
        durations = [value for value in spec.durations if value > 0]
        if spec.min_duration or durations:
            lows.append(spec.min_duration or min(durations))
        if spec.max_duration or durations:
            highs.append(spec.max_duration or max(durations))
    if lows or highs:
        caps["min_duration"] = min(lows) if lows else 1
        caps["max_duration"] = max(highs) if highs else caps["min_duration"]
    return caps


# -- image ------------------------------------------------------------------


class HiggsfieldImageProvider(_HiggsfieldBase, ImageGenProvider):
    """``image_generate`` on Higgsfield: text-to-image and reference editing."""

    kind = IMAGE

    def capabilities(self) -> dict[str, Any]:
        settings = self.settings()
        if settings.wants_auto(self.kind):
            return _envelope_capabilities(list(settings.models(self.kind).values()), IMAGE)
        spec = self._resolve(settings)
        return {
            "modalities": list(spec.modalities),
            # Hermes counts these on top of image_url; the catalog counts all inputs.
            "max_reference_images": spec.extra_references,
            "creative_controls": ["resolution"] if _takes_hermes_resolution(spec) else [],
        }

    def generate(
        self,
        prompt: str,
        aspect_ratio: str = "landscape",
        *,
        image_url: str | None = None,
        reference_image_urls: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        settings = self.settings()
        refused = _cap_refusal(IMAGE, settings, prompt, aspect_ratio)
        if refused is not None:
            return refused
        sources = [value for value in (image_url, *(reference_image_urls or [])) if value]
        spec, refusal, refusal_kind, auto_reason = self._choose(
            settings,
            kwargs.get("model"),
            auto.Requirements(
                needs_reference=bool(sources),
                aspect=aspect_ratio,
                reference_count=len(sources),
            ),
        )
        if not (prompt or "").strip():
            return _blank_prompt(IMAGE, prompt, aspect_ratio, spec.id)
        if refusal:
            return _error(IMAGE, refusal, refusal_kind, prompt, aspect_ratio, "")
        mode = settings.mode
        if mode is None:
            return self._unavailable(prompt, aspect_ratio, IMAGE)
        try:
            if mode == "cli":
                # Refreshes a stale model list and reads a discovered model's
                # schema, so the controls below describe the model that will run.
                spec = prepare_discovered(spec, settings)
        except HiggsfieldError as exc:
            return _error(IMAGE, str(exc), exc.kind, prompt, aspect_ratio, spec.id)
        models = settings.models(IMAGE, route=mode)
        aspect = spec.pick_aspect(aspect_ratio)
        resolution = spec.pick_resolution(
            kwargs.get("resolution") or settings.extra_params(spec).get("resolution")
        )
        problem = _source_problem(models, spec, sources)
        if problem:
            return _error(IMAGE, problem, "invalid_input", prompt, aspect_ratio, spec.id)
        try:
            job = (
                self._api(settings, spec, prompt, aspect, resolution, sources)
                if mode == "api"
                else self._cli(settings, spec, prompt, aspect, resolution, sources)
            )
            url = extract_media(job, IMAGE)
        except HiggsfieldError as exc:
            return _error(
                IMAGE, str(exc), exc.kind, prompt, aspect_ratio, spec.id,
                **_outcome_fields(exc),
            )
        return success_response(
            image=_save(IMAGE, url),
            model=spec.id,
            prompt=prompt,
            aspect_ratio=aspect_ratio,
            modality="image" if sources else "text",
            provider=PROVIDER_NAME,
            extra=_with_auto_reason({"url": url, **_extra(mode, spec, job)}, auto_reason),
        )

    def _api(
        self,
        settings: Settings,
        spec: ModelSpec,
        prompt: str,
        aspect: str,
        resolution: str | None,
        sources: list[str],
    ) -> dict[str, Any]:
        # generate() already refused more sources than the model takes.
        wanted = sources[: spec.max_sources]
        _refuse_unreadable_cap(settings)
        client = HiggsfieldAPI(settings.api_key)
        try:
            payload: dict[str, Any] = {"prompt": prompt}
            if spec.aspect_ratios:
                payload["aspect_ratio"] = aspect
            if resolution:
                payload["resolution"] = resolution
            payload.update(settings.extra_params(spec))
            _pre_submit(settings, client, spec, payload, wanted, IMAGE)
            try:
                job = client.submit(spec.id, payload)
            except HiggsfieldError:
                # submit() already classifies itself: only the ambiguous shapes
                # (timeout / 408 / 5xx / unreadable 2xx) carry the flag; an
                # auth or validation refusal proves nothing was created.
                raise
            except Exception as exc:  # noqa: BLE001 - the POST may have landed
                _mark_unknown(exc)
                raise
            try:
                final = client.poll(
                    client.status_target(job),
                    timeout_s=settings.image_timeout_s,
                    kind=IMAGE,
                    job=job,
                )
            except HiggsfieldError:
                # poll() classifies its own deadline and status reads.
                raise
            except Exception as exc:  # noqa: BLE001 - the job is in Higgsfield's hands
                _mark_unknown(exc, job_summary(job).get("job_id", ""))
                raise
            return {**final, "job_id": job_summary(job).get("job_id", "")}
        finally:
            client.close()

    def _cli(
        self,
        settings: Settings,
        spec: ModelSpec,
        prompt: str,
        aspect: str,
        resolution: str | None,
        sources: list[str],
    ) -> dict[str, Any]:
        _refuse_unreadable_cap(settings)
        cli = HiggsfieldCLI(settings.binary or "", timeout_s=settings.cli_timeout_s)
        params = settings.extra_params(spec, with_sources=bool(sources))
        # max_credits prices this exact call (`generate cost`) before spending.
        return cli.generate(
            spec,
            prompt=prompt,
            aspect_ratio=aspect,
            resolution=resolution,
            image_url=sources[0] if sources else None,
            reference_image_urls=sources[1:] if len(sources) > 1 else None,
            params=params,
            max_credits=settings.max_credits,
        )


# -- video ------------------------------------------------------------------


class HiggsfieldVideoProvider(_HiggsfieldBase, VideoGenProvider):
    """``video_generate`` on Higgsfield: text-to-video and image-to-video."""

    kind = VIDEO

    def capabilities(self) -> dict[str, Any]:
        settings = self.settings()
        if settings.wants_auto(self.kind):
            return _envelope_capabilities(list(settings.models(self.kind).values()), VIDEO)
        spec = self._resolve(settings)
        durations = [value for value in spec.durations if value > 0]
        caps: dict[str, Any] = {
            "modalities": list(spec.modalities),
            "aspect_ratios": list(spec.aspect_ratios),
            "resolutions": list(spec.resolutions),
            "supports_audio": spec.supports_audio,
            "supports_negative_prompt": spec.supports_negative_prompt,
            "supports_seed": spec.supports_seed,
            "supports_upscale": False,
            # Hermes counts these on top of image_url; the catalog counts all inputs.
            "max_reference_images": spec.extra_references,
        }
        if durations or spec.min_duration or spec.max_duration:
            low = spec.min_duration or (min(durations) if durations else 1)
            caps["min_duration"] = low
            caps["max_duration"] = max([spec.max_duration, *durations, low])
        # Neither: the endpoint documents no duration, so advertise none rather
        # than a made-up "1-1 seconds" bound (Hermes then sets no min/max).
        return caps

    def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        image_url: str | None = None,
        reference_image_urls: list[str] | None = None,
        duration: int | None = None,
        aspect_ratio: str = "16:9",
        resolution: str = "720p",
        negative_prompt: str | None = None,
        audio: bool | None = None,
        seed: int | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        settings = self.settings()
        refused = _cap_refusal(VIDEO, settings, prompt, aspect_ratio)
        if refused is not None:
            return refused
        sources = [value for value in (image_url, *(reference_image_urls or [])) if value]
        spec, refusal, refusal_kind, auto_reason = self._choose(
            settings,
            model,
            auto.Requirements(
                needs_reference=bool(sources),
                wants_audio=bool(audio),
                aspect=aspect_ratio,
                duration_s=duration,
                reference_count=len(sources),
            ),
        )
        if not (prompt or "").strip():
            return _blank_prompt(VIDEO, prompt, aspect_ratio, spec.id)
        if refusal:
            return _error(VIDEO, refusal, refusal_kind, prompt, aspect_ratio, "")
        mode = settings.mode
        if mode is None:
            return self._unavailable(prompt, aspect_ratio, VIDEO)
        if mode == "api" and audio and not _audio_field(spec, settings):
            # Asking a truly silent API model for sound would otherwise return a
            # silent video without saying so; refuse before any client is built.
            # A model that documents ``sound``/``generate_audio`` makes sound by
            # default, so ``audio=True`` is accepted there (S1).
            return _error(
                VIDEO,
                f"{spec.id} has no audio output: it always produces a silent "
                "video. Drop audio or pick a model that supports it.",
                "invalid_input",
                prompt,
                aspect_ratio,
                spec.id,
            )
        try:
            if mode == "cli":
                spec = prepare_discovered(spec, settings)
        except HiggsfieldError as exc:
            return _error(VIDEO, str(exc), exc.kind, prompt, aspect_ratio, spec.id)
        models = settings.models(VIDEO, route=mode)
        aspect = spec.pick_aspect(aspect_ratio)
        picked_resolution = spec.pick_resolution(resolution)
        seconds = spec.clamp_duration(duration)
        problem = _source_problem(models, spec, sources)
        if problem:
            return _error(VIDEO, problem, "invalid_input", prompt, aspect_ratio, spec.id)
        request = {
            "prompt": prompt,
            "aspect_ratio": aspect,
            "resolution": picked_resolution,
            "duration": seconds,
            "negative_prompt": negative_prompt,
            "audio": audio,
            "seed": seed,
            "image_url": sources[0] if sources else None,
            "reference_image_urls": sources[1:] if len(sources) > 1 else None,
        }
        try:
            job = (
                self._api(settings, spec, request)
                if mode == "api"
                else self._cli(settings, spec, request)
            )
            url = extract_media(job, VIDEO)
        except HiggsfieldError as exc:
            return _error(
                VIDEO, str(exc), exc.kind, prompt, aspect_ratio, spec.id,
                **_outcome_fields(exc),
            )
        reported = _reported_duration(job, seconds, spec)
        response = video_success_response(
            video=_save(VIDEO, url),
            model=spec.id,
            prompt=prompt,
            modality="image" if sources else "text",
            aspect_ratio=aspect_ratio,
            duration=reported or 0,
            provider=PROVIDER_NAME,
            extra=_with_auto_reason({"url": url, **_extra(mode, spec, job)}, auto_reason),
        )
        if reported is None:
            # The helper defaults to 0; an unknown duration is omitted instead.
            response.pop("duration", None)
        return response

    def _api(
        self, settings: Settings, spec: ModelSpec, request: dict[str, Any]
    ) -> dict[str, Any]:
        given = [request.get("image_url"), *(request.get("reference_image_urls") or [])]
        wanted = [value for value in given if value][: spec.max_sources]
        _refuse_unreadable_cap(settings)
        client = HiggsfieldAPI(settings.api_key)
        try:
            payload: dict[str, Any] = {"prompt": request["prompt"]}
            # Only fields the endpoint documents: Kling 2.5 / Hailuo 2.3 have no
            # aspect_ratio, and Hailuo Standard has no resolution.
            if request.get("aspect_ratio") and spec.aspect_ratios:
                payload["aspect_ratio"] = request["aspect_ratio"]
            if request.get("duration"):
                payload["duration"] = request["duration"]
            if request.get("resolution") and spec.resolutions:
                payload["resolution"] = request["resolution"]
            if request.get("negative_prompt") and spec.supports_negative_prompt:
                payload["negative_prompt"] = request["negative_prompt"]
            if request.get("seed") is not None and spec.supports_seed:
                payload["seed"] = request["seed"]
            payload.update(settings.extra_params(spec))
            if request.get("audio") is not None:
                # The catalog default is the model's own; an explicit flag wins,
                # set on that model's own switch and never on a field it lacks.
                field = _audio_field(spec, settings)
                if field == "sound":
                    payload["sound"] = "on" if request["audio"] else "off"
                elif field == "generate_audio":
                    payload["generate_audio"] = bool(request["audio"])
            _pre_submit(settings, client, spec, payload, wanted, VIDEO)
            try:
                job = client.submit(spec.id, payload)
            except HiggsfieldError:
                raise
            except Exception as exc:  # noqa: BLE001 - the POST may have landed
                _mark_unknown(exc)
                raise
            try:
                return client.poll(
                    client.status_target(job),
                    timeout_s=settings.video_timeout_s,
                    kind=VIDEO,
                    job=job,
                )
            except HiggsfieldError:
                raise
            except Exception as exc:  # noqa: BLE001 - the job is in Higgsfield's hands
                _mark_unknown(exc, job_summary(job).get("job_id", ""))
                raise
        finally:
            client.close()

    def _cli(
        self, settings: Settings, spec: ModelSpec, request: dict[str, Any]
    ) -> dict[str, Any]:
        _refuse_unreadable_cap(settings)
        cli = HiggsfieldCLI(settings.binary or "", timeout_s=settings.cli_timeout_s)
        return cli.generate(
            spec,
            prompt=request["prompt"],
            aspect_ratio=request["aspect_ratio"],
            resolution=request.get("resolution"),
            duration=request.get("duration"),
            image_url=request.get("image_url"),
            reference_image_urls=request.get("reference_image_urls"),
            negative_prompt=request.get("negative_prompt"),
            audio=request.get("audio"),
            seed=request.get("seed"),
            params=settings.extra_params(spec, with_sources=bool(request.get("image_url"))),
            max_credits=settings.max_credits,
        )
