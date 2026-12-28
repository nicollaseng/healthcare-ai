"""Documento do relatório: a fonte única do HTML, do hash e da revisão."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .. import __version__
from ..agent.orchestrator import Outcome
from ..agent.prompts import PROMPTS_SHA256
from ..agent.tools import Toolbox
from ..analytics.service import DIMENSIONS, SERIES


def build_document(run_id: str, toolbox: Toolbox, outcome: Outcome, created: datetime) -> dict[str, Any]:
    """Junta valores oficiais e texto do agente, sem misturar os dois.

    Métricas, séries e recortes vêm direto da camada de análise, já com o controle
    de divulgação aplicado. O agente contribui só com ``claims`` e com a escolha das notícias.
    """
    analytics = toolbox.analytics
    profile = analytics.profile()
    reference = datetime.fromisoformat(profile["reference_date"]).date()
    cited = {identifier for claim in outcome.claims for identifier in claim.evidence}
    return {
        "run_id": run_id,
        "created_at": created.isoformat(timespec="seconds"),
        "days_since_reference": (created.date() - reference).days,
        "profile": profile,
        "metrics": [analytics.metric(name).to_dict() for name in analytics.metric_ids],
        "series": {name: analytics.series(name).to_dict() for name in SERIES},
        "breakdowns": {name: {"title": title, "rows": analytics.breakdown(name)} for name, title in DIMENSIONS.items()},
        "quality": analytics.quality(),
        "claims": [
            {"section": c.section, "kind": c.kind, "text": c.text, "evidence": list(c.evidence)} for c in outcome.claims
        ],
        "evidence": {
            identifier: {"title": item.title, "source": item.source, "url": item.url, "date": item.date}
            for identifier, item in sorted(toolbox.evidence.items())
            if identifier in cited
        },
        "news": [_news(toolbox, identifier) for identifier in outcome.news],
        "news_failures": toolbox.news_failures,
        "agent": {
            "mode": outcome.mode,
            "model": outcome.model,
            "fallback_reason": outcome.fallback_reason,
            "news_fallback": outcome.news_fallback,
            "prompts_sha256": PROMPTS_SHA256,
            "code_version": __version__,
        },
    }


def _news(toolbox: Toolbox, identifier: str) -> dict[str, Any]:
    """O link vem do registro local da busca, nunca do modelo."""
    item = toolbox.evidence[identifier]
    return {
        "id": identifier, "title": item.title, "publisher": item.source, "published": item.date, "url": item.url,
        "period": "reference" if item.historical else "recent",
    }
