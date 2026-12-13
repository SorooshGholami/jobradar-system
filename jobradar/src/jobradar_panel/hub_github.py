"""GitHub REST API client, recruiter portfolio audit, local cache, and repo-to-job matcher.

Public read access works without a token (60 req/hr). Setting GITHUB_TOKEN in
~/.config/jobradar/.env unlocks private repos and write operations (create, edit,
archive, delete). All HTTP calls use stdlib urllib so no extra dependency is needed.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

API_BASE = "https://api.github.com"
USER_AGENT = "JobRadar-CareerHub/1.0"
TIMEOUT_SECONDS = 15

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+.#/-]{1,}", re.IGNORECASE)
_STOPWORDS = {
    "of", "to", "in", "on", "at", "by", "as", "an", "is", "or", "be", "we", "up",
    "no", "so", "it", "my", "do", "if", "us", "am", "via", "per", "out", "new",
    "and", "the", "for", "with", "from", "that", "this", "into", "over", "using",
    "your", "our", "you", "are", "all", "can", "will", "not", "but", "have", "has",
    "was", "were", "its", "job", "role", "team", "work", "engineer", "developer",
    "system", "systems", "project", "app", "application", "service", "tool", "tools",
    "personal", "collection", "send", "based", "real", "time", "file", "text",
}


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def github_username_from_profile(profile) -> str:
    """Extract GitHub username from profile.quick_copy['GitHub'] when present."""
    quick = getattr(profile, "quick_copy", None) or {}
    for key, value in quick.items():
        if key.strip().lower() == "github" and value:
            raw = value.strip()
            if raw.startswith(("http://", "https://")):
                parts = [p for p in urlparse(raw).path.split("/") if p]
                if parts:
                    return parts[0]
            elif "/" not in raw and " " not in raw:
                return raw.lstrip("@")
    return ""


def github_token() -> str:
    return (os.environ.get("GITHUB_TOKEN") or "").strip()


def cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / "github_repos.json"


def load_cached_repos(data_dir: Path) -> dict[str, Any]:
    path = cache_path(data_dir)
    if not path.exists():
        return {"username": "", "fetched_at": "", "authenticated": False, "repos": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("repos"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"username": "", "fetched_at": "", "authenticated": False, "repos": []}


def save_cached_repos(data_dir: Path, payload: dict[str, Any]) -> None:
    path = cache_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _request_json(
    method: str,
    endpoint: str,
    *,
    token: str = "",
    body: dict[str, Any] | None = None,
    opener=urlopen,
) -> Any:
    url = endpoint if endpoint.startswith("http") else f"{API_BASE}{endpoint}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with opener(req, timeout=TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", "replace").strip()
            return json.loads(raw) if raw else None
    except HTTPError as exc:
        detail = ""
        try:
            err_body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = err_body.get("message") or ""
        except Exception:
            detail = str(exc)
        raise GitHubError(f"GitHub API {exc.code}: {detail}".strip(), status=exc.code) from exc
    except URLError as exc:
        raise GitHubError(f"GitHub network error: {exc.reason}") from exc


def normalize_repo(raw: dict[str, Any]) -> dict[str, Any]:
    owner = (raw.get("owner") or {}).get("login") or ""
    return {
        "name": str(raw.get("name") or ""),
        "full_name": str(raw.get("full_name") or (f"{owner}/{raw.get('name')}" if owner else raw.get("name") or "")),
        "owner": owner,
        "html_url": str(raw.get("html_url") or ""),
        "description": str(raw.get("description") or "").strip(),
        "homepage": str(raw.get("homepage") or "").strip(),
        "language": str(raw.get("language") or "").strip(),
        "topics": [str(t).strip() for t in (raw.get("topics") or []) if str(t).strip()],
        "private": bool(raw.get("private")),
        "fork": bool(raw.get("fork")),
        "archived": bool(raw.get("archived")),
        "stars": int(raw.get("stargazers_count") or 0),
        "forks": int(raw.get("forks_count") or 0),
        "size_kb": int(raw.get("size") or 0),
        "default_branch": str(raw.get("default_branch") or "main"),
        "pushed_at": str(raw.get("pushed_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
    }


def fetch_repos(username: str, *, token: str = "", opener=urlopen) -> dict[str, Any]:
    """Fetch repos for username (or authenticated user when token is set)."""
    tok = token.strip()
    if tok:
        raw_list = _request_json(
            "GET",
            "/user/repos?per_page=100&sort=updated&affiliation=owner",
            token=tok,
            opener=opener,
        )
    else:
        user = username.strip()
        if not user:
            raise GitHubError("No GitHub username configured in profile.yaml quick_copy")
        raw_list = _request_json(
            "GET",
            f"/users/{quote(user, safe='')}/repos?per_page=100&sort=updated&type=owner",
            opener=opener,
        )
    repos = [normalize_repo(item) for item in (raw_list or []) if isinstance(item, dict)]
    resolved_user = username.strip() or (repos[0]["owner"] if repos else "")
    return {
        "username": resolved_user,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "authenticated": bool(tok),
        "repos": repos,
    }


def create_repo(
    name: str,
    *,
    description: str = "",
    private: bool = False,
    auto_init: bool = True,
    topics: list[str] | None = None,
    token: str = "",
    opener=urlopen,
) -> dict[str, Any]:
    tok = token.strip() or github_token()
    if not tok:
        raise GitHubError("Set GITHUB_TOKEN in ~/.config/jobradar/.env to create repositories")
    clean_name = name.strip()
    if not clean_name:
        raise GitHubError("Repository name is required")
    created = _request_json(
        "POST",
        "/user/repos",
        token=tok,
        body={
            "name": clean_name,
            "description": description.strip(),
            "private": bool(private),
            "auto_init": bool(auto_init),
        },
        opener=opener,
    )
    repo = normalize_repo(created or {})
    clean_topics = _clean_topics(topics or [])
    if clean_topics and repo["owner"] and repo["name"]:
        _request_json(
            "PUT",
            f"/repos/{quote(repo['owner'], safe='')}/{quote(repo['name'], safe='')}/topics",
            token=tok,
            body={"names": clean_topics},
            opener=opener,
        )
        repo["topics"] = clean_topics
    return repo


def update_repo(
    owner: str,
    name: str,
    *,
    description: str | None = None,
    homepage: str | None = None,
    private: bool | None = None,
    archived: bool | None = None,
    topics: list[str] | None = None,
    token: str = "",
    opener=urlopen,
) -> dict[str, Any]:
    tok = token.strip() or github_token()
    if not tok:
        raise GitHubError("Set GITHUB_TOKEN in ~/.config/jobradar/.env to update repositories")
    patch: dict[str, Any] = {}
    if description is not None:
        patch["description"] = description.strip()
    if homepage is not None:
        patch["homepage"] = homepage.strip()
    if private is not None:
        patch["private"] = bool(private)
    if archived is not None:
        patch["archived"] = bool(archived)
    updated = _request_json(
        "PATCH",
        f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}",
        token=tok,
        body=patch,
        opener=opener,
    )
    repo = normalize_repo(updated or {})
    if topics is not None:
        clean_topics = _clean_topics(topics)
        _request_json(
            "PUT",
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/topics",
            token=tok,
            body={"names": clean_topics},
            opener=opener,
        )
        repo["topics"] = clean_topics
    return repo


def delete_repo(owner: str, name: str, *, confirm_name: str, token: str = "", opener=urlopen) -> None:
    tok = token.strip() or github_token()
    if not tok:
        raise GitHubError("Set GITHUB_TOKEN in ~/.config/jobradar/.env to delete repositories")
    if confirm_name.strip() != name.strip():
        raise GitHubError("Confirmation name does not match repository name")
    _request_json(
        "DELETE",
        f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}",
        token=tok,
        opener=opener,
    )


def _clean_topics(topics: list[str]) -> list[str]:
    out: list[str] = []
    for raw in topics:
        slug = re.sub(r"[^a-z0-9-]+", "-", raw.strip().lower()).strip("-")
        if slug and slug not in out:
            out.append(slug)
    return out[:20]


def audit_repo(repo: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Recruiter-readiness audit for one repository. Returns score (0..100) and issues."""
    issues: list[str] = []
    score = 100
    if repo.get("archived"):
        issues.append("Archived")
        score -= 20
    if not (repo.get("description") or "").strip():
        issues.append("Missing description")
        score -= 30
    elif len(repo["description"].strip()) < 20:
        issues.append("Very short description")
        score -= 10
    if not (repo.get("topics") or []):
        issues.append("No topics/tags")
        score -= 20
    if int(repo.get("size_kb") or 0) <= 0:
        issues.append("Empty repo (no files)")
        score -= 35
    if repo.get("fork"):
        issues.append("Fork (less weight than original work)")
        score -= 15
    pushed = (repo.get("pushed_at") or "")[:10]
    if pushed:
        try:
            ref = (now or datetime.now(timezone.utc)).date()
            age_days = (ref - datetime.fromisoformat(pushed).date()).days
            if age_days > 365:
                issues.append(f"Untouched {age_days // 30} mo")
                score -= 10
        except ValueError:
            pass
    score = max(0, min(100, score))
    level = "ready" if score >= 80 else ("polish" if score >= 50 else "weak")
    return {"score": score, "level": level, "issues": issues}


