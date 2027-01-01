"""One-time local helper to generate YouTube OAuth token.json (and optionally
push it straight to the GitHub Actions YT_TOKEN secret via `gh`).

Run on your own computer (needs a browser for Google OAuth consent):
    pip install google-auth-oauthlib google-api-python-client
    python scripts/setup_youtube_token.py --client-secrets client_secrets.json --push-secret

Requests the three scopes used by this repository:
  - youtube.upload              (src/upload.py)
  - youtube.readonly            (src/upload.py, src/review.py)
  - youtube-analytics.readonly  (src/analytics.py)

Never prints token contents or secrets.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube-analytics.readonly",
]


def push_github_secret(token_path, repo="", secret_name="YT_TOKEN"):
    """Upload token_path contents to GitHub Actions secret via `gh`."""
    if not shutil.which("gh"):
        raise RuntimeError(
            "GitHub CLI (`gh`) is not installed. Copy the contents of "
            f"{token_path} into GitHub repo secrets as {secret_name} manually."
        )
    cmd = ["gh", "secret", "set", secret_name]
    if repo:
        cmd.extend(["-R", repo])
    with open(token_path, "rb") as fh:
        result = subprocess.run(cmd, stdin=fh, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"`gh secret set {secret_name}` exited with {result.returncode}.")
    print(f"Uploaded {secret_name} to GitHub Actions secrets.")


def generate_token(client_secrets_path, output_path):
    """Run local browser OAuth consent and write authorized-user JSON."""
    if not os.path.exists(client_secrets_path):
        raise SystemExit(
            f"ERROR: {client_secrets_path} not found. Download an OAuth Desktop "
            "App client JSON from Google Cloud Console first."
        )
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise SystemExit(
            "ERROR: google-auth-oauthlib is required. "
            "Run: pip install google-auth-oauthlib google-api-python-client"
        ) from exc

    flow = InstalledAppFlow.from_client_secrets_file(client_secrets_path, SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    raw = creds.to_json()
    data = json.loads(raw)
    if not data.get("refresh_token"):
        print(
            "WARNING: Google did not return a refresh_token. Revoke existing "
            "access in your Google account security settings and re-run.",
            file=sys.stderr,
        )
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(raw)
    print(f"Saved YouTube OAuth token to {output_path} (keep this file out of git).")
    print(
        "Tip: publish your OAuth consent screen to Production in Google Cloud "
        "Console so the refresh token does not expire after 7 days."
    )
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate YouTube OAuth token.json.")
    parser.add_argument(
        "--client-secrets",
        default="client_secrets.json",
        help="Path to downloaded Google Cloud OAuth Desktop App client JSON.",
    )
    parser.add_argument(
        "--output",
        default="token.json",
        help="Where to write the authorized-user JSON (gitignored).",
    )
    parser.add_argument(
        "--push-secret",
        action="store_true",
        help="Upload the generated token straight to GitHub secret YT_TOKEN via `gh`.",
    )
    parser.add_argument(
        "--repo",
        default="",
        help="Optional owner/repo for `gh secret set` (defaults to current repo).",
    )
    args = parser.parse_args(argv)
    generate_token(args.client_secrets, args.output)
    if args.push_secret:
        push_github_secret(args.output, repo=args.repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
