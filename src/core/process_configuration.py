"""Immutable, detached configuration captured at a preview/submission boundary."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class ProcessConfiguration:
    operation: str
    params_json: str

    @classmethod
    def capture(cls, operation: str, params: dict) -> ProcessConfiguration:
        return cls(operation, json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False))

    def parameters(self) -> dict:
        return json.loads(self.params_json)
