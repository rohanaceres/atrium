// How Watchdog works: status, why stories were kept or dropped, source health, watchlist. Read-only.
(function () {
  "use strict";
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function safe(url) { return /^https?:\/\//i.test(url || "") ? url : null; }
  function link(text, url) {
    var href = safe(url);
    if (!href) return el("span", null, text);
    var a = el("a", null, text);
    a.href = href; a.rel = "noopener noreferrer"; a.target = "_blank";
    return a;
  }
  function pad(n) { return String(n).padStart(2, "0"); }
  function hm(d) { return pad(d.getHours()) + ":" + pad(d.getMinutes()); }
  function ago(iso) {
    if (!iso) return "never";
    var mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return mins + " min ago";
    if (mins < 48 * 60) return Math.round(mins / 60) + " h ago";
    return Math.round(mins / 1440) + " d ago";
  }
  var REASON = {
    alert: "Alert: 70 or more, and a primary source or two independent ones.",
    digest: "Digest: 45 or more, below the alert line of 70.",
    no_gate: "Digest only: the score is high enough, but it has one non-primary source.",
    over_cap: "Held for the digest: the daily alert limit was reached.",
    stale: "Held for the digest: it was more than a day old when its turn came.",
    waiting_model: "Waiting for the model's verdict.",
    no_category: "No kind of event matched",
    below_floor: "A single weak source, below the line for asking the model",
    not_relevant: "The model said it is not an event",
    low_after_model: "Too low after the model's severity",
    small_loss: "A small loss on a name you do not watch",
    muted: "Matched a muted term",
    no_text: "The model's one-line summary was discarded"
  };
  function sign(n) { return (n >= 0 ? "+" : "") + n; }
  function partsText(c) {
    var p = c.parts, out = [c.category + " " + p.base];
    out.push(p.primary ? "primary source +" + p.primary : "no primary source +0");
    out.push(p.n_sources + (p.n_sources === 1 ? " source " : " sources ") + sign(p.sources));
    if (p.size) out.push("size " + sign(p.size));
    out.push(p.watch ? "watchlist (" + p.watch_term + ") +" + p.watch : "watchlist +0");
    if (c.severity) out.push("severity " + c.severity + " " + sign(p.severity));
    var text = out.join(" · ") + " = " + c.score;
    if (p.cap != null) text += " (capped at " + p.cap + ")";
    return text + (c.recomputed ? " · recomputed with today's watchlist" : "");
  }
  function card(c) {
    var r = el("div", "row");
    r.id = c.ref;
    r.appendChild(el("span", "mark" + (c.alert ? " alert" : "")));
    var body = el("div", "body");
    var what = el("div", "what");
    what.appendChild(link(c.what, c.sources.length ? c.sources[0].link : null));
    body.appendChild(what);
    if (c.why) body.appendChild(el("div", "why", c.why));
    var srcs = el("div", "srcs");
    c.sources.forEach(function (s) { srcs.appendChild(link(s.host || s.name, s.link)); });
    body.appendChild(srcs);
    body.appendChild(el("div", "parts", partsText(c)));
    body.appendChild(el("div", "verdict", REASON[c.reason] || c.reason));
    var meta = el("div", "meta");
    var a = el("a", null, c.ref); a.href = "/watchdog/#" + c.ref;
    meta.appendChild(a);
    meta.appendChild(el("span", null, "seen " + ago(c.seen)));
    if (c.confidence) meta.appendChild(el("span", null, "confidence " + c.confidence));
    body.appendChild(meta);
    r.appendChild(body);
    return r;
  }
  function section(main, title, count, items, empty) {
    var h = el("h2", null, title);
    h.appendChild(el("small", null, String(count)));
    main.appendChild(h);
    var box = el("div", "box");
    if (!items.length) box.appendChild(el("div", "none", empty));
    items.forEach(function (c) { box.appendChild(card(c)); });
    main.appendChild(box);
  }
  function droppedGroup(box, group) {
    var d = el("details"), s = el("summary", null, REASON[group.reason] || group.reason);
    s.appendChild(el("small", null, "  " + group.count));
    d.appendChild(s);
    var inner = el("div");
    d.appendChild(inner);
    var loaded = false;
    d.addEventListener("toggle", function () {
      if (!d.open || loaded) return;
      loaded = true;
      inner.appendChild(el("div", "none", "Loading…"));
      fetch("/watchdog/dropped.json?reason=" + encodeURIComponent(group.reason), { credentials: "same-origin" })
        .then(function (res) { if (!res.ok) throw new Error(); return res.json(); })
        .then(function (body) {
          inner.textContent = "";
          body.stories.forEach(function (st) {
            var r = el("div", "row"), b = el("div", "body");
            var t = el("div", null); t.appendChild(link(st.title, st.link));
            b.appendChild(t);
            b.appendChild(el("div", "small", st.sources.join(", ") + " · score " + st.score + " · " + ago(st.seen)));
            r.appendChild(b); inner.appendChild(r);
          });
          if (body.next_before) inner.appendChild(el("div", "none", "Showing the newest 20."));
        })
        .catch(function () { inner.textContent = ""; inner.appendChild(el("div", "none", "Could not load.")); loaded = false; });
    });
    box.appendChild(d);
  }
  function render(s) {
    var main = document.getElementById("main"), notices = document.getElementById("notices");
    main.textContent = ""; notices.textContent = "";
    s.problems.forEach(function (p) { notices.appendChild(el("p", "notice", p)); });

    var st = s.status, box = el("div", "box"), line = el("div", "stat");
    line.appendChild(el("span", "badge", st.mode === "live" ? "LIVE" : "SHADOW"));
    line.appendChild(el("span", null, "Last cycle " + ago(st.last_cycle) + ", one every " + st.every_minutes + " minutes."));
    box.appendChild(line);
    var l2 = el("div", "stat");
    l2.textContent = "Today: " + st.today.cycles + (st.today.cycles === 1 ? " cycle, " : " cycles, ") + st.today.new_items + " new items, " +
      st.today.model_calls + " model calls. Alerts " + st.caps.alerts_day[0] + " of " + st.caps.alerts_day[1] +
      " in the last day, " + st.caps.alerts_hour[0] + " of " + st.caps.alerts_hour[1] + " in the last hour. Quiet hours " +
      st.caps.quiet.from + ":00 to " + pad(st.caps.quiet.to) + ":00" + (st.caps.quiet.now ? " (now)" : "") +
      ". Digest at " + st.digest.hour + ":00" + (st.digest.sent_today ? " (sent)" : "") + ".";
    box.appendChild(l2);
    if (st.mode !== "live") {
      box.appendChild(el("div", "stat small", "In shadow mode nothing is sent as an alert. To go live, on the machine that runs it: atrium-watchdog mode live"));
    }
    main.appendChild(box);

    section(main, st.mode === "live" ? "Alerts" : "Would-be alerts", s.alerts.length, s.alerts, "None in the last 3 days.");
    section(main, "Digest candidates", s.digest.length, s.digest, "None in the last 3 days.");
    if (s.waiting.length) section(main, "Waiting for the model", s.waiting.length, s.waiting, "");

    var h = el("h2", null, "Dropped, last 7 days");
    h.appendChild(el("small", null, String(s.dropped.total)));
    main.appendChild(h);
    var db = el("div", "box");
    if (!s.dropped.groups.length) db.appendChild(el("div", "none", "Nothing dropped."));
    s.dropped.groups.forEach(function (g) { droppedGroup(db, g); });
    main.appendChild(db);

    h = el("h2", null, "Sources, last 24 hours");
    h.appendChild(el("small", null, String(s.sources.length)));
    main.appendChild(h);
    var sb = el("div", "box"), table = el("table"), head = el("tr");
    ["Source", "Last read", "Items", "Stories", "Kept"].forEach(function (t, i) { head.appendChild(el("th", i > 1 ? "n" : null, t)); });
    table.appendChild(head);
    s.sources.forEach(function (src) {
      var tr = el("tr"), name = el("td", null, src.name + (src.primary ? " ·primary" : ""));
      tr.appendChild(name);
      var when = el("td", src.error ? "bad" : null, src.error ? "failing: " + src.error : ago(src.last_ok));
      if (!src.error && src.last_error) when.appendChild(el("div", "small", "last error " + src.last_error + ", " + ago(src.error_at)));
      tr.appendChild(when);
      tr.appendChild(el("td", "n", String(src.items_24h)));
      tr.appendChild(el("td", "n", String(src.stories_24h)));
      tr.appendChild(el("td", "n", String(src.kept_24h)));
      table.appendChild(tr);
    });
    sb.appendChild(table); main.appendChild(sb);

    main.appendChild(el("h2", null, "Watchlist"));
    var wb = el("div", "box");
    Object.keys(s.watchlist.watch).forEach(function (group) {
      wb.appendChild(el("div", "stat small", group));
      var terms = el("div", "terms");
      s.watchlist.watch[group].forEach(function (t) {
        var chip = el("span", "term", t), n = s.watchlist.hits_7d[t.toLowerCase()] || 0;
        if (n) chip.appendChild(el("small", null, " " + n));
        terms.appendChild(chip);
      });
      wb.appendChild(terms);
    });
    wb.appendChild(el("div", "stat small", "Muted: " + (s.watchlist.mute.length ? s.watchlist.mute.join(", ") : "nothing") +
      ". Numbers are matches in the last 7 days. Edit ~/.atrium/watchdog/watchlist.json on the machine that runs it."));
    main.appendChild(wb);

    document.getElementById("foot").textContent = "Updated " + hm(new Date(s.generated)) + " · read-only";
    if (location.hash && document.getElementById(location.hash.slice(1))) {
      document.getElementById(location.hash.slice(1)).scrollIntoView();
    }
  }
  var have = false;
  function load() {
    fetch("/watchdog/state.json", { credentials: "same-origin" })
      .then(function (res) { if (!res.ok) throw new Error(String(res.status)); return res.json(); })
      .then(function (body) { have = true; render(body); })
      .catch(function () {
        if (have) return;
        var n = document.getElementById("notices");
        n.textContent = "";
        n.appendChild(el("p", "notice", "Watchdog's status could not be loaded. Pull to refresh in a moment."));
        document.getElementById("main").textContent = "";
      });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  setInterval(function () { if (!document.hidden) load(); }, 5 * 60 * 1000);
  load();
})();
