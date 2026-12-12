import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from .domain import cents
from .openrouter import DEFAULT_MODEL

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    data_dir: Path
    api_key: str = ""
    model: str = DEFAULT_MODEL
    tolerance: int = 1
    reviewer: str = "Revisor local"

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env")
        tolerance = Decimal(os.getenv("APP_TOLERANCE", "0.01"))
        if not tolerance.is_finite() or tolerance < 0 or tolerance != tolerance.quantize(Decimal("0.01")):
            raise ValueError("APP_TOLERANCE debe ser un monto no negativo con hasta dos decimales.")
        return cls(
            Path(os.getenv("APP_DATA_DIR", str(ROOT / "data"))).resolve(),
            os.getenv("OPENROUTER_API_KEY", ""),
            os.getenv("OPENROUTER_MODEL", DEFAULT_MODEL),
            cents(tolerance),
            os.getenv("APP_REVIEWER", "Revisor local").strip() or "Revisor local",
        )
