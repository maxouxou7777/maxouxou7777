#!/usr/bin/env python3
"""Count lines of code across GitHub repositories and render a dark SVG card.

Requires:
  - GH_TOKEN (or GITHUB_TOKEN as a fallback) in the environment
  - tokei available in PATH
  - git available in PATH
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

OWNER = "maxouxou7777"
PROFILE_REPO = f"{OWNER}/{OWNER}".lower()
API_URL = "https://api.github.com"
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "assets" / "loc-stats.svg"

# Directories / files that should never be counted as project source code.
EXCLUDE_PATTERNS = [
    ".git",
    "node_modules",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    ".output",
    "coverage",
    "vendor",
    "target",
    "__pycache__",
    ".venv",
    "venv",
    "*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "*.min.js",
    "*.min.css",
    "*.map",
]

# GitHub-dark friendly palette for the top languages.
ROW_COLORS = ["#58a6ff", "#f0883e", "#3fb950", "#bc8cff", "#f778ba"]
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"


def api_get_json(url: str, token: str) -> object:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "maxouxou7777-loc-stats",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def list_repositories(token: str) -> list[dict]:
    """Return repositories owned by OWNER, including private ones when allowed."""
    authenticated_owner = False
    try:
        user = api_get_json(f"{API_URL}/user", token)
        if isinstance(user, dict):
            authenticated_owner = str(user.get("login", "")).lower() == OWNER.lower()
    except urllib.error.HTTPError as exc:
        # Installation tokens (github.token) cannot call /user; fall back to the
        # public user endpoint in that case.
        if exc.code not in (401, 403):
            raise
    except urllib.error.URLError as exc:
        raise RuntimeError("Unable to reach the GitHub API.") from exc

    if authenticated_owner:
        endpoint = f"{API_URL}/user/repos"
        base_params = {"affiliation": "owner", "visibility": "all", "sort": "full_name"}
    else:
        endpoint = f"{API_URL}/users/{urllib.parse.quote(OWNER)}/repos"
        base_params = {"type": "owner", "sort": "full_name"}

    repositories: list[dict] = []
    seen: set[str] = set()
    page = 1
    while True:
        query = urllib.parse.urlencode({**base_params, "per_page": 100, "page": page})
        try:
            batch = api_get_json(f"{endpoint}?{query}", token)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"GitHub API request failed (HTTP {exc.code}).") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Unable to reach the GitHub API.") from exc

        if not isinstance(batch, list) or not batch:
            break

        for repo in batch:
            if not isinstance(repo, dict):
                continue
            full_name = str(repo.get("full_name", ""))
            key = full_name.lower()
            if not key or key in seen:
                continue
            seen.add(key)
            if repo.get("fork"):
                continue
            if key == PROFILE_REPO:
                continue
            if repo.get("disabled"):
                continue
            repositories.append(repo)

        if len(batch) < 100:
            break
        page += 1

    return repositories


def git_env_with_token(token: str) -> dict[str, str]:
    """Build a git environment that authenticates without putting the token in argv."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    credentials = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
    env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {credentials}"
    return env


