# SPDX-License-Identifier: AGPL-3.0-only
"""What stands before a chat's first message: the system prompt, the tools and
the template switches.

The message handler and the turn build it here, and so does head_start, which
lets the model read it before the first message is sent. One place for all of
them, because a start that differs by a word is read again from there on.
"""
from __future__ import annotations

import hashlib
import json

from accuretta.agent.context_estimate import _is_gemma_model
from accuretta.agent.context_estimate import _security_investigation_prompt
from accuretta.agent.llama_request import _without_effort
from accuretta.agent.native_tools import _native_tools_broken
from accuretta.agent.native_tools import _text_tools_prompt
from accuretta.agent.project_rules import project_rules
from accuretta.agent.steady_head import hold_prompt_head
from accuretta.agent.steady_head import template_takes_date
from accuretta.agent.system_prompt import _client_context_prompt
from accuretta.agent.system_prompt import active_project_prompt
from accuretta.agent.system_prompt import build_system_prompt
from accuretta.agent.tool_schemas import tools_for_llama
from accuretta.agent.wire_messages import _sanitize_messages_for_openai
from accuretta.agent.wire_messages import _verification_wanted
from accuretta.core.effort import _normalize_effort_choice
from accuretta.core.memories import memory_prompt
from accuretta.core.settings import get_settings
from accuretta.redteam.network_scope import _rt_incl_exploit_for
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.llama_process import _llama_props_ctx
from accuretta.runtime.reasoning_capability import _reasoning_capability
from accuretta.runtime.reasoning_capability import _with_thinking_switch
from accuretta.runtime.reasoning_request import _resolve_reasoning_request
from accuretta.runtime.tuning_math import _reasoning_payload_overrides
from deep_research import RESEARCH_PROMPT

# The parts of a request a chat template turns into the text before the messages.
_HEAD_FIELDS = ("tools", "chat_template_kwargs", "reasoning_effort", "thinking_budget_tokens")


def model_ids(settings: dict) -> tuple:
    """Every name the model in use goes by. All are checked, so that one out of
    date field can't send a Gemma chat the wrong way."""
    return settings.get("model"), settings.get("model_path"), _llama.loaded_model()


def takes_native_tools(settings: dict) -> bool:
    """Gemma emits a python-shaped call (```tool_code``` + name(arg=value)) that
    llama.cpp's native parser can't decode; with the `tools` array on the wire
    the call silently no-ops and the model narrates fake success. So Gemma runs
    text-tools mode: tools are described in the system prompt and
    extract_tool_calls (case 7b) parses the reply. See the in-app FAQ."""
    return not (any(_is_gemma_model(m) for m in model_ids(settings)) or _native_tools_broken())


def chat_system_prompt(chat: dict, head: dict, mode: str, *, use_tools: bool = True,
                       native_tools: bool = True, goal: bool = False,
                       research: dict | None = None, resumed: bool = False) -> str:
    """The system prompt of a chat's request. `head` is what the chat holds on to
    (steady_head.hold_prompt_head). Pin the chat first (_set_current_chat): the
    tools it loaded decide some lines."""
    # Native-tools turns carry the full JSON tool schemas, so the abbreviated
    # prompt list would duplicate them (~1.5K tokens); text-tools mode (Gemma)
    # needs it.
    text = build_system_prompt(include_tools=use_tools, chat_mode=mode,
                               include_tool_list=not native_tools,
                               date_text=head["date"],
                               project_text=head["project"],
                               rules_text=head["rules"],
                               memory_text=head["memory"])
    if head["device"]:
        text += "\n\n" + head["device"]
    if research is None:
        text += _security_investigation_prompt(chat)
    else:
        text += "\n\n" + RESEARCH_PROMPT
        text += "\nRESEARCH BRIEF (user-provided context):\n" + json.dumps(research, ensure_ascii=False)
        if resumed:
            text += "\nResume the saved notebook. Read research_notebook(), then page through its notes. Preserve existing evidence and question numbers; do not restart collection. Resolve gaps and publish the presentation."
    # Mission block + pins are not spliced here: they change mid-session and
    # would invalidate llama.cpp's cached prompt prefix. run_chat_turn appends
    # them after the history instead. Only slow-changing sections stay in the
    # system prompt: the rolling summary and the static pin_note nudge below.
    roll = chat.get("rolling_summary", "")
    if roll:
        text += (
            "\n\n=== EARLIER IN THIS SESSION (older turns condensed to save context; "
            "treat these as established facts — do not redo work or re-ask) ===\n" + roll
        )
    if use_tools:
        text += (
            "\n\nWhen you fix a bug, settle a design decision, or the user states a constraint, "
            "call pin_note to lock it in for this session so you never undo it or repeat the mistake."
        )
    # /goal hands-free run: tell the model to finish without pausing for
    # confirmation. Approvals auto-pass except deletions/destructive actions,
    # which the bridge still gates.
    if goal:
        text += (
            "\n\nGOAL MODE (hands-free): the user launched this task with /goal and wants it carried "
            "to completion autonomously. Do not stop to ask whether you may proceed with ordinary "
            "steps (reading, writing files, running commands, running tests) — just do them and keep "
            "going until the whole task is finished. The system auto-approves non-destructive actions; "
            "deletions and destructive actions still require the user, so when one is truly needed, do "
            "it via the proper tool (the user will be asked) and continue. Report only when done or genuinely blocked."
        )
    # Text-tools mode: pin the exact shape we can parse, in the model family's own
    # dialect, and never claim a tool ran unless a result came back.
    if not native_tools:
        text += _text_tools_prompt(any(_is_gemma_model(m) for m in model_ids(get_settings())))
    return text


