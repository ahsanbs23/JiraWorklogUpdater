import argparse
import os
import sys
from collections import Counter

from jira_worklog_report import JiraError, check_credentials, jira, resolve_account_id

# ================= CONFIG =================
DONE_UNRESOLVED_PROJECT = os.getenv("DONE_UNRESOLVED_PROJECT", "")      # e.g. IOIA
DONE_UNRESOLVED_ASSIGNEES = os.getenv("DONE_UNRESOLVED_ASSIGNEES", "")  # comma-separated, optional
# ==========================================


def build_jql(project, account_ids):
    jql = "statusCategory = Done AND resolution = Unresolved"
    if project:
        jql = f'project = "{project}" AND {jql}'
    if account_ids:
        jql += " AND assignee in (" + ", ".join(f'"{a}"' for a in account_ids) + ")"
    return jql + " ORDER BY assignee, updated DESC"


def find_issues(jql):
    issues, token = [], None
    while True:
        body = {"jql": jql, "fields": ["summary", "status", "issuetype", "assignee", "updated"], "maxResults": 100}
        if token:
            body["nextPageToken"] = token
        data = jira("POST", "/rest/api/3/search/jql", json=body).json()
        for i in data["issues"]:
            f = i["fields"]
            issues.append((i["key"], f["status"]["name"], f["issuetype"]["name"],
                           (f.get("assignee") or {}).get("displayName", "Unassigned"),
                           f["updated"][:10], f.get("summary") or ""))
        token = data.get("nextPageToken")
        if not token:
            return issues


def get_resolution(name):
    resolutions = jira("GET", "/rest/api/3/resolution").json()
    for r in resolutions:
        if r["name"].lower() == name.lower():
            return {"id": r["id"]}
    raise JiraError(f"No resolution named '{name}'. Available: {', '.join(r['name'] for r in resolutions)}")


def set_resolution(key, resolution):
    """Set the resolution by editing the issue; if the edit screen lacks the field, use a
    transition back into the same status whose screen has it. Returns how it was done."""
    try:
        jira("PUT", f"/rest/api/3/issue/{key}", json={"fields": {"resolution": resolution}})
        return "edit"
    except JiraError as edit_error:
        status_id = jira("GET", f"/rest/api/3/issue/{key}", params={"fields": "status"}).json()["fields"]["status"]["id"]
        transitions = jira("GET", f"/rest/api/3/issue/{key}/transitions",
                           params={"expand": "transitions.fields"}).json()["transitions"]
        for t in transitions:
            if t["to"]["id"] == status_id and "resolution" in t.get("fields", {}):
                jira("POST", f"/rest/api/3/issue/{key}/transitions",
                     json={"transition": {"id": t["id"]}, "fields": {"resolution": resolution}})
                return f"transition '{t['name']}'"
        raise JiraError(f"Resolution is not editable and no transition back to the same status sets it "
                        f"(edit said: {edit_error})")


def resolve_all(issues, resolution_name, limit):
    resolution = get_resolution(resolution_name)
    targets = issues[:limit] if limit else issues
    done, failed = 0, []
    for n, (key, *_) in enumerate(targets, 1):
        try:
            how = set_resolution(key, resolution)
            done += 1
            print(f"✅ [{n}/{len(targets)}] {key} → {resolution_name} ({how})")
        except JiraError as e:
            failed.append(key)
            print(f"❌ [{n}/{len(targets)}] {key}: {e}")
    print(f"\n✅ {done} resolved, ❌ {len(failed)} failed")
    if failed:
        print(f"   Failed: {', '.join(failed)}")


def main():
    p = argparse.ArgumentParser(description="List issues whose status is Done but whose resolution is Unresolved. "
                                            "Read-only unless --resolve is given.")
    p.add_argument("--project", default=DONE_UNRESOLVED_PROJECT,
                   help="Project key (DONE_UNRESOLVED_PROJECT; default: all projects)")
    p.add_argument("--assignees", default=DONE_UNRESOLVED_ASSIGNEES,
                   help="Comma-separated emails / names (DONE_UNRESOLVED_ASSIGNEES; default: everyone)")
    p.add_argument("--resolve", action="store_true", help="Set the resolution on every listed issue")
    p.add_argument("--resolution", default="Done", help="Resolution to set with --resolve (default: Done)")
    p.add_argument("--limit", type=int, help="With --resolve, only change the first N issues (to try it out)")
    p.add_argument("--yes", action="store_true", help="With --resolve, skip the confirmation prompt")
    args = p.parse_args()

    people = [e.strip() for e in args.assignees.split(",") if e.strip()]
    try:
        print(f"🔑 Logged in as {check_credentials()}")
        account_ids = [resolve_account_id(person)[0] for person in people]
        jql = build_jql(args.project, account_ids)
        print(f"🔎 {jql}\n")
        issues = find_issues(jql)
    except JiraError as e:
        sys.exit(f"❌ {e}")

    if not issues:
        print("✅ No Done issues without a resolution")
        return

    key_w = max(len(i[0]) for i in issues)
    status_w = max(len(i[1]) for i in issues)
    type_w = max(len(i[2]) for i in issues)
    assignee_w = max(len(i[3]) for i in issues)
    for key, status, issue_type, assignee, updated, summary in issues:
        print(f"{key:<{key_w}}  {status:<{status_w}}  {issue_type:<{type_w}}  {assignee:<{assignee_w}}  "
              f"{updated}  {summary[:70]}")

    print(f"\n⚠️ {len(issues)} Done issues with resolution Unresolved")
    for assignee, count in Counter(i[3] for i in issues).most_common():
        print(f"   {count:>4}  {assignee}")

    if not args.resolve:
        return
    count = min(args.limit, len(issues)) if args.limit else len(issues)
    if not args.yes:
        answer = input(f"\nSet resolution '{args.resolution}' on {count} issues? Type yes to continue: ")
        if answer.strip().lower() != "yes":
            sys.exit("Cancelled, nothing changed")
    try:
        resolve_all(issues, args.resolution, args.limit)
    except JiraError as e:
        sys.exit(f"❌ {e}")


if __name__ == "__main__":
    main()
