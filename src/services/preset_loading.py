"""Validate persisted configurations before any editor or draft is replaced."""
import json

from src.services.processing_plan import compile_plan


def read_preset_params(operation, raw):
    try:
        params = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid preset JSON") from exc
    return compile_plan(operation, params).parameters()