def template_kwargs(reasoning: dict, capability: dict, head_date: str) -> dict:
    """Reasoner-family chat_template_kwargs: llama-server forwards these into the
    Jinja template, toggling thinking per request and capping thinking tokens.
    `reasoning` is _resolve_reasoning_request()'s answer."""
    out: dict = {}
    if reasoning.get("enabled") is not None:
        out["enable_thinking"] = bool(reasoning["enabled"])
    if reasoning.get("native_effort"):
        # llama.cpp exposes model-native effort through template kwargs
        # using the exact variable declared by that model's template.
        # Muse Glimmer, for example, calls it `reasoning_strength`.
        out[str(capability.get("native_parameter") or "reasoning_effort")] = reasoning["native_effort"]
    if head_date and template_takes_date():
        out["current_date"] = head_date
    budget = reasoning.get("budget")
    try:
        budget = int(budget) if budget is not None else 2048
    except (TypeError, ValueError):
        budget = 2048
    if budget >= 0:
        out["thinking_budget"] = budget
    return out


def finish_template_kwargs(kwargs: dict, first_message: dict, reasoning: dict, capability: dict,
                           settings: dict) -> dict:
    """The same switches once it is settled whether this request thinks."""
    # Thinking off with an effort level beside it is a contradiction:
    # Qwen4's template refuses the pair and the request fails. A round
    # that must not think drops the level (here and at top level).
    if kwargs.get("enable_thinking") is False:
        kwargs = _without_effort(kwargs)
    # Templates with their own switch instead of enable_thinking (Kimi's
    # `thinking`, DeepSeek V3.2's `thinking_mode`, Mistral Medium's
    # reasoning_effort none/high) get it too, so on and off reach them.
    kwargs = _with_thinking_switch(kwargs, capability)
    # Sage-A1.5 Verification Mode: the template appends its trained
    # trigger to the system message. The self-review happens inside
    # the reasoning, so it only applies to rounds that think, and the
    # template rejects it without a non-empty leading system message.
    if (first_message.get("role") == "system"
            and str(first_message.get("content") or "").strip()
            and kwargs.get("enable_thinking") is not False
            and _verification_wanted(settings, reasoning.get("effort"), str(settings.get("model_path") or ""))):
        kwargs = {**kwargs, "verification": True}
    return kwargs


def top_level_effort(reasoning: dict, capability: dict, thinking_off: bool) -> dict:
    out = _reasoning_payload_overrides(reasoning, capability)
    return _without_effort(out) if thinking_off else out


def first_request(chat: dict, client: dict, mode: str, effort) -> dict:
    """The request a chat with nothing in it yet would send, up to its first
    message. `chat` is left as it is. Pin the chat first (_set_current_chat)."""
    settings = get_settings()
    chat = dict(chat)
    chat.pop("prompt_head", None)
    chat["messages"] = [{"role": "user", "content": ""}]
    head = hold_prompt_head(chat, _client_context_prompt(client), active_project_prompt(chat),
                            project_rules(chat), memory_prompt())
    native = takes_native_tools(settings)
    system = chat_system_prompt(chat, head, mode, native_tools=native)
    capability = _reasoning_capability(
        _llama.loaded_model() or settings.get("model_path") or settings.get("model") or "", settings)
    reasoning = _resolve_reasoning_request(
        _normalize_effort_choice(effort), capability, settings,
        _llama_props_ctx() or int(settings.get("num_ctx") or 32768))
    messages = _sanitize_messages_for_openai([{"role": "system", "content": system}])
    kwargs = finish_template_kwargs(template_kwargs(reasoning, capability, head["iso"]),
                                    messages[0], reasoning, capability, settings)
    out = {"model": settings.get("model") or "local", "messages": messages}
    if kwargs:
        out["chat_template_kwargs"] = kwargs
    out.update(top_level_effort(reasoning, capability, kwargs.get("enable_thinking") is False))
    if native:
        out["tools"] = tools_for_llama(_rt_incl_exploit_for(chat, settings), chat.get("id") or "")
        out["tool_choice"] = "auto"
    return out


def head_of(payload: dict) -> dict:
    """What a request's start is made of, without its messages and settings."""
    return {"messages": list((payload.get("messages") or [])[:1]),
            **{k: payload[k] for k in _HEAD_FIELDS if payload.get(k)}}


def head_key(payload: dict) -> str:
    """A name for the text before a request's messages: equal names, equal text."""
    return hashlib.sha256(json.dumps(head_of(payload), sort_keys=True, default=str)
                          .encode("utf-8", "replace")).hexdigest()[:24]
