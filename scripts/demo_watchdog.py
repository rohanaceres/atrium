#!/usr/bin/python3
"""Run Watchdog's pages on made-up data, to look at them without feeds, a model or a board.

    python3 scripts/demo_watchdog.py          # then open http://127.0.0.1:3477/watchdog/

Everything is fictional and lives in a throwaway folder: no network, no model, nothing
written to ~/.atrium.
"""
import datetime as dt
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="watchdog-demo-")
os.environ.update(ATRIUM_HOME=HOME, ATRIUM_WATCHDOG_HOME=os.path.join(HOME, "watchdog"),
                  ATRIUM_PEOPLE=os.path.join(HOME, "people.json"), ATRIUM_WATCHDOG_WEB_PORT="3477")
with open(os.environ["ATRIUM_PEOPLE"], "w") as fh:          # one owner, so the pages open locally
    fh.write('{"mode": "observe", "people": [{"id": "demo", "name": "Demo", "role": "owner", "emails": []}]}')
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "watchdog"))
import atrium_watchdog as watchdog  # noqa: E402
import atrium_watchdog_web as web  # noqa: E402

NOW = watchdog.now()

# (source, primary?, category, hours ago, title, link, the model's line, severity)
STORIES = [
    ("cloud-status", True, "outage", 1, "Contoso Cloud: elevated errors in the us-east storage service",
     "https://status.contoso.example/incidents/7Q2", "Contoso Cloud storage in us-east returned elevated errors for 48 minutes.", 4),
    ("security-news", False, "hack", 3, "Northwind Bridge drained of $41 million in signer key compromise",
     "https://news.example.org/northwind-bridge-drained", "Northwind Bridge lost about $41M after an attacker obtained a signer key.", 5),
    ("crypto-news", False, "hack", 3, "Attackers steal $41M from Northwind Bridge after key leak",
     "https://crypto.example.net/northwind-41m", "Northwind Bridge lost about $41M after an attacker obtained a signer key.", 5),
    ("vuln-catalog", True, "vuln", 6, "CVE-2026-31337: Fabrikam Gateway authentication bypass under active exploitation",
     "https://vulns.example.org/CVE-2026-31337", "Fabrikam Gateway has an authentication bypass that attackers are using now.", 4),
    ("regulator", True, "regulatory", 9, "Central bank opens consultation on instant-payment fraud liability",
     "https://regulator.example.gov/press/consultation-41", "The central bank proposed sharing instant-payment fraud losses between banks.", 3),
    ("tech-news", False, "breakthrough", 20, "Open model matches frontier results on long-context retrieval",
     "https://tech.example.com/open-model-long-context", "An open-weights model matched frontier models on a long-context retrieval benchmark.", 3),
    ("payments-news", False, "crypto", 26, "Tailspin stablecoin briefly loses its peg during exchange outage",
     "https://payments.example.com/tailspin-depeg", "Tailspin's stablecoin traded below its peg for two hours during an exchange outage.", 4),
]


def rss(items):
    body = "".join("<item><title>%s</title><link>%s</link><description></description><pubDate>%s</pubDate></item>"
                   % (title, link, (NOW - dt.timedelta(hours=ago)).strftime("%a, %d %b %Y %H:%M:%S %z"))
                   for _, _, _, ago, title, link, _, _ in items)
    return ("<rss><channel>%s</channel></rss>" % body).encode()


def main():
    conn = watchdog.db()
    by_source = {}
    for story in STORIES:
        by_source.setdefault(story[0], []).append(story)
    watchdog.sources = lambda: [{"name": n, "url": "https://example.invalid/" + n, "strong": s[0][1], "category": s[0][2]}
                                for n, s in by_source.items()]
    for hours in sorted({s[3] for s in STORIES}, reverse=True):
        stamp = NOW - dt.timedelta(hours=hours)
        batch = {n: [s for s in items if s[3] == hours] for n, items in by_source.items()}
        watchdog.collect(conn, dict(watchdog.DEFAULTS), stamp,
                         fetch_fn=lambda src, state: rss(batch.get(src["name"], [])))
    lines = {s[4]: (s[6], s[7]) for s in STORIES}

    def judge(row, cfg):
        what, severity = lines.get(row["title"], ("", 1))
        return {"relevant": True, "severity": severity, "what": what, "why": "", "category": None, "confidence": "high"}

    cfg = dict(watchdog.DEFAULTS, model="demo")
    watchdog.decide(conn, cfg, [], [], judge_fn=judge)
    watchdog.merge_duplicates(conn, NOW)
    watchdog.decide(conn, cfg, [], [], judge_fn=judge)
    watchdog.deliver(conn, cfg, NOW, send=lambda text, cfg: True, board=lambda row, cfg: True)
    conn.execute("INSERT OR REPLACE INTO cycles (at, mode, seconds, new_items, model_calls, alerts) "
                 "VALUES (?, 'shadow', 4.2, 7, 6, 1)", ((NOW - dt.timedelta(seconds=30)).isoformat(),))
    conn.commit()
    print("Demo data in %s\nOpen http://127.0.0.1:%d/watchdog/ (Ctrl-C to stop)" % (HOME, web.LISTEN[1]))
    web.main()


if __name__ == "__main__":
    main()
