# SPDX-License-Identifier: AGPL-3.0-only
"""Tool-call arguments with one mark missing, and calls whose arguments came back as text.

A small quant now and then drops a mark while it writes a call: `{"path "C:\\\\x.py", ...`
instead of `{"path": "C:\\\\x.py", ...`. The arguments are then no JSON, and a model server
that reads them strictly hands over an empty call followed by the rest of the file as the
answer's text. The tool's own parameter names say what was meant, so the call is put back
together here; one that cannot be is never shown as an answer and never run cut short.
"""
from __future__ import annotations

import json
import re

from accuretta.agent.invalid_calls import _missing_required_tool_args
from accuretta.agent.tool_call_text import repair_tool_args
from accuretta.core.tool_names import _resolve_tool_name
from accuretta.core.tool_registry import TOOLS


_ESCAPE_RE = re.compile(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?')
_CALL_END_RE = re.compile(r"\s*\}\s*$")


def _parameters(name: str) -> dict:
    spec = TOOLS.get(_resolve_tool_name(name)) or {}
    return (spec.get("parameters") or {}).get("properties") or {}


def _text_keys(name: str, keys: list[str]) -> list[str]:
    properties = _parameters(name)
    return [k for k in keys if (properties.get(k) or {}).get("type", "string") == "string"]


def _key_re(keys) -> re.Pattern:
    """One of the tool's keys at the start of a pair, with any one of its marks missing.
    What stands after it is the value; a quote taken with the key may be the value's own."""
    names = "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))
    return re.compile(
        rf'"\s*({names})\s*:?\s*"\s*:?\s*|({names})\s*"?\s*:\s*')


def _has_lone_backslash(raw: str) -> bool:
    return any(match.group(1) is None for match in _ESCAPE_RE.finditer(raw))


def _string_text(raw: str) -> str:
    whole = _ESCAPE_RE.sub(lambda m: m.group() if m.group(1) else "\\\\", raw)
    return json.loads(f'"{whole}"', strict=False)


def _read_string(raw: str, at: int, key_re: re.Pattern) -> tuple[str, int, bool]:
    """The string value whose text starts at `at`: (text, where it ended, whether it was
    closed). A quote not followed by the next key or the call's end belongs to the text."""
    out, start, i = [], at, at
    while i < len(raw):
        ch = raw[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            rest = raw[i + 1:]
            comma = re.match(r"\s*,\s*", rest)
            nxt = rest[comma.end():] if comma else ""
            if _CALL_END_RE.match(rest) or not rest.strip() or (comma and key_re.match(nxt)):
                out.append(raw[start:i])
                return _string_text("".join(out)), i + 1, True
            out.append(raw[start:i] + '\\"')
            start = i + 1
        i += 1
    out.append(raw[start:])
    return _string_text("".join(out)), len(raw), False


def read_slipped_args(name: str, raw: str) -> dict | None:
    """The arguments of a call to `name` whose JSON misses a mark, or None when the text
    does not read as this tool's arguments up to their closing brace."""
    properties = _parameters(name)
    raw = str(raw or "").strip()
    if not properties or not raw:
        return None
    key_re = _key_re(properties)
    decoder = json.JSONDecoder(strict=False)
    args: dict = {}
    i = 1 if raw[0] == "{" else 0
    try:
        while True:
            while i < len(raw) and raw[i] in " \t\r\n,":
                i += 1
            if _CALL_END_RE.match(raw, i):
                return args or None
            match = key_re.match(raw, i)
            if not match:
                return None
            key = match.group(1) or match.group(2)
            i = match.end()
            took_quote = match.group().rstrip().endswith('"')
            if i >= len(raw):
                return None
            if raw[i] != '"' and not took_quote:
                try:
                    args[key], i = decoder.raw_decode(raw, i)
                    continue
                except ValueError:
                    pass
            if raw[i] == '"' and not (took_quote and raw[i + 1:i + 2] in (",", "}")):
                i += 1
            args[key], i, closed = _read_string(raw, i, key_re)
            if not closed:
                return None
    except ValueError:
        return None


def native_call_args(name: str, raw) -> dict:
    """A native call's arguments; one missing mark does not cost the whole call."""
    if not isinstance(raw, str) or not raw.strip():
        return repair_tool_args(raw)
    try:
        json.loads(raw, strict=False)
        return repair_tool_args(raw)
    except ValueError:
        pass
    slipped = read_slipped_args(name, raw)
    if slipped and _missing_required_tool_args(name, slipped):
        slipped = None
    if slipped and "<|" not in raw and not _has_lone_backslash(raw):
        return slipped
    args = repair_tool_args(raw)
    return slipped if slipped and _missing_required_tool_args(name, args) else args


def spill_opening(name: str, raw) -> str:
    """What the arguments looked like up to where they broke off, as far as it is known:
    the live file row reads the path and the lines from this and the text after it."""
    args = repair_tool_args(raw)
    missing = _text_keys(name, _missing_required_tool_args(name, args))
    if not missing:
        return ""
    start = json.dumps(args, ensure_ascii=False)[:-1] + ", " if args else "{"
    return f'{start}"{missing[0]}": "'


def _ends_with_json(text: str) -> bool:
    """The text's last brace closes an object that the text itself opened."""
    text = text.rstrip()
    for match in list(re.finditer(r"\{", text))[:200]:
        try:
            json.loads(text[match.start():])
            return True
        except ValueError:
            continue
    return False


def rejoin_spilled_call(name: str, raw, text: str) -> dict | None:
    """The whole arguments of a call whose rest came after it as text; None when the text
    is not that rest."""
    if not _CALL_END_RE.search(text or "") or _ends_with_json(text):
        return None
    args = repair_tool_args(raw)
    missing = _missing_required_tool_args(name, args)
    tries: list[tuple[dict, str]] = []
    if missing:
        tries += [(args, f'{{"{key}": "{text}') for key in _text_keys(name, missing)]
    elif args:
        # cut at a quote of the text that lost its backslash
        *_, last = args
        if isinstance(args[last], str):
            before = json.dumps(args[last], ensure_ascii=False)[:-1]
            tries.append(({k: v for k, v in args.items() if k != last},
                          f'{{"{last}": {before}\\"{text}'))
    for kept, rest in tries:
        read = read_slipped_args(name, rest)
        if read and not (set(read) & set(kept)):
            whole = {**kept, **read}
            if set(whole) <= set(_parameters(name)) and not _missing_required_tool_args(name, whole):
                return whole
    return None


def reads_as_call_rest(name: str, raw, text: str) -> bool:
    """Text after a call that is the rest of its arguments, whole or cut off: escaped
    line breaks or quotes, the next key, or the end of the JSON. An answer has none."""
    if _ends_with_json(text):
        return False
    escaped = bool(re.search(r'\\n|\\"|\\\\', text))
    if re.search(r'"\s*\}\s*$', text):
        return escaped or "{" not in text
    if not _missing_required_tool_args(name, repair_tool_args(raw)):
        return False
    keys = "|".join(re.escape(k) for k in _parameters(name))
    return ((escaped and "\n" not in text.strip())
            or bool(keys and re.match(   # its first quote closes the value the call broke off in
                rf'(?:[^"\\]|\\.)*"\s*,\s*"?(?:{keys})\s*"?\s*:', text, re.DOTALL)))
