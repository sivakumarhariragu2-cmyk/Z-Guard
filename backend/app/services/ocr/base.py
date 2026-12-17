from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional
import numpy as np


@dataclass
class OcrLine:
    text: str
    confidence: Optional[float]
    bbox: Optional[List[List[float]]] = None


@dataclass
class OcrResult:
    engine: str
    text: str
    lines: List[OcrLine] = field(default_factory=list)
    average_confidence: Optional[float] = None
    needs_review: bool = False
    warnings: List[str] = field(default_factory=list)


class OcrProvider(ABC):
    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this OCR engine is ready to run in the current environment."""

    @abstractmethod
    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        """Run OCR on an RGB numpy array and return structured OcrResult."""
