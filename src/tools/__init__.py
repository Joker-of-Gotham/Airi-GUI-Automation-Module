"""Tool registry — direct Python function dispatch (no MCP server overhead).

Smart argument matching: when the LLM uses parameter names that differ
from the actual Python function signature (e.g. ``source`` instead of
``input_path``), the registry automatically matches them using
``inspect.signature`` + ``difflib.get_close_matches`` so callers never
need to maintain hardcoded alias tables.
"""
from __future__ import annotations

import inspect
import logging
from difflib import get_close_matches
from typing import Any, Callable

logger = logging.getLogger("localvision.tools")

# Global tool registry: name -> callable
_TOOLS: dict[str, Callable[..., Any]] = {}
# Cache: tool name -> list of (param_name, has_default, is_var_keyword)
_SIG_CACHE: dict[str, list[tuple[str, bool, bool]]] = {}


def register(name: str, fn: Callable[..., Any]) -> None:
    _TOOLS[name] = fn
    # Pre-cache the signature
    try:
        sig = inspect.signature(fn)
        params: list[tuple[str, bool, bool]] = []
        for pname, p in sig.parameters.items():
            is_var = p.kind == inspect.Parameter.VAR_KEYWORD
            has_def = p.default is not inspect.Parameter.empty
            params.append((pname, has_def, is_var))
        _SIG_CACHE[name] = params
    except (ValueError, TypeError):
        pass
    logger.debug("Registered tool: %s", name)


def get(name: str) -> Callable[..., Any] | None:
    return _TOOLS.get(name)


# ── Universal semantic parameter groups ──────────────────────────
# NOT per-tool hardcoding.  These are concept clusters: if the LLM
# uses any name from a group and a real parameter uses another name
# from the *same* group, they are considered equivalent.  Applicable
# to ALL tools automatically.
_PARAM_GROUPS: list[set[str]] = [
    {"input_path", "source", "src", "input", "from_path", "in_path",
     "in_file", "from_file", "source_path", "source_file"},
    {"output_path", "destination", "dest", "target", "output",
     "to_path", "out_path", "out", "out_file", "target_path",
     "destination_path", "result_path"},
    {"path", "file_path", "filepath", "save_path", "file",
     "filename", "fname"},
    {"content", "text", "body", "data", "value"},
    {"key", "keys", "hotkey", "shortcut"},
    {"query", "search_query", "q", "keyword", "search_term", "term"},
    {"url", "link", "address", "href", "uri"},
    {"command", "cmd", "script"},
    {"save_path", "download_path", "dest_path"},
]

# Build reverse lookup: alias → set of canonical names in its group
_ALIAS_TO_GROUP: dict[str, set[str]] = {}
for _grp in _PARAM_GROUPS:
    for _alias in _grp:
        _ALIAS_TO_GROUP[_alias] = _grp


def _smart_map(name: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Map arbitrary LLM arg names to the actual function parameters.

    Strategy:
    1. If the kwarg name exactly matches a parameter → keep it.
    2. Semantic group match: if the LLM name and a real param both
       belong to the same concept group → match them.
    3. Fuzzy text match (difflib, cutoff 0.6).
    4. Positional fallback: fill remaining required params in order.
    5. ``_``-prefixed args are internal — pass through to **kwargs.
    """
    sig_info = _SIG_CACHE.get(name)
    if not sig_info:
        return kwargs  # no signature info → pass through

    # Separate internal args (underscore-prefixed) from LLM args
    internal = {k: v for k, v in kwargs.items() if k.startswith("_")}
    llm_args = {k: v for k, v in kwargs.items() if not k.startswith("_")}

    real_names: list[str] = []
    has_var_kw = False
    for pname, _has_def, is_var in sig_info:
        if is_var:
            has_var_kw = True
        else:
            real_names.append(pname)

    matched: dict[str, Any] = {}
    used_params: set[str] = set()
    unmatched_args: list[tuple[str, Any]] = []

    # Pass 1: exact matches
    for k, v in llm_args.items():
        if k in real_names:
            matched[k] = v
            used_params.add(k)
        else:
            unmatched_args.append((k, v))

    if not unmatched_args:
        if has_var_kw:
            matched.update(internal)
        return matched

    remaining_params = [p for p in real_names if p not in used_params]

    # Pass 2: semantic group match
    still_unmatched: list[tuple[str, Any]] = []
    for k, v in unmatched_args:
        grp = _ALIAS_TO_GROUP.get(k)
        if grp:
            hit = None
            for rp in remaining_params:
                if rp in grp:
                    hit = rp
                    break
            if hit:
                matched[hit] = v
                used_params.add(hit)
                remaining_params.remove(hit)
                logger.debug("Smart-map %s (semantic): %s → %s", name, k, hit)
                continue
        still_unmatched.append((k, v))

    # Pass 3: fuzzy text match (typos like "qurey"→"query")
    unmatched_after_fuzzy: list[tuple[str, Any]] = []
    for k, v in still_unmatched:
        hits = get_close_matches(k, remaining_params, n=1, cutoff=0.6)
        if hits:
            matched[hits[0]] = v
            used_params.add(hits[0])
            remaining_params.remove(hits[0])
            logger.debug("Smart-map %s (fuzzy): %s → %s", name, k, hits[0])
        else:
            unmatched_after_fuzzy.append((k, v))
    still_unmatched = unmatched_after_fuzzy

    # Pass 4: positional fallback — unfilled params (required first,
    #         then optional) get the remaining unmatched values in order.
    unfilled_required = [p for p in remaining_params
                         if any(pn == p and not hd
                                for pn, hd, _iv in sig_info)]
    unfilled_optional = [p for p in remaining_params
                         if p not in unfilled_required]
    positional_targets = unfilled_required + unfilled_optional
    still_after_pos: list[tuple[str, Any]] = list(still_unmatched)
    for param in positional_targets:
        if not still_after_pos:
            break
        orig_key, val = still_after_pos.pop(0)
        matched[param] = val
        logger.debug("Smart-map %s (positional): %s → %s", name, orig_key, param)
    still_unmatched = still_after_pos

    # If function accepts **kwargs, pass remaining unmatched + internals
    if has_var_kw:
        for k, v in still_unmatched:
            matched[k] = v
        matched.update(internal)

    return matched


def call(name: str, **kwargs: Any) -> Any:
    fn = _TOOLS.get(name)
    if fn is None:
        return {"ok": False, "error": f"Unknown tool: {name}"}
    mapped = _smart_map(name, kwargs)
    try:
        return fn(**mapped)
    except TypeError as exc:
        # Last resort: if smart-map still fails, log details and raise
        logger.error("Tool %s call failed after smart-map: %s\n"
                     "  original kwargs: %s\n  mapped: %s",
                     name, exc, list(kwargs.keys()), list(mapped.keys()))
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        logger.error("Tool %s failed: %s", name, exc)
        return {"ok": False, "error": str(exc)}


def list_tools() -> list[dict[str, str]]:
    return [{"name": n, "doc": (f.__doc__ or "").split("\n")[0]} for n, f in _TOOLS.items()]


def register_all() -> None:
    """Register all built-in tools."""
    from src.tools import input as _input
    from src.tools import screen as _screen
    from src.tools import window as _window
    from src.tools import filesystem as _fs
    from src.tools import shell as _shell
    from src.tools import office as _office
    from src.tools import web as _web

    _input.register_tools()
    _screen.register_tools()
    _window.register_tools()
    _fs.register_tools()
    _shell.register_tools()
    _office.register_tools()
    _web.register_tools()
    logger.info("Registered %d tools", len(_TOOLS))
