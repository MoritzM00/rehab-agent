"""Run the official local CLI without reading its credentials."""

import json
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .trial import QUESTIONS, Trial


def run_codex(root: Path, topic: str, model: str, timeout: int) -> Trial:
    trial = Trial(root, topic, "codex", model)
    prompt = f"""Research {topic}. {QUESTIONS}
Use live web search only. Do not use shell, files, apps or other tools.
Return only a standalone Markdown report with a linked bibliography. No follow-up.
Keep it concise (about 1800 words)."""
    trial.write("prompt.md", prompt)
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "CODEX_HOME", "LANG", "TMPDIR")
        if k in os.environ
    }
    start = time.monotonic()
    try:
        with TemporaryDirectory() as work:
            login = subprocess.run(
                ["codex", "login", "status"],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if login.returncode or "Logged in using ChatGPT" not in login.stdout + login.stderr:
                trial.info["status"] = "chatgpt_login_required"
                return trial
            result = subprocess.run(
                [
                    "codex",
                    "exec",
                    "--json",
                    "--ephemeral",
                    "--ignore-user-config",
                    "--no-read-memories",
                    "--no-subagents",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    "--web-search",
                    "live",
                    "--model",
                    model,
                    "-",
                ],
                input=prompt,
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        body = ""
        searches = 0
        usage = None
        completed = False
        for line in result.stdout.splitlines():
            event = json.loads(line)
            if event["type"] == "turn.completed":
                completed = True
                usage = event.get("usage")
            if event["type"] == "item.completed":
                item = event["item"]
                if item["type"] == "agent_message":
                    body = item["text"].strip()
                if item["type"] == "web_search":
                    searches += 1
        trial.info.update(usage=usage, search_events=searches, exit_code=result.returncode)
        if result.returncode or not completed or not body:
            trial.info["status"] = "cli_error"
        else:
            trial.write("report.md", body + "\n")
            trial.info["status"] = "completed" if searches else "search_unconfirmed"
    except subprocess.TimeoutExpired:
        trial.info["status"] = "timeout"
    except OSError:
        trial.info["status"] = "execution_error"
    except (ValueError, KeyError, TypeError, AttributeError):
        trial.info["status"] = "invalid_events"
    finally:
        trial.info["elapsed_seconds"] = round(time.monotonic() - start, 2)
        trial.save()
    return trial