def _tokens(text: str) -> set[str]:
    out = set()
    for match in _TOKEN_RE.findall((text or "").lower()):
        clean = match.strip(".,:/-")
        if len(clean) >= 2 and clean not in _STOPWORDS:
            out.add(clean)
    return out


def match_repos_for_job(job: dict[str, Any], repos: list[dict[str, Any]], *, limit: int = 3) -> list[dict[str, Any]]:
    """Rank the user's non-archived repos by relevance to one JobRadar job."""
    if not repos:
        return []
    llm = job.get("llm") or {}
    rules = job.get("rules") or {}
    skills = list(llm.get("matched_skills") or rules.get("matched_skills") or [])
    skill_tokens = _tokens(" ".join(str(s) for s in skills))
    title_tokens = _tokens(str(job.get("title") or ""))
    desc_tokens = _tokens(str(job.get("description") or "")[:3000])

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for repo in repos:
        if repo.get("archived"):
            continue
        repo_text = " ".join([
            repo.get("name") or "",
            repo.get("description") or "",
            repo.get("language") or "",
            " ".join(repo.get("topics") or []),
        ])
        repo_tokens = _tokens(repo_text)
        if not repo_tokens:
            continue
        skill_hits = sorted(repo_tokens & skill_tokens)
        title_hits = sorted(repo_tokens & title_tokens)
        desc_hits = sorted((repo_tokens & desc_tokens) - set(skill_hits) - set(title_hits))
        points = len(skill_hits) * 4 + len(title_hits) * 3 + min(len(desc_hits), 5)
        if points <= 0:
            continue
        if not repo.get("fork"):
            points += 2
        if not repo.get("private"):
            points += 1
        reasons = list(dict.fromkeys([*skill_hits, *title_hits, *desc_hits[:3]]))[:6]
        ranked.append((points, int(repo.get("stars") or 0), {**repo, "match_score": points, "matched_terms": reasons}))

    ranked.sort(key=lambda item: (item[0], item[1], item[2].get("pushed_at") or ""), reverse=True)
    return [item[2] for item in ranked[:limit]]
