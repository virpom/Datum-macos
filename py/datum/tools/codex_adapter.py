"""Команды и хуки Codex для сеанса в окне Datum."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

MCP_NAME = "datum_window"
MODULE = "datum.tools.codex_adapter"
ROLES = {"datum_critic": "critic.md", "datum_auditor": "auditor.md"}
HOOKS = {"SessionStart": "brief", "UserPromptSubmit": "prompt", "Stop": "stop", "PreToolUse": "guard"}
AUDIT = re.compile(r"(?:аудит\s+Datum|Datum\s+audit)(?:\s*:\s*(.{1,400}))?", re.IGNORECASE)
FRESH_REVIEW = ('Для независимой проверки запустите роль с чистым контекстом: '
                '`fork_turns="none"` в Codex или `fork_context=false`, если этот параметр доступен.')


def _toml(value) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"{_toml(key)}={_toml(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_toml(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _markdown(file: Path) -> tuple[str, str]:
    text = file.read_text(encoding="utf-8")
    front, separator, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not separator or not body.strip():
        raise ValueError(f"неполный файл {file.name}")
    return front, body.strip()


def _role_tools(front: str) -> set[str]:
    tools = next(line for line in front.splitlines() if line.startswith("tools:"))
    names = {name.strip().removeprefix("mcp__datum__")
             for name in tools.removeprefix("tools:").split(",")
             if name.strip().startswith("mcp__datum__")}
    names.discard("script_run")  # Произвольный код передаёт на проверку главный агент.
    names.add("project_brief")
    return {f"mcp__{MCP_NAME}__{name}" for name in names}


def _args(handshake: Path, plugin: Path) -> tuple[list[str], dict[str, str]]:
    flags: list[str] = []

    def config(key: str, value) -> None:
        flags.extend(("-c", f"{key}={_toml(value)}"))

    config(f"mcp_servers.{MCP_NAME}", {
        "command": sys.executable, "args": ["-I", "-m", "datum.cli", "mcp", "--stdio"],
        "env": {"DATUM_HANDSHAKE": str(handshake)},
        # Codex ждёт дольше HTTP-таймаута Datum (TIMEOUT_S=1800).
        "startup_timeout_sec": 30, "tool_timeout_sec": 1860,
    })
    _markdown(plugin / "skills" / "datum" / "SKILL.md")
    _markdown(plugin / "commands" / "audit.md")
    for role, file in ROLES.items():
        front, body = _markdown(plugin / "agents" / file)
        description = next(line.removeprefix("description: ").strip()
                           for line in front.splitlines() if line.startswith("description: "))
        tools = ", ".join(sorted(_role_tools(front)))
        instructions = (
            f"{body}\n\nВ этом сеансе используйте операции Datum из сервера {MCP_NAME}. "
            f"Разрешённые инструменты: {tools}. Используйте `project_brief` для сводки и "
            "предыдущего вердикта. Если нужны выдержки из файлов или `script_run`, "
            "обратитесь к главному агенту (`send_message`, цель `/root`). "
            "По завершении верните результат в финальном ответе субагента."
        )
        role_file = handshake.parent / f"{role}.toml"
        settings = {"name": role, "description": description, "developer_instructions": instructions}
        # Режим "x" — «только создать»: если файл остался от прошлого запуска
        # (оболочку убили, сеанс прервался), второй запуск падал с
        # FileExistsError и агент не стартовал вовсе. Перезаписываем: имя
        # файла уникально для сеанса (каталог рукопожатия), а старое
        # содержимое никому не нужно.
        with role_file.open("w", encoding="utf-8") as out:
            for key, value in settings.items():
                out.write(f"{key} = {_toml(value)}\n")
            out.write("\n[features]\nshell_tool = false\napps = false\nplugins = false\n"
                      "memories = false\nrequest_permissions_tool = false\n")
        config(f"agents.{role}", {"config_file": str(role_file), "description": description})

    commands = {}
    for event, action in HOOKS.items():
        command = shlex.join([sys.executable, "-I", "-m", MODULE, "hook", action,
                              str(handshake), str(plugin)])
        handler = {"type": "command", "command": command, "timeout": 15}
        if action == "brief":
            handler["additionalContextLimit"] = 0
        if action == "guard":
            handler["onFailure"] = "block"
        config(f"hooks.{event}", [{"hooks": [handler]}])
        commands[event] = command
    return flags, commands


async def _list_hooks(codex: str, flags: list[str], project: Path) -> list[dict]:
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        codex, *flags, "app-server", "--stdio", cwd=project,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=1024 * 1024,
    )
    assert proc.stdin is not None and proc.stdout is not None

    async def send(message: dict):
        proc.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        await proc.stdin.drain()

    async def request(id_: int, method: str, params: dict) -> dict:
        await send({"id": id_, "method": method, "params": params})
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if reply.get("id") == id_:
                if "error" in reply:
                    break
                return reply["result"]
        raise RuntimeError(f"Codex не ответил на {method}")

    try:
        async with asyncio.timeout(15):
            await request(0, "initialize", {
                "clientInfo": {"name": "datum", "version": "1"},
                "capabilities": {"experimentalApi": True},
            })
            await send({"method": "initialized"})
            result = await request(1, "hooks/list", {"cwds": [str(project)]})
            return result["data"][0]["hooks"]
    finally:
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2)
            except ProcessLookupError:
                await proc.wait()
            except TimeoutError:
                proc.kill()
                await proc.wait()


def _trust(entries: list[dict], commands: dict[str, str]) -> str:
    """Доверие только декларациям, которые Datum передал в этот процесс."""
    trusted = {}
    for event, command in commands.items():
        hooks = [h for h in entries
                 if h.get("source") == "sessionFlags" and h.get("command") == command
                 and h.get("eventName") == event[:1].lower() + event[1:]]
        if len(hooks) != 1 or not hooks[0].get("enabled"):
            raise RuntimeError(f"в Codex недоступен хук Datum {event}")
        hook = hooks[0]
        key = hook["key"]
        digest = hook["currentHash"]
        if (hook.get("sourcePath") != "/<session-flags>/config.toml"
                or not key.startswith("/<session-flags>/config.toml:")
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)):
            raise RuntimeError(f"неизвестный формат доверия хуку Datum {event}")
        trusted[key] = {"trusted_hash": digest}
    return "hooks.state=" + _toml(trusted)


def _hook(action: str, data: dict, root: Path, plugin: Path) -> dict | None:
    role = data.get("agent_type")
    if action == "guard":
        tool = data.get("tool_name")
        given = data.get("tool_input")
        if role not in ROLES:
            if (tool in ("collaborationspawn_agent", "spawn_agent") and isinstance(given, dict)
                    and given.get("agent_type") in ROLES):
                has_history = (given.get("fork_turns") != "none" if tool == "collaborationspawn_agent"
                               else given.get("fork_context") is True)
                if has_history:
                    return {"decision": "block", "reason": FRESH_REVIEW}
            return None
        # В хуках Codex склеивает пространство имён collaboration с именем операции.
        if tool == "collaborationsend_message" and isinstance(given, dict) and given.get("target") == "/root":
            return None
        front, _ = _markdown(plugin / "agents" / ROLES[role])
        target = given.get("project") if isinstance(given, dict) else None
        if (tool in _role_tools(front)
                and (target in (None, "") or isinstance(target, str) and
                     (root / Path(target).expanduser()).resolve() == root)):
            return None
        return {"decision": "block", "reason": "Проверяющему доступны операции Datum для проверки текущего проекта."}

    if (data.get("agent_id") or Path(data.get("cwd", "")).resolve() != root
            or not (root / "datum.toml").is_file()):
        return None

    if action == "brief":
        from datum.doc.brief import session_context

        _, skill = _markdown(plugin / "skills" / "datum" / "SKILL.md")
        references = plugin / "skills" / "datum" / "references"
        context = (f"{skill}\n\nПодробные справочники Datum лежат в {references}. "
                   "Для независимого аудита по просьбе пользователя используйте «Аудит Datum» "
                   "или «Аудит Datum: тема, тема». "
                   f"Критика и аудиторов запускайте субагентами соответствующей роли. {FRESH_REVIEW}\n\n"
                   + session_context(root, str(data.get("source", ""))))
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}

    from datum.doc import critic

    if action == "stop":
        return critic.gate_stop(root, codex=True)
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or prompt.lstrip().startswith(critic.CODEX_CONTINUATION):
        return None
    critic.gate_prompt(root, prompt)
    audit = AUDIT.fullmatch(prompt.strip())
    if not audit:
        return None
    _, workflow = _markdown(plugin / "commands" / "audit.md")
    context = workflow.replace("$ARGUMENTS", audit[1] or "")
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["launch", "hook"])
    parser.add_argument("command", help="путь к Codex или имя события")
    parser.add_argument("handshake", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args(argv)
    try:
        root = Path(json.loads(args.handshake.read_text(encoding="utf-8"))["project"]).resolve()
        if args.mode == "launch":
            import asyncio

            flags, commands = _args(args.handshake, args.plugin)
            entries = asyncio.run(_list_hooks(args.command, flags, root))
            flags.extend(("-c", _trust(entries, commands)))
            os.execv(args.command, [args.command, *flags])
        data = json.load(sys.stdin)
        result = _hook(args.command, data, root, args.plugin)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, StopIteration) as e:
        if args.mode == "launch":
            print(f"Не удалось запустить Codex с интеграцией Datum: {e}", file=sys.stderr)
            print("Интеграция проверена с Codex CLI 0.173.0.", file=sys.stderr)
            return 1
        print(f"Хук Codex в Datum ({args.command}): {type(e).__name__}", file=sys.stderr)
        return 1 if args.command == "guard" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
