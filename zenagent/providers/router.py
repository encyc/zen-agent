"""Provider Router: resolve a difficulty tier to a concrete ``(Model, api_key)``.

The router lets the delegating agent pick a capability tier (``fast``,
``balanced``, ``strong``) for a child task while the primary conversation stays
pinned to the user's model. Resolution precedence is fixed and shared by the
subagent, swarm, and bot paths:

1. Explicit ``model`` wins (``provider/model-id``; raises ``ValueError`` when
   the reference is invalid or its provider key is missing).
2. A bare tier name accidentally passed as ``model`` is normalized to
   ``tier`` (defensive fallback for the model-argument alias).
3. No tier → inherit the caller's fallback model.
4. A requested tier resolves through :class:`RouterConfig`; when the router is
   disabled, the tier is unconfigured, or its target is missing from the
   catalog / has no API key, the caller's fallback model is used and the
   reason is recorded on :class:`RouteDecision` (or raised under ``strict``).

Kernel discipline: this module imports only the standard library and
:mod:`zenagent.providers.catalog`. The default key resolver pulls
``zenagent.app.support.api_key_for`` lazily inside the call so importing the
providers package never reaches into the app layer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, cast

from zenagent.providers.catalog import (
    Model,
    ModelRefError,
    ProviderConfig,
    resolve_model_ref,
)

__all__ = [
    "VALID_TIERS",
    "ProviderRouter",
    "RouteDecision",
    "RouterConfig",
    "TierName",
]

TierName = Literal["fast", "balanced", "strong"]
VALID_TIERS: tuple[TierName, ...] = ("fast", "balanced", "strong")

RouteSource = Literal["explicit", "tier", "inherit", "fallback"]

#: Resolve the API key for a model; ``None`` means the provider has no key.
ResolveKey = Callable[[dict[str, ProviderConfig], Model], str | None]


def _default_resolve_key(
    catalog: dict[str, ProviderConfig], model: Model
) -> str | None:
    """The app-layer key lookup, imported lazily to avoid an import cycle."""
    from zenagent.app.support import api_key_for

    return api_key_for(catalog, model)


@dataclass(frozen=True)
class RouterConfig:
    """User-configured ``[router]`` settings; empty target means unconfigured."""

    enabled: bool = False
    fast: str = ""
    balanced: str = ""
    strong: str = ""

    def target_for(self, tier: TierName) -> str:
        """The configured ``provider/model-id`` for ``tier``, or ``""``."""
        targets = {
            "fast": self.fast,
            "balanced": self.balanced,
            "strong": self.strong,
        }
        return targets.get(tier, "")

    def configured_tiers(self) -> dict[TierName, str]:
        """Only the tiers with a non-empty target, in ``fast``/``balanced``/``strong`` order."""
        return {
            tier: self.target_for(tier) for tier in VALID_TIERS if self.target_for(tier)
        }


@dataclass(frozen=True)
class RouteDecision:
    """The resolved model, its API key, and how it was chosen."""

    model: Model
    api_key: str
    requested_tier: TierName | None = None
    source: RouteSource = "inherit"
    fallback_reason: str | None = None


def _validate_tier(raw: str) -> TierName:
    if raw in VALID_TIERS:
        return cast(TierName, raw)
    raise ValueError(
        f"invalid router tier {raw!r}; expected one of {', '.join(VALID_TIERS)}"
    )


def _resolve_explicit(
    catalog: dict[str, ProviderConfig], raw: str, resolve_key: ResolveKey
) -> tuple[Model, str]:
    """Resolve an explicit ``provider/model-id`` to ``(model, api_key)``.

    Fail-fast by contract: an invalid reference or a missing key is a
    ``ValueError`` naming what to fix, matching :func:`api_key_for` callers in
    the task tool.
    """
    try:
        model = resolve_model_ref(catalog, raw)
    except ModelRefError as exc:
        raise ValueError(str(exc)) from None
    key = resolve_key(catalog, model)
    if key is None:
        provider = catalog.get(model.provider)
        env = provider.api_key_env if provider else "the provider's key"
        raise ValueError(
            f"model {model.id!r} needs provider {model.provider!r} api key: set {env}"
        )
    return model, key


class ProviderRouter:
    """Stateless tier resolution; all inputs are passed per call."""

    @staticmethod
    def resolve(
        *,
        catalog: dict[str, ProviderConfig],
        config: RouterConfig,
        fallback_model: Model,
        fallback_api_key: str,
        explicit_model: str = "",
        tier: str = "",
        strict: bool = False,
        resolve_key: ResolveKey = _default_resolve_key,
    ) -> RouteDecision:
        """Resolve ``(explicit_model, tier)`` to a :class:`RouteDecision`.

        ``fallback_model``/``fallback_api_key`` are the caller's baseline (the
        parent agent's or coordinator's live model) used for inherit and
        graceful fallback. ``strict=True`` turns an unavailable tier into a
        ``ValueError`` instead of a silent fallback (used by explicit
        ``swarm(action="model", tier=...)`` switches).
        """
        requested_tier = tier.strip().lower()
        explicit = explicit_model.strip()

        # 1. Defensive tier-in-`model` normalization: a bare tier name passed
        #    as `model` is treated as `tier`, never as a model ref.
        if not requested_tier and explicit.lower() in VALID_TIERS:
            requested_tier = explicit.lower()
            explicit = ""

        # 2. Explicit model wins and fails fast when unresolvable.
        if explicit:
            model, api_key = _resolve_explicit(catalog, explicit, resolve_key)
            return RouteDecision(
                model=model,
                api_key=api_key,
                requested_tier=None,
                source="explicit",
            )

        # 3. Nothing requested: inherit the caller's live model.
        if not requested_tier:
            return RouteDecision(
                model=fallback_model,
                api_key=fallback_api_key,
                requested_tier=None,
                source="inherit",
            )

        # 4. Tier requested: validate, then resolve or record why not.
        tier_name = _validate_tier(requested_tier)
        target = _tier_target(catalog, config, tier_name, resolve_key)
        if not isinstance(target, str):
            model, key = target
            return RouteDecision(
                model=model,
                api_key=key,
                requested_tier=tier_name,
                source="tier",
            )

        if strict:
            raise ValueError(
                f"tier {tier_name!r} is unavailable ({target}); "
                "configure it in Settings or pass an explicit provider/model-id"
            )
        return RouteDecision(
            model=fallback_model,
            api_key=fallback_api_key,
            requested_tier=tier_name,
            source="fallback",
            fallback_reason=target,
        )


def _tier_target(
    catalog: dict[str, ProviderConfig],
    config: RouterConfig,
    tier: TierName,
    resolve_key: ResolveKey,
) -> tuple[Model, str] | str:
    """Return ``(model, api_key)`` for ``tier``, or the fallback reason string."""
    if not config.enabled:
        return "router_disabled"
    target_ref = config.target_for(tier).strip()
    if not target_ref:
        return f"tier_{tier}_unconfigured"
    try:
        model = resolve_model_ref(catalog, target_ref)
    except ModelRefError:
        return f"tier_{tier}_unavailable:{target_ref}"
    key = resolve_key(catalog, model)
    if key is None:
        return f"tier_{tier}_unavailable:{target_ref}"
    return model, key
