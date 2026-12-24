(function () {
    "use strict";
    var $ = function (id) { return document.getElementById(id); };
    var home = document.body.dataset.home;
    var thread = $("thread"), scroll = $("scroll"), text = $("text"), main = $("main"), list = $("list");
    var state = { chat: null, chats: [], running: null, source: null, models: [], model: "", web: "auto", think: 0, search: "", load: 0 };
    var WEB = {
        auto: ["auto", "Auto", "The model decides"],
        always: ["always", "Always", "Search before answering"],
        reddit: ["Reddit", "Reddit", "Search Reddit before answering"],
        off: ["off", "Off", "Only the model"]
    };
    var THINK = [
        ["Fast", "Answers straight away"],
        ["Think", "Thinks first: slower, better on hard questions"],
        ["Deep", "Thinks for much longer, for hard questions: slowest"]
    ];
    var ICONS = {
        search: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13ZM20 20l-4.8-4.8",
        read: "M6 3.5h8l4 4v13H6ZM9 12h6M9 16h6",
        copy: "M9 9h10v11H9ZM5 15V4h10",
        done: "m5 12.5 4.5 4.5L19 7.5",
        retry: "M19 12a7 7 0 1 1-2-5M19 4v4h-4",
        edit: "M4 20l1-4L16 5l3 3L8 19Z",
        bin: "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"
    };

    // --- small things ---
    function el(tag, cls, words) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (words != null) e.textContent = words;
        return e;
    }
    function icon(name) {
        var s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS("http://www.w3.org/2000/svg", "path");
        s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); p.setAttribute("d", ICONS[name]); s.append(p);
        return s;
    }
    function button(name, label, act) {
        var b = el("button", "ch-icon"); b.type = "button"; b.title = label; b.setAttribute("aria-label", label); b.append(icon(name));
        b.addEventListener("click", act);
        return b;
    }
    async function api(path, body) {
        var r;
        try {
            r = await fetch(home + "api/" + path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        } catch (e) { throw new Error("Can't reach the server"); }
        var data = await r.json().catch(function () { return {}; });
        if (r.status === 401 || r.status === 403) throw new Error("You're logged out. Reload the page");
        if (!r.ok) { var err = new Error(data.error || "That didn't work"); err.status = r.status; throw err; }
        return data;
    }
    function problem(words) { $("problem").textContent = words || ""; $("problem").hidden = !words; }
    async function copy(words, done) {
        try { await navigator.clipboard.writeText(words); } catch (e) {     // plain http has no clipboard: the old way
            var t = el("textarea"); t.value = words; t.style.position = "fixed"; t.style.opacity = "0";
            document.body.append(t); t.select();
            var ok = document.execCommand("copy"); t.remove();
            if (!ok) return;
        }
        done();
    }
    function remember(key, value) { try { localStorage.setItem("chat." + key, value); } catch (e) { /* private window */ } }
    function recall(key) { try { return localStorage.getItem("chat." + key); } catch (e) { return null; } }

    // hf.co/someone/Model-Name-GGUF:Q4_K_M -> Model-Name · Q4_K_M
    function short(name) {
        var parts = name.split("/").pop().split(":"), tag = parts[1];
        return parts[0].replace(/(-i1)?-GGUF$/i, "") + (tag && tag !== "latest" ? " · " + tag : "");
    }

    // --- the two menus ---
    function menu(id, options, chosen, pick) {
        var box = $(id), chip = box.querySelector(".ch-chip"), pop = box.querySelector(".ch-pop");
        pop.replaceChildren.apply(pop, options.map(function (o) {
            var b = el("button"), s = el("span", "", o.name);
            b.type = "button"; b.setAttribute("role", "menuitemradio"); b.setAttribute("aria-checked", String(o.value === chosen));
            if (o.detail) s.append(el("small", "", o.detail));
            b.append(s, icon("done"));
            b.addEventListener("click", function () { shut(); pick(o.value); text.focus(); });
            return b;
        }));
        chip.onclick = function () {
            var open = pop.hidden;
            shut();
            pop.hidden = !open; chip.setAttribute("aria-expanded", String(open));
            if (open) (pop.querySelector('[aria-checked="true"]') || pop.firstChild || chip).focus();
        };
    }
    function shut() {
        document.querySelectorAll(".ch-pop").forEach(function (p) { p.hidden = true; });
        document.querySelectorAll(".ch-chip").forEach(function (c) { c.setAttribute("aria-expanded", "false"); });
    }
    document.addEventListener("click", function (e) { if (!e.target.closest(".ch-pick")) shut(); });
    document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { shut(); drawer(false); }
        var pop = document.activeElement && document.activeElement.closest(".ch-pop");
        if (pop && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            var to = document.activeElement[e.key === "ArrowDown" ? "nextElementSibling" : "previousElementSibling"];
            if (to) to.focus();
        }
    });
    function setModel(name, keep) {
        state.model = name;
        $("model").querySelector(".ch-chip span").textContent = name ? short(name).split(" · ")[0] : "No model";
        $("model").querySelector(".ch-chip").title = name;
        menu("model", state.models.map(function (m) {
            return { value: m.name, name: short(m.name), detail: [m.size, m.tools ? "" : "can't search by itself"].filter(Boolean).join(" · ") };
        }), name, function (v) { setModel(v, true); });
        if (keep) remember("model", name);
        $("think").hidden = !state.models.some(function (m) { return m.name === name && m.thinks; });
    }
    function setThink(level, keep) {
        state.think = THINK[Number(level)] ? Number(level) : 0;
        $("think").dataset.on = state.think;
        $("think").querySelector(".ch-chip span").textContent = THINK[state.think][0];
        menu("think", THINK.map(function (t, i) { return { value: i, name: t[0], detail: t[1] }; }), state.think, function (v) { setThink(v, true); });
        if (keep) remember("think", state.think);
    }
    function setWeb(value, keep) {
        state.web = WEB[value] ? value : "auto";
        $("web").dataset.on = state.web;
        $("web").querySelector(".ch-chip span").replaceChildren(el("i", "", "Web: "), WEB[state.web][0]);
        menu("web", Object.keys(WEB).map(function (k) {
            return { value: k, name: WEB[k][1], detail: WEB[k][2] + (k !== "off" && state.search ? " · " + state.search : "") };
        }), state.web, function (v) { setWeb(v, true); });
        if (keep) remember("web", state.web);
    }
    async function loadModels() {
        try {
            var d = await api("models");
            state.models = d.models; state.search = d.search;
            if (d.error) problem(d.error);
            var has = function (n) { return n && d.models.some(function (m) { return m.name === n; }); };
            setModel(has(state.model) ? state.model : has(recall("model")) ? recall("model") : d.default);
        } catch (e) { problem(e.message); }
        setWeb(state.web);
    }

    // --- the list ---
    function day(t) {
        var d = new Date(t * 1000), now = new Date(), start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        if (d >= start) return "Today";
        if (d >= new Date(start - 864e5)) return "Yesterday";
        if (d >= new Date(start - 6048e5)) return "Last 7 days";
        return d.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    }
    function drawList() {
        var out = [], last = "";
        state.chats.forEach(function (c) {
            var when = day(c.updated);
            if (when !== last) out.push(el("div", "ch-day", last = when));
            var row = el("div", "ch-row" + (c.id === state.chat ? " is-on" : "")), a = el("a", "", c.title);
            a.href = home + "c/" + c.id; a.title = c.title;
            a.addEventListener("click", function (e) { if (plain(e)) { e.preventDefault(); open(c.id, true); } });
            var pen = button("edit", "Rename", function () { rename(row, c); }), bin = button("bin", "Delete", function () { sure(row, c); });
            pen.className = bin.className = "";
            row.append(a, pen, bin); out.push(row);
        });
        list.replaceChildren.apply(list, out);
    }
    function plain(e) { return !(e.ctrlKey || e.metaKey || e.shiftKey || e.button); }
    async function loadList() {
        var q = $("find").value.trim();
        try {
            var d = await api("chats" + (q ? "?q=" + encodeURIComponent(q) : ""));
            if (q === $("find").value.trim()) { state.chats = d.chats; drawList(); }
        } catch (e) { problem(e.message); }
    }
    function rename(row, c) {
        var input = el("input"), over = false;
        input.value = c.title; input.maxLength = 120; input.setAttribute("aria-label", "Name");
        async function end(save) {
            if (over) return; over = true;
            if (save && input.value.trim() && input.value.trim() !== c.title) {
                try { c.title = (await api("chats/" + c.id + "/rename", { title: input.value })).title; if (c.id === state.chat) title(c.title); } catch (e) { problem(e.message); }
            }
            drawList();
        }
        input.addEventListener("keydown", function (e) { if (e.key === "Enter") end(true); if (e.key === "Escape") end(false); });
        input.addEventListener("blur", function () { end(true); });
        row.replaceChildren(input); input.focus(); input.select();
    }
    function sure(row, c) {
        var box = el("div", "ch-sure"), yes = el("button", "is-bad", "Delete"), no = el("button", "", "Keep");
        yes.type = no.type = "button";
        yes.addEventListener("click", async function () {
            try { await api("chats/" + c.id + "/delete", {}); } catch (e) { return problem(e.message); }
            if (c.id === state.chat) fresh(true);
            loadList();
        });
        no.addEventListener("click", drawList);
        box.append(el("span", "", "Delete this chat?"), no, yes);
        row.replaceChildren(box); no.focus();
    }
    function drawer(open) { document.body.classList.toggle("is-open", open); }

    // --- the messages ---
    function atEnd() { return scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90; }
    function toEnd() { scroll.scrollTop = scroll.scrollHeight; }
    function title(words) { $("title").textContent = words || ""; document.title = words ? words + " · Nexus Chat" : "Nexus Chat"; }

    function draw(m, box) {
        if (m.role === "user") return el("div", "ch-me", m.text);
        box = box || el("div", "ch-it");
        var running = m.status === "queued" || m.status === "working", out = [];
        if (m.steps.length) {
            var steps = el("div", "ch-steps");
            m.steps.forEach(function (s) {
                var line = el("div", "ch-step" + (s.error ? " is-bad" : ""));
                line.append(icon(s.kind), el("b", "", s.text));
                if (s.site) line.append(el("em", "", s.site));
                if (s.error) line.append(el("em", "", s.error));
                else if (s.count != null) line.append(el("em", "", s.count + (s.count === 1 ? " result" : " results") + (s.by ? " · " + s.by : "")));
                steps.append(line);
            });
            out.push(steps);
        }
        if (m.html) {
            var words = el("div", "ch-text"); words.innerHTML = m.html;        // render.py makes it safe
            words.querySelectorAll("pre").forEach(function (pre) {
                var wrap = el("div", "ch-code"), b = el("button", "", "Copy");
                b.type = "button";
                b.addEventListener("click", function () { copy(pre.textContent, function () { b.textContent = "Copied"; setTimeout(function () { b.textContent = "Copy"; }, 1500); }); });
                pre.replaceWith(wrap); wrap.append(pre, b);
            });
            out.push(words);
        }
        if (running && m.note) out.push(el("div", "ch-note", m.note));
        if (m.status === "error") out.push(el("div", "ch-note is-bad", m.note || "Something went wrong"));
        if (m.status === "stopped") out.push(el("div", "ch-note is-still", "Stopped"));
        if (m.status === "done" && m.note) out.push(el("div", "ch-note is-still", m.note));
        if (!running && m.sources.length) {
            var cited = m.sources.filter(function (s) { return m.text.indexOf("[" + s.n + "]") >= 0; });
            var from = el("div", "ch-from");
            (cited.length ? cited : m.sources.slice(0, 3)).forEach(function (s) {
                var a = el("a"); a.href = s.url; a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = s.title;
                a.append(el("i", "", s.n), el("span", "", s.title)); from.append(a);
            });
            out.push(from);
        }
        if (!running) {
            var foot = el("div", "ch-foot");
            if (m.text) {
                var c = button("copy", "Copy", function () { copy(m.text, function () { c.replaceChildren(icon("done")); setTimeout(function () { c.replaceChildren(icon("copy")); }, 1500); }); });
                foot.append(c);
            }
            var again = button("retry", "Try again", function () { retry(m.id, box); });
            again.classList.add("ch-again");
            foot.append(again, el("span", "", short(m.model || "") + (m.speed ? " · " + m.speed + " tokens/s" : "")));
            out.push(foot);
        }
        box.replaceChildren.apply(box, out);
        return box;
    }
    // Where the model stops seeing the messages themselves, and has this summary instead.
    function summarised(d) {
        var before = -1;
        d.messages.forEach(function (m, i) { if (m.id <= d.summary_to) before = i; });
        var old = thread.querySelector(".ch-sum");
        if (old) old.remove();
        if (before < 0 || !d.summary) return;
        var box = el("details", "ch-sum");
        var words = el("div", "ch-text"); words.innerHTML = d.summary;            // render.py makes it safe
        box.append(el("summary", "", "Earlier messages summarised"), words);
        thread.children[before].after(box);
    }
    function onlyLastAgain() {
        var all = thread.querySelectorAll(".ch-again");
        all.forEach(function (b, i) { b.hidden = i !== all.length - 1; });
    }
    function busy(id) {
        state.running = id;
        $("ask").classList.toggle("is-busy", !!id);
        $("send").title = id ? "Stop" : "Send"; $("send").setAttribute("aria-label", $("send").title);
        ready();
    }
    function ready() { $("send").disabled = !state.running && !text.value.trim(); }

    function follow(m, box) {
        leave();
        busy(m.id);
        var src = state.source = new EventSource(home + "api/messages/" + m.id + "/stream");
        src.onmessage = function (e) {
            var now = JSON.parse(e.data), stick = atEnd();
            draw(now, box);
            if (now.title) { title(now.title); }
            if (now.status !== "queued" && now.status !== "working") {
                leave(); onlyLastAgain(); loadList();
                if (now.compacted) api("chats/" + state.chat).then(function (d) { if (d.id === state.chat) summarised(d); }, function () {});
                setTimeout(loadList, 4000);                                    // the chat's name comes just after its first answer
            }
            if (stick) toEnd();
        };
        src.addEventListener("gone", function () { leave(); });
        src.onerror = function () {
            if (src.readyState === EventSource.CLOSED && state.source === src) { leave(); setTimeout(function () { if (state.chat) open(state.chat); }, 2000); }
        };
    }
    function leave() { if (state.source) state.source.close(); state.source = null; busy(null); }

    async function open(id, push) {
        var mine = ++state.load;
        leave(); problem(""); drawer(false);
        try { var d = await api("chats/" + id); } catch (e) {
            if (mine === state.load) { if (e.status === 404) fresh(true); else problem(e.message); }
            return;
        }
        if (mine !== state.load) return;
        state.chat = d.id;
        if (push) history.pushState({}, "", home + "c/" + id);
        main.classList.remove("is-new");
        title(d.title);
        if (d.model && (!state.models.length || state.models.some(function (m) { return m.name === d.model; }))) setModel(d.model);
        setWeb(d.web); setThink(d.think);
        thread.replaceChildren.apply(thread, d.messages.map(function (m) { return draw(m); }));
        summarised(d);
        onlyLastAgain(); toEnd(); drawList();
        var last = d.messages[d.messages.length - 1];
        if (last && (last.status === "queued" || last.status === "working")) follow(last, thread.lastElementChild);
    }
    function fresh(push) {
        state.load++;
        leave(); problem(""); drawer(false);
        state.chat = null;
        if (push) history.pushState({}, "", home);
        main.classList.add("is-new"); thread.replaceChildren(document.createTextNode("Nexus Chat")); title("");
        setWeb(recall("web") || "auto"); setThink(recall("think"));
        if (state.models.some(function (m) { return m.name === recall("model"); })) setModel(recall("model"));
        drawList();
        if (matchMedia("(hover: hover)").matches) text.focus();
    }
    async function send() {
        var words = text.value.trim();
        if (!words || state.running) return;
        problem(""); text.value = ""; grow(); busy(-1);
        try {
            var d = await api("send", { chat_id: state.chat, text: words, model: state.model, web: state.web, think: state.think });
        } catch (e) { text.value = words; grow(); busy(null); return problem(e.message); }
        if (state.chat === null) {
            thread.replaceChildren(); main.classList.remove("is-new");
            state.chat = d.chat_id; history.pushState({}, "", home + "c/" + d.chat_id); title(d.title);
        }
        var boxes = d.messages.map(function (m) { return draw(m); });
        thread.append.apply(thread, boxes);
        toEnd(); loadList(); follow(d.messages[1], boxes[1]);
    }
    async function retry(id, box) {
        if (state.running) return;
        problem("");
        try { var m = (await api("messages/" + id + "/retry", { model: state.model, web: state.web, think: state.think })).message; } catch (e) { return problem(e.message); }
        draw(m, box); follow(m, box);
    }

    function grow() { text.style.height = "auto"; text.style.height = text.scrollHeight + "px"; ready(); }
    text.addEventListener("input", grow);
    text.addEventListener("keydown", function (e) {
        // On a phone, Enter is a new line and the button sends.
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(hover: hover)").matches) { e.preventDefault(); send(); }
    });
    $("ask").addEventListener("submit", function (e) {
        e.preventDefault();
        if (state.running > 0) api("messages/" + state.running + "/stop", {}).catch(function (x) { problem(x.message); });
        else send();
    });
    $("new").addEventListener("click", function () { fresh(true); });
    document.querySelector(".ch-brand").addEventListener("click", function (e) { if (plain(e)) { e.preventDefault(); fresh(true); } });
    $("menu").addEventListener("click", function () { drawer(!document.body.classList.contains("is-open")); });
    $("shade").addEventListener("click", function () { drawer(false); });
    var wait; $("find").addEventListener("input", function () { clearTimeout(wait); wait = setTimeout(loadList, 200); });
    window.addEventListener("popstate", function () {
        var m = location.pathname.match(/\/c\/(\d+)$/);
        if (m) open(+m[1]); else fresh();
    });

    loadList(); loadModels();
    if (document.body.dataset.chat) open(+document.body.dataset.chat); else fresh();
    grow();
})();
