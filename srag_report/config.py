"""Configuração por ambiente. Nenhum segredo é lido ou guardado aqui."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Contagens de 1 a 4 são tratadas como risco de reidentificação. A camada de análise
# retém ou agrupa essas células; os limites do controle estão em governance/disclosure.py.
SMALL_CELL_THRESHOLD = 5
# Abaixo disto, uma taxa é instável e o recorte é pequeno demais para ser publicado.
MIN_DENOMINATOR = 20


@dataclass(frozen=True, slots=True)
class Settings:
    """Caminhos e limites de execução."""

    data_dir: Path
    runs_dir: Path
    model: str = "claude-opus-5-6"
    max_agent_steps: int = 8
    max_tool_calls: int = 24

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def database(self) -> Path:
        return self.data_dir / "srag_agregado.sqlite"


def load_settings() -> Settings:
    """Lê a configuração do ambiente, com padrões locais fora do Git."""
    return Settings(
        data_dir=Path(os.environ.get("SRAG_DATA_DIR", PROJECT_ROOT / "data")),
        runs_dir=Path(os.environ.get("SRAG_RUNS_DIR", PROJECT_ROOT / "var" / "runs")),
        model=os.environ.get("SRAG_LLM_MODEL", "claude-opus-5-6"),
    )
