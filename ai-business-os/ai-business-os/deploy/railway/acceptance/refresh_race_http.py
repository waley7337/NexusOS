"""SEC-1 over HTTP: two concurrent /auth/refresh calls with the same refresh
token must never yield two refresh tokens that both keep working.
(The in-process original is ~/Projects/.nexus-verify-tools/sec1_race.py; this
variant needs no database access, so it runs against a deployed API.)

  python3 refresh_race_http.py https://<api> --register      # staging: creates a throwaway company
  ACCEPT_SLUG=.. ACCEPT_EMAIL=.. ACCEPT_PASSWORD_FILE=~/.nexusos-secrets/accept-pw \
      python3 refresh_race_http.py https://<api>             # production: existing acceptance account
Stdlib only. Keeps under the per-IP auth.refresh limit (30/min) by default.
"""
import argparse, concurrent.futures as cf, json, os, sys, time, urllib.error, urllib.request, uuid


def call(base, path, body):
    req = urllib.request.Request(base + "/api/v1" + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def tokens(payload):
    d = payload.get("data") or {}
    return d.get("tokens") or d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base"); ap.add_argument("--register", action="store_true"); ap.add_argument("--trials", type=int, default=6)
    a = ap.parse_args(); base = a.base.rstrip("/")
    pw = "Str0ng!Passw0rd-" + uuid.uuid4().hex[:8]
    if a.register:
        email = f"race-{uuid.uuid4().hex[:8]}@example.com"
        s, d = call(base, "/auth/register", {"companyName": f"Race Acceptance {email[5:13]}", "firstName": "R",
                                             "lastName": "T", "email": email, "password": pw})
        assert s in (200, 201), f"register -> {s}"
        slug = (d["data"].get("user") or {}).get("companySlug") or (d["data"].get("company") or {}).get("slug")
    else:
        email, slug = os.environ["ACCEPT_EMAIL"], os.environ["ACCEPT_SLUG"]
        pw = open(os.path.expanduser(os.environ["ACCEPT_PASSWORD_FILE"])).read().strip()
        s, d = call(base, "/auth/login", {"companySlug": slug, "email": email, "password": pw})
        assert s == 200, f"login -> {s}"
    token = tokens(d)["refreshToken"]
    pairs, double_usable = {}, 0
    for i in range(a.trials):
        with cf.ThreadPoolExecutor(2) as ex:
            r1, r2 = ex.map(lambda _: call(base, "/auth/refresh", {"refreshToken": token}), range(2))
        key = f"{r1[0]}/{r2[0]}"; pairs[key] = pairs.get(key, 0) + 1
        new = [tokens(r[1])["refreshToken"] for r in (r1, r2) if r[0] == 200]
        if len(new) == 2:
            c1, c2 = call(base, "/auth/refresh", {"refreshToken": new[0]}), call(base, "/auth/refresh", {"refreshToken": new[1]})
            if c1[0] == 200 and c2[0] == 200:
                double_usable += 1
            token = tokens(c2[1])["refreshToken"] if c2[0] == 200 else None
        else:
            token = new[0] if new else None
        if token is None:  # family revoked as designed: sign in again
            s, d = call(base, "/auth/login", {"companySlug": slug, "email": email, "password": pw})
            assert s == 200, f"re-login -> {s} (rate limit? wait 60 s)"
            token = tokens(d)["refreshToken"]
        time.sleep(1)
    print("status pairs:", pairs)
    print("trials where both rotated tokens stayed usable:", double_usable)
    print("PASS" if double_usable == 0 and any(k.count("200") == 1 for k in pairs) else "FAIL")
    sys.exit(0 if double_usable == 0 else 1)


main()
