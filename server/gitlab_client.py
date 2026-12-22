import base64
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class GitLabError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def configuration(write=False):
    base = os.environ.get("GITLAB_URL", "").rstrip("/")
    project = os.environ.get("GITLAB_PROJECT", "").strip("/")
    read_token = os.environ.get("GITLAB_READ_TOKEN", "")
    write_token = os.environ.get("GITLAB_WRITE_TOKEN", "")
    token = write_token if write else read_token
    branch = os.environ.get("GITLAB_BRANCH", "main")
    directory = os.environ.get("GITLAB_SCRIPT_DIR", "scripts").strip("/")
    parsed = urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise GitLabError("Configure GITLAB_URL as an HTTPS GitLab URL.")
    if not project or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+", project):
        raise GitLabError("Configure GITLAB_PROJECT as a namespace/project path.")
    if any(part in (".", "..") for part in project.split("/")):
        raise GitLabError("GITLAB_PROJECT contains an invalid path.")
    if not directory or any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in directory.split("/")):
        raise GitLabError("Configure GITLAB_SCRIPT_DIR as a relative repository directory.")
    if not branch or any(char in branch for char in "\r\n"):
        raise GitLabError("Configure a valid GITLAB_BRANCH.")
    if not token or any(char in token for char in "\r\n"):
        raise GitLabError("Configure the required GitLab access token.")
    if read_token and write_token and read_token == write_token:
        raise GitLabError("Use separate GitLab read and write tokens.")
    return base, project, branch, directory, token


def request_api(suffix, *, write=False, data=None, query=None):
    base, project, _, _, token = configuration(write)
    url = f"{base}/api/v4/projects/{quote(project, safe='')}/{suffix}"
    if query:
        url += "?" + urlencode(query)
    headers = {"PRIVATE-TOKEN": token, "Accept": "application/json"}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with build_opener(NoRedirect()).open(req, timeout=10) as response:
            result = json.load(response)
            return result, response.headers
    except HTTPError as exc:
        if write and exc.code in (400, 409):
            raise GitLabError(f"GitLab rejected the commit (HTTP {exc.code}); the file may already exist or the branch may be protected.") from exc
        raise GitLabError(f"GitLab returned HTTP {exc.code}; check the project, branch, and token permissions.") from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise GitLabError("Could not reach GitLab or read its response. Check server configuration and logs.") from exc


def list_scripts():
    _, _, branch, directory, _ = configuration()
    scripts = []
    page = 1
    while True:
        data, headers = request_api("repository/tree", query={"ref": branch, "recursive": "true", "per_page": 100, "page": page})
        if not isinstance(data, list):
            raise GitLabError("GitLab returned an invalid repository listing.")
        for item in data:
            if isinstance(item, dict):
                path = item.get("path")
                if item.get("type") == "blob" and isinstance(path, str) and path.startswith(directory + "/") and path.lower().endswith(".ps1"):
                    scripts.append(path)
        next_page = headers.get("X-Next-Page", "")
        if not next_page:
            break
        if not next_page.isdigit() or int(next_page) <= page or int(next_page) > 100:
            raise GitLabError("GitLab returned an invalid or oversized repository listing.")
        page = int(next_page)
    return sorted(scripts)


def create_script(filename, content):
    _, _, branch, directory, _ = configuration(write=True)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,195}\.ps1", filename, re.IGNORECASE):
        raise ValueError("Use a .ps1 filename containing only letters, numbers, spaces, dots, underscores, or hyphens.")
    if not content:
        raise ValueError("The script must not be empty.")
    if len(content) > 1024 * 1024:
        raise ValueError("The script must be at most 1 MiB.")
    path = f"{directory}/{filename}"
    result, _ = request_api("repository/commits", write=True, data={
        "branch": branch,
        "commit_message": f"Add PowerShell script {filename}",
        "actions": [{"action": "create", "file_path": path, "encoding": "base64",
                     "content": base64.b64encode(content).decode("ascii")}],
    })
    if not isinstance(result, dict) or not re.fullmatch(r"[0-9a-fA-F]{40}", str(result.get("id", ""))):
        raise GitLabError("GitLab did not return a valid commit ID. Check the repository before retrying.")
    return path, result["id"]


def checkout_info(revision):
    base, project, branch, _, token = configuration()
    ref = revision or branch
    result, _ = request_api(f"repository/commits/{quote(ref, safe='')}")
    commit = result.get("id") if isinstance(result, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise GitLabError("GitLab did not return a valid commit ID.")
    return {"clone_url": f"{base}/{project}.git", "clone_username": "oauth2",
            "commit_hash": commit, "gitlab_token": token}
