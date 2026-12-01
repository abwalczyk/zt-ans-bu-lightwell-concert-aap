#!/usr/bin/env python3
"""Start one Build workflow execution for each affected application.

The inventory play writes the affected list to AFFECTED_APPS_FILE. This
process reads that list and posts one webhook per application. Build then
classifies that application on its own, so two applications in the same
package publication can take different routes.

Credentials come from the Automation Orchestrator credential injected into
the execution environment. Nothing in the summary file is a credential.
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

# The controller execution environment does not trust the demo route CA.
# Same choice as validate_certs: false on the Concert calls in this directory.
CONTEXT = ssl._create_unverified_context()

SUMMARY = "/tmp/lightwell-launch-summary.json"
AO_DEFAULT = (
    "https://automation-orchestrator-automation-orchestrator"
    ".apps.apd-rosa-demo.3ece.p1.openshiftapps.com"
)
WEBHOOK = "/api/v1/webhooks/eda/lightwell-application-build"


def write_summary(payload):
    with open(SUMMARY, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    print(json.dumps({k: payload[k] for k in ("ok", "launched", "applications")}))


def fail(message):
    write_summary({"ok": False, "launched": 0, "applications": [], "error": message})
    sys.exit(1)


def token(base):
    client_id = os.environ.get("AO_CLIENT_ID", "").strip()
    client_secret = os.environ.get("AO_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        fail("AO client credentials are not in the job environment")
    form = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode()
    request = urllib.request.Request(
        base.rstrip("/") + "/api/v1/auth/token",
        data=form,
        method="POST",
    )
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=30, context=CONTEXT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        fail(f"AO token request failed with HTTP {exc.code}")
    access = payload.get("access_token", "")
    if not access:
        fail("AO token response did not include an access token")
    return access


def post_webhook(base, access, body):
    request = urllib.request.Request(
        base.rstrip("/") + WEBHOOK,
        data=json.dumps(body).encode(),
        method="POST",
    )
    request.add_header("Authorization", "Bearer " + access)
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30, context=CONTEXT) as response:
            response.read()
            return response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read(180).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} for {body['target_app']}: {detail}") from exc


def main():
    path = os.environ.get("AFFECTED_APPS_FILE", "")
    parent = os.environ.get("PARENT_INCIDENT", "").strip()
    package_name = os.environ.get("PACKAGE_NAME", "").strip()
    package_version = os.environ.get("PACKAGE_VERSION", "").strip()
    if not path or not parent or not package_name or not package_version:
        fail("affected list, parent incident, package name, and version are required")
    with open(path, encoding="utf-8") as handle:
        affected = json.load(handle)
    if not isinstance(affected, list):
        fail("affected application list is not a list")

    base = os.environ.get("AO_URL", "").strip() or AO_DEFAULT
    access = token(base)
    launched = []
    for app in affected:
        name = (app.get("name") or "").strip()
        if not name:
            continue
        body = {
            "target_app": name,
            "package_name": package_name,
            "package_version": package_version,
            "previous_version": app.get("current_version") or "",
            "fixes_cve": os.environ.get("FIXES_CVE", ""),
            "severity": os.environ.get("SEVERITY", "") or "critical",
            "repository": app.get("repository") or os.environ.get("REPOSITORY", ""),
            "checksum": os.environ.get("CHECKSUM", ""),
            "artifact_id": os.environ.get("ARTIFACT_ID", ""),
            "artifact_url": os.environ.get("ARTIFACT_URL", ""),
            "event_source": "concert-inventory",
            "parent_incident": parent,
            "deployment_status": "",
        }
        post_webhook(base, access, body)
        launched.append(name)

    write_summary({"ok": True, "launched": len(launched), "applications": launched})


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - the job output is the summary file
        fail(str(exc))
