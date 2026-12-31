"""Compatibility wrappers for the motion schemas' portable validator."""
from __future__ import annotations

from shared.portable_schema import (
    load_schema_instance as _load_schema_instance,
    read_json,
    validate_schema,
)


def read_motion_json(path):
    return read_json(path)


def validate_motion_schema(value, schema):
    return validate_schema(value, schema)


def load_schema_instance(path, schema_path, label):
    return _load_schema_instance(path, schema_path, label)
