from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import urllib.request


@dataclass
class MCPConnector:
    connector_id: str
    kind: str
    description: str
    enabled: bool
    status: str
    config: Dict[str, Any] = field(default_factory=dict)


class MCPRegistry:
    """Simple in-process registry for MVP connector management (D1)."""

    def __init__(self, store_path: Optional[Path] = None) -> None:
        # The registry starts empty: known/recommended connectors live in the
        # declarative catalog (janus.runtime.mcp_catalog) and only become
        # registry entries when the user registers them.
        self._store_path = store_path
        self._connectors: Dict[str, MCPConnector] = {}
        self._load_from_disk()

    def _load_from_disk(self) -> None:
        if self._store_path is None or not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return
            merged: Dict[str, MCPConnector] = {k: v for k, v in self._connectors.items()}
            for item in raw:
                if not isinstance(item, dict):
                    continue
                connector_id = str(item.get("connector_id", "")).strip()
                kind = str(item.get("kind", "")).strip()
                description = str(item.get("description", "")).strip()
                if not connector_id or kind not in {"stdio", "sse"}:
                    continue
                merged[connector_id] = MCPConnector(
                    connector_id=connector_id,
                    kind=kind,
                    description=description or f"{kind} connector",
                    enabled=bool(item.get("enabled", False)),
                    status=str(item.get("status", "enabled" if item.get("enabled") else "disabled")),
                    config=dict(item.get("config", {})) if isinstance(item.get("config", {}), dict) else {},
                )
            self._connectors = merged
        except Exception:
            return

    def _save_to_disk(self) -> None:
        if self._store_path is None:
            return
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(c) for c in self._connectors.values()]
        self._store_path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")

    def is_enabled(self, connector_id: str) -> bool:
        connector = self._connectors.get(connector_id)
        return bool(connector and connector.enabled)

    def get(self, connector_id: str) -> MCPConnector:
        connector = self._connectors.get(connector_id)
        if connector is None:
            raise KeyError(connector_id)
        return connector

    def list_connectors(self) -> List[dict]:
        return [asdict(c) for c in self._connectors.values()]

    def enable(self, connector_id: str) -> dict:
        connector = self._connectors.get(connector_id)
        if connector is None:
            raise KeyError(connector_id)
        connector.enabled = True
        connector.status = "enabled"
        self._save_to_disk()
        return asdict(connector)

    def disable(self, connector_id: str) -> dict:
        connector = self._connectors.get(connector_id)
        if connector is None:
            raise KeyError(connector_id)
        connector.enabled = False
        connector.status = "disabled"
        self._save_to_disk()
        return asdict(connector)

    def upsert(self, *, connector_id: str, kind: str, description: str, config: Optional[Dict[str, Any]] = None) -> dict:
        kind_norm = kind.strip().lower()
        if kind_norm not in {"stdio", "sse"}:
            raise ValueError("kind must be 'stdio' or 'sse'")
        connector = self._connectors.get(connector_id)
        if connector is None:
            connector = MCPConnector(
                connector_id=connector_id,
                kind=kind_norm,
                description=description,
                enabled=False,
                status="disabled",
                config=config or {},
            )
            self._connectors[connector_id] = connector
        else:
            connector.kind = kind_norm
            connector.description = description
            connector.config = config or {}
        self._save_to_disk()
        return asdict(connector)

    def remove(self, connector_id: str) -> dict:
        connector = self._connectors.pop(connector_id, None)
        if connector is None:
            raise KeyError(connector_id)
        self._save_to_disk()
        return asdict(connector)

    def probe(self, *, connector_id: str, sandbox_dir: Path, action: str = "tools/list", payload: str = "") -> dict:
        """Probe connector health without requiring enabled=true."""
        connector = self.get(connector_id)
        if connector.kind == "stdio":
            return self._invoke_stdio(connector=connector, action=action, payload=payload)

        if connector.kind == "sse":
            return self._invoke_http(connector=connector, action=action, payload=payload)

        return {
            "ok": False,
            "error": f"Connector '{connector_id}' not supported by runtime invoke.",
            "connector_id": connector_id,
        }

    def _next_rpc_id(self) -> int:
        return int(time.time() * 1000)

    def _rpc_request(self, *, method: str, params: Optional[Dict[str, Any]] = None, rpc_id: Optional[int] = None) -> Dict[str, Any]:
        message: Dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": rpc_id if rpc_id is not None else self._next_rpc_id(),
            "method": method,
        }
        if params is not None:
            message["params"] = params
        return message

    def _parse_action_payload(self, *, action: str, payload: str) -> tuple[str, Dict[str, Any]]:
        normalized_action = action.strip()
        if normalized_action in {"tools/list", "list_tools", "tools"}:
            return "tools/list", {}

        raw_payload: Dict[str, Any] = {}
        if payload.strip():
            parsed = json.loads(payload)
            if not isinstance(parsed, dict):
                raise ValueError("MCP payload must be a JSON object")
            raw_payload = parsed

        if normalized_action in {"tools/call", "call_tool"}:
            tool_name = str(raw_payload.get("name", "")).strip()
            arguments = raw_payload.get("arguments", {})
            if not tool_name:
                raise ValueError("MCP tools/call payload requires 'name'")
            if not isinstance(arguments, dict):
                raise ValueError("MCP tools/call payload 'arguments' must be an object")
            return "tools/call", {"name": tool_name, "arguments": arguments}

        arguments = raw_payload.get("arguments", raw_payload)
        if not isinstance(arguments, dict):
            raise ValueError("MCP tool arguments must be an object")
        return "tools/call", {"name": normalized_action, "arguments": arguments}

    def _read_stdio_rpc_response(self, proc: subprocess.Popen[str], *, expected_id: int, timeout_seconds: int) -> Dict[str, Any]:
        # select-based read: a plain readline() would block forever on a
        # server that stays alive but silent, never honoring the deadline.
        import select

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if proc.stdout is None:
                break
            try:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == expected_id:
                return message
        raise TimeoutError(f"Timed out waiting for MCP response id={expected_id}")

    def _send_stdio_rpc(self, proc: subprocess.Popen[str], message: Dict[str, Any]) -> None:
        if proc.stdin is None:
            raise RuntimeError("MCP process stdin is unavailable")
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _integrations_dir(self) -> Optional[Path]:
        if self._store_path is None:
            return None
        return self._store_path.parent / "integrations" / "mcp"

    def resolve_stdio_command(self, connector: MCPConnector) -> str:
        """Resolve a connector command portably.

        Connector configs may carry absolute paths created on another machine
        (e.g. a VPS checkout). When the configured path does not exist, try to
        re-root it under the local integrations directory, then fall back to
        PATH lookup.
        """
        command = str(connector.config.get("command", "")).strip()
        if not command:
            return command
        path = Path(command).expanduser()
        if path.is_absolute():
            if path.exists():
                return str(path)
            if self._store_path is not None and "integrations" in path.parts:
                idx = path.parts.index("integrations")
                candidate = self._store_path.parent.joinpath(*path.parts[idx:])
                if candidate.exists():
                    return str(candidate)
            located = shutil.which(path.name)
            if located:
                return located
            return str(path)
        integrations = self._integrations_dir()
        if integrations is not None:
            for candidate in (
                integrations / connector.connector_id / "node_modules" / ".bin" / command,
                integrations / connector.connector_id / ".venv" / "bin" / command,
            ):
                if candidate.exists():
                    return str(candidate)
        located = shutil.which(command)
        return located or command

    def _build_stdio_env(self, config: Dict[str, Any]) -> Dict[str, str]:
        env = os.environ.copy()
        env_config = config.get("env", {})
        if isinstance(env_config, dict):
            for key, value in env_config.items():
                expanded = os.path.expandvars(str(value))
                # Never let empty placeholders shadow real environment values.
                if expanded.strip():
                    env[str(key)] = expanded
        hints = config.get("env_hints", [])
        if isinstance(hints, list):
            missing = [str(h) for h in hints if not env.get(str(h))]
            if missing:
                env["MCP_MISSING_ENV_HINTS"] = ",".join(missing)
        return env

    def _invoke_stdio(self, *, connector: MCPConnector, action: str, payload: str) -> Dict[str, Any]:
        config = connector.config
        command = self.resolve_stdio_command(connector)
        args = config.get("args", [])
        if not command:
            return {"ok": False, "error": "stdio connector config requires 'command'"}
        if not isinstance(args, list):
            return {"ok": False, "error": "stdio connector config 'args' must be a list"}

        timeout_seconds = int(config.get("timeout_seconds", 120))
        env = self._build_stdio_env(config)

        cmd = [command] + [str(item) for item in args]
        proc: subprocess.Popen[str] | None = None
        stderr_chunks: list[str] = []

        def _stderr_tail(limit: int = 8000) -> str:
            return "".join(stderr_chunks)[-limit:]

        try:
            cwd_config = config.get("cwd")
            cwd = str(cwd_config) if cwd_config else None

            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                cwd=cwd,
            )

            # Drain stderr in the background: a full pipe would block the
            # child (silencing stdout forever), and blocking .read() calls on
            # our side could hang the runtime.
            import threading

            def _drain(stream) -> None:
                try:
                    for chunk_line in stream:
                        if sum(len(c) for c in stderr_chunks) < 64000:
                            stderr_chunks.append(chunk_line)
                except Exception:
                    pass

            threading.Thread(target=_drain, args=(proc.stderr,), daemon=True).start()

            init_id = self._next_rpc_id()
            init = self._rpc_request(
                rpc_id=init_id,
                method="initialize",
                params={
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "agent-runtime", "version": "0.1.0"},
                },
            )
            self._send_stdio_rpc(proc, init)
            init_response = self._read_stdio_rpc_response(proc, expected_id=init_id, timeout_seconds=timeout_seconds)
            if "error" in init_response:
                return {"ok": False, "connector_id": connector.connector_id, "error": init_response["error"]}

            self._send_stdio_rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

            method, params = self._parse_action_payload(action=action, payload=payload)
            call_id = self._next_rpc_id() + 1
            self._send_stdio_rpc(proc, self._rpc_request(rpc_id=call_id, method=method, params=params or None))
            response = self._read_stdio_rpc_response(
                proc,
                expected_id=call_id,
                timeout_seconds=timeout_seconds,
            )

            try:
                proc.terminate()
            except Exception:
                pass
            stderr_output = _stderr_tail()

            if "error" in response:
                return {
                    "ok": False,
                    "connector_id": connector.connector_id,
                    "method": method,
                    "error": response["error"],
                    "stderr": stderr_output,
                    "command": cmd,
                }

            result = response.get("result")

            return {
                "ok": True,
                "connector_id": connector.connector_id,
                "method": method,
                "result": result,
                "stderr": stderr_output if isinstance(result, dict) and result.get("isError") else "",
                "command": cmd,
            }
        except FileNotFoundError:
            return {"ok": False, "connector_id": connector.connector_id, "error": f"Command not found: {command}"}
        except TimeoutError as exc:
            return {
                "ok": False,
                "connector_id": connector.connector_id,
                "error": str(exc),
                "stderr": _stderr_tail(2000),
                "command": cmd,
                "timed_out": True,
            }
        except Exception as exc:
            return {
                "ok": False,
                "connector_id": connector.connector_id,
                "error": str(exc),
                "stderr": _stderr_tail(2000),
                "command": cmd,
            }
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def _invoke_http(self, *, connector: MCPConnector, action: str, payload: str) -> Dict[str, Any]:
        url = str(connector.config.get("url", "")).strip()
        if not url:
            return {"ok": False, "connector_id": connector.connector_id, "error": "HTTP/SSE connector config requires 'url'"}
        try:
            method, params = self._parse_action_payload(action=action, payload=payload)
            rpc_id = self._next_rpc_id()
            data = json.dumps(self._rpc_request(rpc_id=rpc_id, method=method, params=params or None)).encode("utf-8")
            req = urllib.request.Request(
                url=url,
                data=data,
                method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            with urllib.request.urlopen(req, timeout=int(connector.config.get("timeout_seconds", 60))) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(body)
            if "error" in parsed:
                return {"ok": False, "connector_id": connector.connector_id, "method": method, "error": parsed["error"]}
            return {"ok": True, "connector_id": connector.connector_id, "method": method, "result": parsed.get("result")}
        except Exception as exc:
            return {"ok": False, "connector_id": connector.connector_id, "error": str(exc)}

    def invoke(self, *, connector_id: str, action: str, payload: str, sandbox_dir: Path) -> dict:
        connector = self.get(connector_id)
        if not connector.enabled:
            return {
                "ok": False,
                "error": f"Connector '{connector_id}' is disabled.",
                "connector_id": connector_id,
            }
        return self.probe(connector_id=connector_id, sandbox_dir=sandbox_dir, action=action, payload=payload)
