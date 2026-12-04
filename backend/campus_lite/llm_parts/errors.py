"""Safe typed provider failures; never retain remote response bodies or credentials."""
from __future__ import annotations

import re

import httpx


class ModelInputCapacityError(RuntimeError):
    def __init__(self, token_limit: int | None = None):
        super().__init__('Model input exceeds provider capacity')
        self.token_limit = token_limit


def input_capacity_error(response: httpx.Response) -> ModelInputCapacityError | None:
    """Recognize explicit input/context limit errors only, not arbitrary HTTP 400s."""
    if response.status_code != 400:
        return None
    try:
        error = response.json().get('error')
    except (ValueError, AttributeError):
        return None
    if not isinstance(error, dict):
        return None
    message = error.get('message')
    if isinstance(message, str):
        match = re.search(r'Range of input length should be\s*\[\s*1\s*,\s*(\d{1,7})\s*\]', message, re.I)
        if match and int(match.group(1)) > 0:
            return ModelInputCapacityError(int(match.group(1)))
    if error.get('code') == 'context_length_exceeded':
        return ModelInputCapacityError()
    return None
