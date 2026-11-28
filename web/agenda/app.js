// Calendar page: an agenda of the next days, merged by the server. Read-only.
(function () {
  "use strict";
  var SPAN = 14;
  var first = startOfDay(new Date());
  var hidden = {};
  try { hidden = JSON.parse(localStorage.getItem("agenda.hidden") || "{}"); } catch (e) { hidden = {}; }
  var data = null;

  // One colour per kind of source; the label is what the legend and each row show.
  function group(ev) {
    if (ev.kind === "board") return { key: "board", label: "Board", color: "var(--board)" };
    if (ev.kind === "pushed") return { key: "work", label: "Work calendar", color: "var(--work)" };
    return { key: "cal:" + ev.source, label: title(ev.source), color: "var(--personal)" };
  }
  function title(s) { return s.charAt(0).toUpperCase() + s.slice(1).replace(/-/g, " "); }
  function startOfDay(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }
  function addDays(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
  function ymd(d) {
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  function fromYmd(s) { var p = s.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function hm(d) { return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false }); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;   // titles come from calendars: always as text
    return node;
  }
  function boardUrl(task) {
    var parts = location.hostname.split(".");
    return parts.length > 2 && task
      ? location.protocol + "//" + ["board"].concat(parts.slice(1)).join(".") + "/tasks/" + encodeURIComponent(task)
      : null;
  }

  // An event lands on every day it touches inside the window.
  function daysOf(ev) {
    var out = [], d, last;
    if (ev.all_day) {
      d = fromYmd(ev.start); last = addDays(fromYmd(ev.end), -1);
    } else {
      d = startOfDay(new Date(ev.start)); last = startOfDay(new Date(ev.end));
      // a meeting that ends at midnight does not belong to the next day
      if (last > d && +new Date(ev.end) === +last) last = addDays(last, -1);
    }
    for (var i = 0; d <= last && i < 62; i++, d = addDays(d, 1)) out.push(ymd(d));
    return out;
  }

  function timeText(ev, day) {
    if (ev.kind === "board") return "due " + hm(new Date(ev.start));
    if (ev.all_day) return "all day";
    var s = new Date(ev.start), e = new Date(ev.end);
    var from = ymd(s) === day ? hm(s) : "…", to = ymd(e) === day ? hm(e) : "…";
    return +s === +e ? from : from + "–" + to;
  }

  function row(ev, day, now) {
    var g = group(ev), r = el("div", "row");
    r.style.setProperty("--c", g.color);
    var end = ev.all_day ? addDays(fromYmd(ev.end), 0) : new Date(ev.end);
    if (ev.kind !== "board" && end < now) r.classList.add("past");
    r.appendChild(el("div", "time", day ? timeText(ev, day) : new Date(ev.start).toLocaleDateString(undefined,
      { weekday: "short", day: "numeric", month: "short" }) + " " + hm(new Date(ev.start))));
    r.appendChild(el("div", "bar"));
    var what = el("div", "what"), name = el("b", null, ev.title), sub = [g.label];
    if (ev.kind === "board") {
      sub = [ev.waiting ? "Waiting on" : "Board"];
      if (ev.id) sub.push(ev.id);
      if (ev.priority) sub.push("P" + ev.priority);
    }
    if (ev.started) sub.push("ran " + hm(new Date(ev.started)) + (ev.ended ? "–" + hm(new Date(ev.ended)) : ""));
    var url = ev.kind === "board" ? boardUrl(ev.task) : null;
    if (url) {
      var a = el("a"); a.href = url; a.rel = "noopener"; a.appendChild(name); what.appendChild(a);
    } else {
      what.appendChild(name);
    }
    what.appendChild(el("span", null, sub.join(" · ")));
    r.appendChild(what);
    return r;
  }

  function render() {
    var days = document.getElementById("days"), legend = document.getElementById("legend");
    var notices = document.getElementById("notices"), now = new Date(), today = ymd(now);
    days.textContent = ""; legend.textContent = ""; notices.textContent = "";

    data.sources.forEach(function (s) {
      if (!s.ok) notices.appendChild(el("p", "notice", title(s.name) + ": " + (s.problem || "not available") + "."));
    });

    var groups = {}, all = data.events.concat(data.overdue);
    all.forEach(function (ev) { var g = group(ev); groups[g.key] = g; });
    Object.keys(groups).sort().forEach(function (key) {
      var g = groups[key], chip = el("button", "chip");
      chip.style.setProperty("--c", g.color);
      chip.setAttribute("aria-pressed", hidden[key] ? "false" : "true");
      chip.appendChild(el("span", "dot")); chip.appendChild(el("span", null, g.label));
      chip.addEventListener("click", function () {
        hidden[key] = !hidden[key];
        try { localStorage.setItem("agenda.hidden", JSON.stringify(hidden)); } catch (e) { /* private mode */ }
        render();
      });
      legend.appendChild(chip);
    });
    var shown = function (ev) { return !hidden[group(ev).key]; };

    var late = data.overdue.filter(shown);
    if (late.length) {
      var sec = el("section", "late"), h = el("h2", null, "Overdue");
      h.appendChild(el("small", null, String(late.length)));
      var box = el("div", "day");
      late.forEach(function (ev) { box.appendChild(row(ev, null, now)); });
      sec.appendChild(h); sec.appendChild(box); days.appendChild(sec);
    }

    var byDay = {};
    data.events.filter(shown).forEach(function (ev) {
      daysOf(ev).forEach(function (d) { (byDay[d] = byDay[d] || []).push(ev); });
    });
    var any = false;
    for (var i = 0; i < data.days; i++) {
      var date = addDays(fromYmd(data.from), i), key = ymd(date), list = byDay[key] || [];
      if (!list.length && key !== today) continue;
      any = true;
      var head = el("h2", key === today ? "today" : null,
        date.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" }));
      if (key === today) head.appendChild(el("small", null, "today"));
      var card = el("div", "day");
      if (!list.length) card.appendChild(el("div", "none", "Nothing scheduled."));
      list.forEach(function (ev) { card.appendChild(row(ev, key, now)); });
      days.appendChild(head); days.appendChild(card);
    }
    if (!any && !late.length) days.appendChild(el("p", "none", "Nothing in these " + data.days + " days."));

    var last = addDays(fromYmd(data.from), data.days - 1);
    document.getElementById("foot").textContent =
      fromYmd(data.from).toLocaleDateString(undefined, { day: "numeric", month: "short" }) + " – " +
      last.toLocaleDateString(undefined, { day: "numeric", month: "short" }) +
      " · updated " + hm(new Date(data.generated)) + " · read-only";
  }

  function load() {
    fetch("/calendar/events.json?from=" + ymd(first) + "&days=" + SPAN, { credentials: "same-origin" })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) {
          // not a passing fault: say why, from the server, and do not suggest retrying
          return res.json().catch(function () { return {}; }).then(function (body) {
            data = null;
            var days = document.getElementById("days");
            days.textContent = "";
            days.appendChild(el("p", "notice", (body && body.error ? body.error.charAt(0).toUpperCase() +
              body.error.slice(1) + "." : "This calendar is not available to you.") +
              " Ask the Atrium's owner to add you."));
            document.getElementById("legend").textContent = "";
            document.getElementById("foot").textContent = "";
          });
        }
        if (!res.ok) throw new Error(String(res.status));
        return res.json().then(function (body) { data = body; render(); });
      })
      .catch(function () {
        if (data) return;          // keep what is on screen; the next round may work
        var days = document.getElementById("days");
        days.textContent = "";
        days.appendChild(el("p", "notice", "The calendar could not be loaded. Pull to refresh in a moment."));
      });
  }

  document.getElementById("prev").addEventListener("click", function () { first = addDays(first, -SPAN); load(); });
  document.getElementById("next").addEventListener("click", function () { first = addDays(first, SPAN); load(); });
  document.getElementById("today").addEventListener("click", function () { first = startOfDay(new Date()); load(); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  setInterval(function () { if (!document.hidden) load(); }, 5 * 60 * 1000);
  load();
})();
