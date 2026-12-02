"""
Abstract Base Class for Dataset Loaders.
"""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class BaseDatasetLoader(ABC):
    """Abstract interface for dataset loading and indexing."""

    def __init__(self, name: str) -> None:
        self.name = name

    @abstractmethod
    def load_items(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Load and return indexed data items."""
        pass
