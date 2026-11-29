"""Poll CNCF project repos for new issues and push an alert for the ones worth picking up.

Alert rule: new issue, open, not a PR, unassigned, no test/doc-ish label,
and the repo's primary language is in LANGS.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter
from datetime import datetime, timedelta, timezone

import requests
import yaml

LANDSCAPE = "https://raw.githubusercontent.com/cncf/landscape/master/landscape.yml"
MATURITY = {"graduated", "incubating"}   # add "sandbox" for more repos
LANGS = {"Go", "Java"}
SKIP_WORDS = {"test", "tests", "testing", "doc", "docs", "documentation"}
MAX_ALERTS_PER_RUN = 10
STATE = Path("state.json")
FMT = "%Y-%m-%dT%H:%M:%SZ"

GH = requests.Session()
GH.headers.update({
    "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
    "Accept": "application/vnd.github+json",
})
NTFY_TOPIC = os.environ["NTFY_TOPIC"]


# def cncf_repos():
#     text = requests.get(LANDSCAPE, timeout=120).text
#     data = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
#     repos = set()
#     for cat in data["landscape"]:
#         for sub in cat.get("subcategories", []):
#             for item in sub.get("items", []):
#                 if item.get("project") not in MATURITY:
#                     continue
#                 m = re.match(r"https://github\.com/([^/]+/[^/]+?)/?$", item.get("repo_url", ""))
#                 if m:
#                     repos.add(m.group(1))
#     return sorted(repos)

def cncf_repos():
    text = requests.get(LANDSCAPE, timeout=120).text
    data = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    repos = {}      # "owner/repo" -> (project name, maturity)
    skipped = []
    gh_re = r"https://github\.com/([^/]+/[^/]+?)/?$"

    for cat in data["landscape"]:
        for sub in cat.get("subcategories") or []:
            for item in sub.get("items") or []:
                maturity = item.get("project")
                if maturity not in MATURITY:
                    continue
                name = item.get("name")
                urls = [item.get("repo_url")]
                # some multi-repo projects list extra repos here
                urls += [r.get("repo_url") for r in item.get("additional_repos") or []]
                found = False
                for url in urls:
                    m = re.match(gh_re, url or "")
                    if m:
                        repos[m.group(1)] = (name, maturity)
                        found = True
                if not found:
                    skipped.append(f"{name} ({maturity}): repo_url={item.get('repo_url')}")

    print(f"=== {len(repos)} repos being checked ===")
    # for repo, (name, maturity) in sorted(repos.items(), key=lambda kv: (kv[1][1], kv[1][0] or "")):
    #     print(f"{maturity:<11} {name}  ->  {repo}")
    # print(f"=== {len(skipped)} projects skipped (no usable GitHub repo_url) ===")
    # for line in skipped:
    #     print(line)

    return sorted(repos)


def skipped_label(labels):
    for lab in labels:
        words = set(re.split(r"[^a-z]+", lab["name"].lower()))
        if words & SKIP_WORDS:
            return True
    return False


_lang_cache = {}


def repo_language(repo):
    if repo not in _lang_cache:
        r = GH.get(f"https://api.github.com/repos/{repo}", timeout=30)
        _lang_cache[repo] = r.json().get("language") if r.ok else None
    return _lang_cache[repo]


# def notify(repo, issue):
#     labels = ", ".join(l["name"] for l in issue["labels"]) or "no labels"
#     title = f"{repo}#{issue['number']}: {issue['title']}"
#     requests.post(
#         f"https://ntfy.sh/{NTFY_TOPIC}",
#         data=f"{labels}".encode(),
#         headers={
#             "Title": title.encode("ascii", "ignore").decode()[:200],
#             "Click": issue["html_url"],
#             "Tags": "bell",
#         },
#         timeout=30,
#     )


# def main():
#     run_started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

#     if not STATE.exists():
#         # First run: just set the baseline so we don't alert on the entire backlog.
#         STATE.write_text(json.dumps({"last_run": run_started}))
#         print("Initialised state; no alerts on first run.")
#         return
#     since = json.loads(STATE.read_text())["last_run"]

#     alerts = []
#     repos = cncf_repos()
#     print(f"Checking {len(repos)} repos since {since}")
#     for repo in repos:
#         r = GH.get(
#             f"https://api.github.com/repos/{repo}/issues",
#             params={"state": "open", "since": since, "sort": "created",
#                     "direction": "desc", "per_page": 50},
#             timeout=30,
#         )
#         if not r.ok:
#             print(f"! {repo}: HTTP {r.status_code}", file=sys.stderr)
#             continue
#         for issue in r.json():
#             if "pull_request" in issue:
#                 continue
#             if issue["created_at"] <= since:
#                 continue
#             if issue["assignees"] or skipped_label(issue["labels"]):
#                 continue
#             if repo_language(repo) not in LANGS:
#                 continue
#             alerts.append((repo, issue))

#     for repo, issue in alerts[:MAX_ALERTS_PER_RUN]:
#         notify(repo, issue)
#         print(f"ALERT {repo}#{issue['number']} {issue['title']}")
#     if len(alerts) > MAX_ALERTS_PER_RUN:
#         requests.post(f"https://ntfy.sh/{NTFY_TOPIC}",
#                       data=f"+{len(alerts) - MAX_ALERTS_PER_RUN} more new issues".encode(),
#                       timeout=30)

#     STATE.write_text(json.dumps({"last_run": run_started}))

def notify(repo, issue):
    labels = ", ".join(l["name"] for l in issue["labels"]) or "no labels"
    title = f"{repo}#{issue['number']}: {issue['title']}"
    r = requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=labels.encode(),
        headers={
            "Title": title.encode("ascii", "ignore").decode()[:200],
            "Click": issue["html_url"],
            "Tags": "bell",
        },
        timeout=30,
    )
    print(f"ntfy status {r.status_code}")


def main():
    now = datetime.now(timezone.utc)
    run_started = now.strftime(FMT)
    lookback = os.environ.get("LOOKBACK_HOURS")

    if lookback:
        # Debug mode: look back N hours, don't touch state.json
        since = (now - timedelta(hours=int(lookback))).strftime(FMT)
    elif not STATE.exists():
        STATE.write_text(json.dumps({"last_run": run_started}))
        print("Initialised state; no alerts on first run.")
        return
    else:
        since = json.loads(STATE.read_text())["last_run"]

    stats = Counter()
    alerts = []
    repos = cncf_repos()
    print(f"Checking {len(repos)} repos since {since}")
    for repo in repos:
        r = GH.get(
            f"https://api.github.com/repos/{repo}/issues",
            params={"state": "open", "since": since, "sort": "created",
                    "direction": "desc", "per_page": 50},
            timeout=30,
        )
        if not r.ok:
            stats["http_error"] += 1
            print(f"! {repo}: HTTP {r.status_code}", file=sys.stderr)
            continue
        for issue in r.json():
            if "pull_request" in issue:
                stats["pull_requests"] += 1
                continue
            if issue["created_at"] <= since:
                stats["created_before_window"] += 1
                continue
            stats["new_issues"] += 1
            if issue["assignees"]:
                stats["dropped_assigned"] += 1
                continue
            if skipped_label(issue["labels"]):
                stats["dropped_test_or_doc_label"] += 1
                continue
            if repo_language(repo) not in LANGS:
                stats["dropped_language"] += 1
                continue
            alerts.append((repo, issue))

    # print("Stats:", dict(stats))
    # for repo, issue in alerts[:MAX_ALERTS_PER_RUN]:
    #     notify(repo, issue)
    #     print(f"ALERT {repo}#{issue['number']} {issue['title']}")
    # if len(alerts) > MAX_ALERTS_PER_RUN:
    #     requests.post(f"https://ntfy.sh/{NTFY_TOPIC}",
    #                   data=f"+{len(alerts) - MAX_ALERTS_PER_RUN} more new issues".encode(),
    #                   timeout=30)

    print("Stats:", dict(stats))

    if alerts:
        for repo, issue in alerts[:MAX_ALERTS_PER_RUN]:
            notify(repo, issue)
            print(f"ALERT {repo}#{issue['number']} {issue['title']}")
        if len(alerts) > MAX_ALERTS_PER_RUN:
            requests.post(f"https://ntfy.sh/{NTFY_TOPIC}",
                          data=f"+{len(alerts) - MAX_ALERTS_PER_RUN} more new issues".encode(),
                          timeout=30)
    else:
        r = requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=f"Checked {len(repos)} repos since {since}. New issues: {stats['new_issues']}, matching: 0.".encode(),
            headers={"Title": "Issue check ran: 0 results", "Tags": "zzz", "Priority": "low"},
            timeout=30,
        )
        print(f"ntfy heartbeat status {r.status_code}")

    if not lookback:
        STATE.write_text(json.dumps({"last_run": run_started}))

if __name__ == "__main__":
    main()
