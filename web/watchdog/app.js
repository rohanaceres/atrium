// Findings: what Watchdog kept, newest first. Read-only, except "Add to my list",
// which adds "Read <link>" to the board.
(function () {
  "use strict";
  var rows = [], nextBefore = null, kinds = [], mode = "";
  var off = {};
  try { off = JSON.parse(localStorage.getItem("watchdog.off") || "{}"); } catch (e) { off = {}; }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;      // news text: always as text
    return node;
  }
  function safe(url) { return /^https?:\/\//i.test(url || "") ? url : null; }
  function link(text, url, cls) {
    var href = safe(url);
    if (!href) return el("span", cls, text);
    var a = el("a", cls, text);
    a.href = href; a.rel = "noopener noreferrer"; a.target = "_blank";
    return a;
  }
  function pad(n) { return String(n).padStart(2, "0"); }
  function hm(d) { return pad(d.getHours()) + ":" + pad(d.getMinutes()); }
  function dayKey(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function dm(d) { return d.getDate() + " " + MONTHS[d.getMonth()]; }
  var BASIS = { published: "published", listed: "listed", happened: "happened", posted: "posted on HN" };

  // A day-only value is printed from its text: passing it through Date would shift the day.
  function eventText(ev, seen) {
    if (!ev) return "event time unknown";
    var word = BASIS[ev.basis] || "published";
    if (ev.precision === "day") {
      var p = ev.at.split("-");
      return word + " " + (+p[2]) + " " + MONTHS[+p[1] - 1];
    }
    var d = new Date(ev.at);
    return word + " " + (dayKey(d) === dayKey(seen) ? hm(d) : dm(d) + " " + hm(d));
  }

  function send(item, box) {
    box.textContent = "";
    var wait = el("span", null, "Sending…");
    box.appendChild(wait);
    fetch("/watchdog/send", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Atrium": "watchdog" },
      body: JSON.stringify({ id: item.id })
    }).then(function (res) { return res.json().then(function (b) { return { ok: res.ok, body: b }; }); })
      .then(function (out) {
        box.textContent = "";
        if (out.ok && out.body.ok) {
          item.on_board = true;
          box.appendChild(el("span", "done", "On your board" + (out.body.line ? " · " + out.body.line.split(" · ")[0] : "")));
        } else {
          box.appendChild(el("span", "fail", (out.body && out.body.message) || "Could not send."));
          box.appendChild(sendButton(item, box));
        }
      }).catch(function () {
        box.textContent = "";
        box.appendChild(el("span", "fail", "Could not send."));
        box.appendChild(sendButton(item, box));
      });
  }
  function sendButton(item, box) {
    var b = el("button", null, "Add to my list");
    b.type = "button";
    b.addEventListener("click", function () { send(item, box); });
    return b;
  }

  function row(item) {
    var seen = new Date(item.seen);
    var r = el("div", "row");
    r.id = item.ref;
    var mark = el("span", "mark" + (item.alert ? " alert" : ""));
    mark.title = item.alert ? (mode === "live" ? "Alert" : "Would have been an alert") : "";
    r.appendChild(mark);
    var body = el("div", "body");
    var what = el("div", "what");
    what.appendChild(link(item.what, item.sources.length ? item.sources[0].link : null));
    body.appendChild(what);
    var srcs = el("div", "srcs");
    item.sources.forEach(function (s) { srcs.appendChild(link(s.host || s.name, s.link)); });
    body.appendChild(srcs);
    var meta = el("div", "meta");
    var tag = el("span", "tag");
    tag.appendChild(el("span", "dot k-" + item.category));
    tag.appendChild(el("span", null, item.category));
    meta.appendChild(tag);
    meta.appendChild(el("span", null, "seen " + hm(seen)));
    meta.appendChild(el("span", null, eventText(item.event, seen)));
    meta.appendChild(el("span", null, item.ref));
    body.appendChild(meta);
    var act = el("div", "act");
    if (item.on_board) act.appendChild(el("span", "done", "On your board"));
    else act.appendChild(sendButton(item, act));
    body.appendChild(act);
    r.appendChild(body);
    return r;
  }

  function render() {
    var list = document.getElementById("list"), chips = document.getElementById("chips");
    list.textContent = ""; chips.textContent = "";
    kinds.forEach(function (k) {
      var chip = el("button", "chip");
      chip.type = "button";
      chip.setAttribute("aria-pressed", off[k] ? "false" : "true");
      chip.appendChild(el("span", "dot k-" + k));
      chip.appendChild(el("span", null, k));
      chip.addEventListener("click", function () {
        off[k] = !off[k];
        try { localStorage.setItem("watchdog.off", JSON.stringify(off)); } catch (e) { /* private mode */ }
        render();
      });
      chips.appendChild(chip);
    });
    var shown = rows.filter(function (item) { return !off[item.category]; });
    if (!shown.length) {
      list.appendChild(el("p", "none", rows.length ? "Nothing of the selected kinds." : "Watchdog has not kept anything yet."));
    }
    var day = null, box = null;
    shown.forEach(function (item) {
      var seen = new Date(item.seen), key = dayKey(seen);
      if (key !== day) {
        day = key;
        var head = el("h2", null, seen.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" }));
        if (key === dayKey(new Date())) head.appendChild(el("small", null, "today"));
        box = el("div", "box");
        list.appendChild(head); list.appendChild(box);
      }
      box.appendChild(row(item));
    });
    document.getElementById("more").hidden = nextBefore == null;
    if (location.hash && document.getElementById(location.hash.slice(1))) {
      document.getElementById(location.hash.slice(1)).scrollIntoView();
    }
  }

  function load(before) {
    var url = "/watchdog/findings.json?limit=50" + (before ? "&before=" + before : "");
    return fetch(url, { credentials: "same-origin" })
      .then(function (res) { if (!res.ok) throw new Error(String(res.status)); return res.json(); })
      .then(function (body) {
        mode = body.mode; kinds = body.categories || [];
        if (before) rows = rows.concat(body.findings);
        else {
          // keep rows already loaded beyond the first page
          var first = body.findings, ids = {};
          first.forEach(function (f) { ids[f.id] = true; });
          var older = rows.filter(function (f) { return !ids[f.id] && first.length && f.id < first[first.length - 1].id; });
          rows = first.concat(older);
        }
        if (before || nextBefore == null || rows.length <= 50) nextBefore = body.next_before;
        document.getElementById("notices").textContent = "";
        document.getElementById("foot").textContent =
          (body.mode === "live" ? "Live" : "Shadow mode: nothing is sent as an alert") +
          " · updated " + hm(new Date(body.generated)) + " · ● marks " +
          (body.mode === "live" ? "an alert" : "a would-be alert");
        render();
      })
      .catch(function () {
        if (rows.length) return;
        var n = document.getElementById("notices");
        n.textContent = "";
        n.appendChild(el("p", "notice", "The findings could not be loaded. Pull to refresh in a moment."));
        document.getElementById("list").textContent = "";
      });
  }

  document.getElementById("more").addEventListener("click", function () { if (nextBefore) load(nextBefore); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) load(0); });
  setInterval(function () { if (!document.hidden) load(0); }, 5 * 60 * 1000);
  load(0);
})();
