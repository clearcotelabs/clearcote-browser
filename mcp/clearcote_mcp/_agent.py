"""Which agent this server works for, in words its user knows: the app, and the chat or task. Shown in the browser
extension, where several agents can be connected at once and a login must go to the right one."""
from __future__ import annotations

import glob
import json
import os
import re

_APPS = {  # clientInfo.name -> what the app is called
    "claude-code": "Claude Code", "claude-ai": "Claude", "claude-desktop": "Claude",
    "codex-mcp-client": "Codex", "codex": "Codex", "cursor-vscode": "Cursor", "cursor": "Cursor",
    "visual-studio-code": "VS Code", "vscode": "VS Code", "windsurf-client": "Windsurf", "windsurf": "Windsurf",
    "gemini-cli-mcp-client": "Gemini CLI", "opencode": "OpenCode", "cline": "Cline", "zed": "Zed", "goose": "Goose",
}
_TAIL = 8 * 1024 * 1024  # of a long chat, the end is enough: Claude Code writes the title again as it goes
_titles: dict[tuple, str] = {}


def tidy(text, limit: int = 60) -> str:
    """One short line. The name can come from an agent, so nothing in it may pass for more than a name."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def app_name(client: dict | None) -> str:
    """From what the app says about itself when it connects; before that, from the environment it gave us."""
    if isinstance(client, dict) and (client.get("title") or client.get("name")):
        name = str(client.get("name") or "")
        known = _APPS.get(re.sub(r"[\s_]+", "-", name.lower()))
        return known or tidy(client.get("title") or name, 30)
    return "Claude Code" if os.environ.get("CLAUDECODE") else ""


def chat_title() -> str:
    """The title of the Claude Code chat that started this server, "" for other apps. Claude Code hands its servers the
    chat's id; the title is in that chat's own file on this computer."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", session):
        return ""
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        path = glob.glob(os.path.join(glob.escape(home), "projects", "*", session + ".jsonl"))[0]
        stat = os.stat(path)
        key = (path, stat.st_size, stat.st_mtime_ns)
        if key not in _titles:
            found = {}
            with open(path, "rb") as fh:
                fh.seek(max(0, stat.st_size - _TAIL))
                for line in fh:
                    if b'-title"' in line[:200]:
                        try:
                            row = json.loads(line)
                            found[row.get("type")] = row.get("customTitle") or row.get("aiTitle")
                        except (ValueError, AttributeError):
                            continue
            _titles.clear()
            _titles[key] = tidy(found.get("custom-title") or found.get("ai-title"))
        return _titles[key]
    except (OSError, IndexError):
        return ""


def folder() -> str:
    """The project folder's name; "" where an app starts its servers somewhere that says nothing."""
    here = os.path.abspath(os.getcwd())
    nowhere = {os.path.normcase(os.path.expanduser("~")), os.path.normcase(os.environ.get("SYSTEMROOT", "") or "/")}
    if os.path.normcase(here) in nowhere or os.path.normcase(os.path.basename(here)) == "system32":
        return ""
    return tidy(os.path.basename(here))