def clone_repository(full_name: str, index: int, workdir: Path, git_env: dict[str, str]) -> Path | None:
    destination = workdir / f"repo-{index}"
    url = f"https://github.com/{full_name}.git"
    command = [
        "git",
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--quiet",
        "--no-tags",
        url,
        str(destination),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
            env=git_env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None

    if result.returncode != 0 or not destination.is_dir():
        return None
    return destination


def count_with_tokei(repository_path: Path) -> dict[str, int] | None:
    command = ["tokei", "--output", "json"]
    for pattern in EXCLUDE_PATTERNS:
        command.extend(["--exclude", pattern])
    command.append(str(repository_path))

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None

    if result.returncode != 0:
        return None

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    languages: dict[str, int] = {}
    if not isinstance(data, dict):
        return languages
    for language, stats in data.items():
        if language == "Total" or not isinstance(stats, dict):
            continue
        code = stats.get("code", 0)
        if isinstance(code, int) and code > 0:
            languages[language] = code
    return languages


def render_svg(
    total_code: int,
    top_languages: list[tuple[str, int]],
    repository_count: int,
    language_count: int,
) -> str:
    total_text = f"{total_code:,}"
    language_names = ", ".join(name for name, _ in top_languages[:5]) or "none"

    rows: list[str] = []
    if top_languages:
        for index, (language, code) in enumerate(top_languages[:5]):
            y = 80 + index * 26
            percentage = (code / total_code * 100.0) if total_code else 0.0
            display_name = language if len(language) <= 16 else language[:15] + "…"
            color = ROW_COLORS[index % len(ROW_COLORS)]
            rows.append(
                f'  <circle cx="256" cy="{y - 4}" r="4" fill="{color}"/>\n'
                f'  <text x="268" y="{y}" font-family="{FONT}" font-size="13" '
                f'font-weight="500" fill="#c9d1d9">{escape(display_name)}</text>\n'
                f'  <text x="475" y="{y}" text-anchor="end" font-family="{FONT}" '
                f'font-size="12" font-weight="600" fill="#e6edf3">{percentage:.1f}%</text>'
            )
    else:
        rows.append(
            f'  <text x="256" y="88" font-family="{FONT}" font-size="12" '
            f'fill="#8b949e">No data available</text>'
        )

    repo_label = "repository" if repository_count == 1 else "repositories"
    language_label = "language" if language_count == 1 else "languages"

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="495" height="210" '
        'viewBox="0 0 495 210" role="img" aria-labelledby="loc-title loc-desc">\n'
        '  <title id="loc-title">Lines of Code</title>\n'
        f'  <desc id="loc-desc">{escape(total_text)} total lines of code across '
        f'{repository_count} {repo_label}. Top languages: {escape(language_names)}.</desc>\n'
        '  <rect x="0.5" y="0.5" width="494" height="209" rx="10" '
        'fill="#0d1117" stroke="#30363d" stroke-width="1"/>\n'
        '  <rect x="20" y="20" width="4" height="18" rx="2" fill="#f0883e"/>\n'
        f'  <text x="33" y="34" font-family="{FONT}" font-size="16" '
        'font-weight="600" fill="#f0f6fc">Lines of Code</text>\n'
        f'  <text x="475" y="34" text-anchor="end" font-family="{FONT}" '
        f'font-size="11" fill="#8b949e">@{escape(OWNER)}</text>\n'
        '  <line x1="20" y1="50" x2="475" y2="50" stroke="#21262d" stroke-width="1"/>\n'
        f'  <text x="20" y="98" font-family="{FONT}" font-size="36" '
        f'font-weight="700" fill="#58a6ff">{escape(total_text)}</text>\n'
        f'  <text x="20" y="120" font-family="{FONT}" font-size="12" '
        'fill="#8b949e">total lines of code</text>\n'
        f'  <text x="20" y="142" font-family="{FONT}" font-size="12" '
        f'fill="#8b949e">{repository_count} {repo_label} · {language_count} {language_label}</text>\n'
        '  <line x1="232" y1="66" x2="232" y2="186" stroke="#21262d" stroke-width="1"/>\n'
        + "\n".join(rows)
        + "\n</svg>\n"
    )


def main() -> int:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Error: GH_TOKEN (or GITHUB_TOKEN) environment variable is not set.", file=sys.stderr)
        return 1

    if shutil.which("tokei") is None:
        print("Error: tokei is not installed or not in PATH.", file=sys.stderr)
        return 1

    print(f"Fetching repositories for {OWNER}...")
    try:
        repositories = list_repositories(token)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Found {len(repositories)} repositories after excluding forks and the profile repository.")

    totals: dict[str, int] = defaultdict(int)
    analyzed_repositories = 0
    git_env = git_env_with_token(token)

    with tempfile.TemporaryDirectory(prefix="loc-stats-") as tmp:
        workdir = Path(tmp)
        total_to_process = len(repositories)
        for index, repo in enumerate(repositories, start=1):
            full_name = str(repo.get("full_name", ""))
            if not full_name:
                continue
            if int(repo.get("size") or 0) == 0:
                print(f"[{index}/{total_to_process}] Skipping an empty repository.")
                continue

            print(f"[{index}/{total_to_process}] Cloning and counting...")
            repo_path = clone_repository(full_name, index, workdir, git_env)
            if repo_path is None:
                print(f"[{index}/{total_to_process}] Warning: could not clone a repository; skipping.")
                continue

            counts = count_with_tokei(repo_path)
            if counts is None:
                print(f"[{index}/{total_to_process}] Warning: tokei failed on a repository; skipping.")
                continue

            analyzed_repositories += 1
            for language, code in counts.items():
                totals[language] += code

            # Remove the clone right away to keep temporary disk usage low.
            shutil.rmtree(repo_path, ignore_errors=True)

    total_code = sum(totals.values())
    top_languages = sorted(totals.items(), key=lambda item: (-item[1], item[0].lower()))[:5]
    svg = render_svg(total_code, top_languages, analyzed_repositories, len(totals))

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(svg)

    print(
        f"Done: {total_code:,} lines of code across {analyzed_repositories} repositories "
        f"({len(totals)} languages)."
    )
    print(f"Wrote {OUTPUT_PATH.relative_to(Path.cwd()) if OUTPUT_PATH.is_relative_to(Path.cwd()) else OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
