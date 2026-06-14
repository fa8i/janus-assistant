import argparse
import json
import urllib.parse
from typing import Any, Dict

from ..api import _base_url, _request_json

def cmd_memory_conversations(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    params: Dict[str, Any] = {"limit": args.limit, "offset": args.offset}
    if args.user_id:
        params["user_id"] = args.user_id
    query = urllib.parse.urlencode(params)
    response = _request_json("GET", f"{base}/memory/conversations?{query}")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0

def cmd_memory_history(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    query = urllib.parse.urlencode({"user_id": args.user_id, "session_id": args.session_id})
    response = _request_json("GET", f"{base}/memory/history?{query}")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0

def cmd_memory_delete(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    query = urllib.parse.urlencode({"user_id": args.user_id, "session_id": args.session_id})
    response = _request_json("DELETE", f"{base}/memory/history?{query}")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0
