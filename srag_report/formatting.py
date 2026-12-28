"""Formatação em português, usada pelo texto do agente e pelo relatório."""

from __future__ import annotations

from datetime import date


def number(value: float | None) -> str:
    """``1234.5`` vira ``1.234,5``; valores inteiros saem sem casas decimais."""
    if value is None:
        return "indisponível"
    text = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"
    return text.translate(str.maketrans(",.", ".,"))


def day(value: str) -> str:
    """Data ISO em ``DD/MM/AAAA``."""
    return f"{date.fromisoformat(value):%d/%m/%Y}"


def month(value: str) -> str:
    """``AAAA-MM`` em ``MM/AAAA``."""
    return f"{value[5:7]}/{value[:4]}"
