"""Validador de um subconjunto de JSON Schema, sempre fechado.

Todo objeto precisa declarar suas propriedades, e toda propriedade declarada é
obrigatória. Campo desconhecido é erro, nunca é ignorado em silêncio.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

Schema = Mapping[str, Any]

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
    "array": (list,),
    "object": (dict,),
}
# Restrições verificadas aqui, mas não aceitas no esquema estrito da API do LLM.
_LOCAL_KEYWORDS = frozenset({"maxLength", "maxItems", "minimum", "maximum", "pattern"})
_KEYWORDS = _LOCAL_KEYWORDS | {"type", "enum", "items", "properties", "required", "additionalProperties"}


class SchemaViolation(ValueError):
    """O valor não segue o esquema. A mensagem traz só o caminho, nunca o conteúdo."""


def text(max_length: int = 300, pattern: str | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "maxLength": max_length}
    return schema | ({"pattern": pattern} if pattern else {})


def one_of(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def array(items: Schema, max_items: int = 50) -> dict[str, Any]:
    return {"type": "array", "items": items, "maxItems": max_items}


def record(**properties: Schema) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def nullable(schema: Schema) -> dict[str, Any]:
    return {**schema, "type": [schema["type"], "null"]}


def validate(value: Any, schema: Schema, path: str = "$") -> None:
    """Levanta ``SchemaViolation`` na primeira divergência."""
    if schema.keys() - _KEYWORDS:
        # Uma restrição que não é verificada daria falsa segurança.
        raise SchemaViolation(f"{path}: o esquema usa restrição não suportada")
    declared = schema["type"]
    names = declared if isinstance(declared, list) else [declared]
    allowed = tuple(kind for name in names for kind in _TYPES[name])
    # ``bool`` é subclasse de ``int`` em Python; aqui são tipos distintos.
    if not isinstance(value, allowed) or (isinstance(value, bool) and "boolean" not in names):
        raise SchemaViolation(f"{path}: tipo não permitido")
    if value is None:
        return
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaViolation(f"{path}: valor fora da lista permitida")
    if isinstance(value, str):
        _validate_text(value, schema, path)
    elif isinstance(value, list):
        if len(value) > schema["maxItems"]:
            raise SchemaViolation(f"{path}: itens demais")
        for index, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{index}]")
    elif isinstance(value, dict):
        _validate_object(value, schema, path)
    elif isinstance(value, (int, float)):
        _validate_number(value, schema, path)


def _validate_number(value: float, schema: Schema, path: str) -> None:
    if not math.isfinite(value):
        raise SchemaViolation(f"{path}: número não finito")
    if "minimum" in schema and value < schema["minimum"]:
        raise SchemaViolation(f"{path}: abaixo do mínimo")
    if "maximum" in schema and value > schema["maximum"]:
        raise SchemaViolation(f"{path}: acima do máximo")


def _validate_text(value: str, schema: Schema, path: str) -> None:
    if "enum" not in schema and len(value) > schema["maxLength"]:
        raise SchemaViolation(f"{path}: texto longo demais")
    if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
        raise SchemaViolation(f"{path}: formato não permitido")


def _validate_object(value: dict[str, Any], schema: Schema, path: str) -> None:
    properties = schema["properties"]
    if value.keys() - properties.keys():
        raise SchemaViolation(f"{path}: campo não declarado")
    if properties.keys() - value.keys():
        raise SchemaViolation(f"{path}: campo obrigatório ausente")
    for name, item in value.items():
        validate(item, properties[name], f"{path}.{name}")


def for_api(schema: Any) -> Any:
    """Remove restrições que o modo estrito da API não aceita; elas seguem valendo aqui."""
    if isinstance(schema, Mapping):
        return {key: for_api(item) for key, item in schema.items() if key not in _LOCAL_KEYWORDS}
    return [for_api(item) for item in schema] if isinstance(schema, list) else schema
