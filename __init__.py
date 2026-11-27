"""Higgsfield image and video generation for Hermes Agent.

One plugin, two providers: ``image_generate`` and ``video_generate`` pick the
``higgsfield`` entry in ``image_gen.provider`` / ``video_gen.provider`` and get
either the Cloud API route (prepaid USD key) or the CLI route (plan credits
through the official ``higgsfield`` binary).

Settings are read live on every call, so ``hermes higgsfield mode|model`` takes
effect without a restart, and nothing here touches the network or a secret while
``register()`` runs. Imports stay inside :func:`register` so loading the package
has no side effects.
"""

from __future__ import annotations

from typing import Any

__all__ = ["register"]


def register(ctx: Any) -> None:
    """Register both providers, the ``hermes tools`` rows and the commands."""
    from . import commands
    from .providers import HiggsfieldImageProvider, HiggsfieldVideoProvider

    def get(key: str, default: Any = None) -> Any:
        return ctx.get_config(key, default)

    ctx.register_image_gen_provider(HiggsfieldImageProvider(get))
    ctx.register_video_gen_provider(HiggsfieldVideoProvider(get))
    commands.register(ctx, get)
