import argparse
import json
import textwrap
import urllib.parse
from typing import Any, Dict

from ..api import _base_url, _request_json

def _format_recurrence(item: Dict[str, Any]) -> str:
    recurrence = str(item.get("recurrence_type") or "none")
    if recurrence == "interval_minutes":
        return f"every {item.get('interval_minutes', 0)} minutes"
    return recurrence

def _print_scheduled_intents_response(response: Dict[str, Any]) -> None:
    items = response.get("scheduled_intents", []) if isinstance(response, dict) else []
    if not items:
        print("No scheduled intents found.")
        return
    for item in items:
        print(f"#{item.get('id')} {item.get('title')} [{item.get('status')}]")
        print(f"  next: {item.get('next_trigger_at') or '-'}")
        print(f"  recurrence: {_format_recurrence(item)}")
        print(f"  delivery: {item.get('delivery_mode')}  session: {item.get('target_session_id')}")
        instruction = str(item.get("instruction", "")).strip()
        if instruction:
            print(f"  instruction: {instruction[:180]}")

def _print_scheduled_runs_response(response: Dict[str, Any]) -> None:
    items = response.get("scheduled_runs", []) if isinstance(response, dict) else []
    if not items:
        print("No scheduled runs found.")
        return
    for item in items:
        print(f"#{item.get('id')} intent={item.get('scheduled_intent_id')} [{item.get('status')}] reason={item.get('run_reason')}")
        print(f"  scheduled_for: {item.get('scheduled_for')}")
        if item.get("started_at") or item.get("finished_at"):
            print(f"  started: {item.get('started_at') or '-'}  finished: {item.get('finished_at') or '-'}")
        if item.get("error_message"):
            print(f"  error: {item.get('error_type')}: {item.get('error_message')}")
        elif item.get("result_text"):
            print(f"  result: {str(item.get('result_text'))[:180]}")

def _print_conversation_events_response(response: Dict[str, Any]) -> None:
    items = response.get("events", []) if isinstance(response, dict) else []
    if not items:
        print("No conversation events found.")
        return
    for item in items:
        print(f"#{item.get('id')} {item.get('title') or item.get('event_type')} [{item.get('status')}]")
        print(f"  created: {item.get('created_at')}")
        content = str(item.get("content", "")).strip()
        if content:
            print(textwrap.indent(content[:1000], "  "))

def cmd_scheduled_create(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    scopes = [s.strip() for s in (args.scope or []) if s.strip()]
    response = _request_json(
        "POST",
        f"{base}/scheduled-intents",
        {
            "user_id": args.user_id,
            "title": args.title,
            "instruction": args.instruction,
            "trigger_at_iso_utc": args.trigger_at_iso_utc,
            "target_session_id": args.session_id,
            "delivery_mode": args.delivery_mode,
            "execution_mode": args.execution_mode,
            "recurrence_type": args.recurrence_type,
            "interval_minutes": args.interval_minutes,
            "approved_scopes": scopes,
        },
    )
    print(f"Created scheduled intent #{response.get('scheduled_intent_id')} for {response.get('trigger_at')}.")
    return 0

def cmd_scheduled_update(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    payload: Dict[str, Any] = {"user_id": args.user_id}
    optional_fields = {
        "title": args.title,
        "instruction": args.instruction,
        "trigger_at_iso_utc": args.trigger_at_iso_utc,
        "target_session_id": args.session_id,
        "delivery_mode": args.delivery_mode,
        "execution_mode": args.execution_mode,
        "recurrence_type": args.recurrence_type,
        "interval_minutes": args.interval_minutes,
    }
    for key, value in optional_fields.items():
        if value is not None:
            payload[key] = value
    if args.scope is not None:
        payload["approved_scopes"] = [s.strip() for s in args.scope if s.strip()]
    response = _request_json(
        "POST",
        f"{base}/scheduled-intents/{args.scheduled_intent_id}/update",
        payload,
    )
    item = response.get("scheduled_intent", {}) if isinstance(response, dict) else {}
    print(f"Updated scheduled intent #{item.get('id')} [{item.get('status')}].")
    print(f"  next: {item.get('next_trigger_at') or '-'}")
    print(f"  recurrence: {_format_recurrence(item)}")
    return 0

def cmd_scheduled_list(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    query = urllib.parse.urlencode({"user_id": args.user_id, "status": args.status, "limit": args.limit})
    response = _request_json("GET", f"{base}/scheduled-intents?{query}")
    if args.json:
        print(json.dumps(response, ensure_ascii=True, indent=2))
    else:
        _print_scheduled_intents_response(response)
    return 0

def cmd_scheduled_cancel(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    response = _request_json(
        "POST",
        f"{base}/scheduled-intents/{args.scheduled_intent_id}/cancel",
        {"user_id": args.user_id},
    )
    print(f"Cancelled scheduled intent #{response.get('scheduled_intent_id')}.")
    return 0

def cmd_scheduled_run_now(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    payload: Dict[str, Any] = {"user_id": args.user_id}
    if args.request_id:
        payload["request_id"] = args.request_id
    response = _request_json(
        "POST",
        f"{base}/scheduled-intents/{args.scheduled_intent_id}/run-now",
        payload,
    )
    print(f"Queued manual run #{response.get('scheduled_run_id')} for intent #{response.get('scheduled_intent_id')}.")
    return 0

def cmd_scheduled_runs(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    query = urllib.parse.urlencode({"user_id": args.user_id, "status": args.status, "limit": args.limit})
    response = _request_json("GET", f"{base}/scheduled-runs?{query}")
    if args.json:
        print(json.dumps(response, ensure_ascii=True, indent=2))
    else:
        _print_scheduled_runs_response(response)
    return 0

def cmd_events_list(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    query = urllib.parse.urlencode(
        {"user_id": args.user_id, "session_id": args.session_id, "status": args.status, "limit": args.limit}
    )
    response = _request_json("GET", f"{base}/conversation/events?{query}")
    if args.json:
        print(json.dumps(response, ensure_ascii=True, indent=2))
    else:
        _print_conversation_events_response(response)
    return 0
