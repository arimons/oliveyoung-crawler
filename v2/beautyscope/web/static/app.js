// 상품 수집기 화면: 밝기 전환(일정관리와 같은 저장 키) + 작업 목록 자동 새로고침
(function () {
  var base = document.body.dataset.base || "";
  var KEY = "schedule.theme";
  var root = document.documentElement;
  var btn = document.getElementById("theme-btn");
  if (btn) btn.addEventListener("click", function () {
    var dark = root.dataset.theme !== "dark";
    if (dark) root.dataset.theme = "dark"; else delete root.dataset.theme;
    try { localStorage.setItem(KEY, dark ? "dark" : "light"); } catch (e) {}
  });

  var badge = document.getElementById("active-badge");
  var countEl = document.getElementById("active-n");
  var boxes = document.querySelectorAll("[data-jobs]");
  var lastActive = null;

  function refreshBoxes() {
    boxes.forEach(function (box) {
      // 입력 중인 칸이 있으면 건드리지 않는다
      fetch(base + "/jobs?lane=" + encodeURIComponent(box.dataset.jobs), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) { if (html !== null) box.innerHTML = html; })
        .catch(function () {});
    });
  }

  function tick() {
    fetch(base + "/api/jobs?limit=1", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        var n = d.active || 0;
        if (badge) { badge.hidden = n === 0; countEl.textContent = n; }
        if (n > 0 || (lastActive !== null && lastActive > 0)) refreshBoxes();
        // 분석 화면에서 작업이 다 끝나면 결과를 보이려고 한 번 다시 읽는다
        if (lastActive > 0 && n === 0 && location.pathname.indexOf("/analysis") !== -1 && location.search.indexOf("sel=") !== -1) {
          location.reload();
        }
        lastActive = n;
      })
      .catch(function () {})
      .finally(function () { setTimeout(tick, lastActive > 0 ? 3000 : 10000); });
  }
  tick();
})();

// 수집 화면의 탭(주소로 수집 / 검색해서 담기)
document.querySelectorAll("[data-tabs]").forEach(function (nav) {
  nav.addEventListener("click", function (e) {
    var a = e.target.closest("[data-tab]");
    if (!a) return;
    e.preventDefault();
    nav.querySelectorAll("[data-tab]").forEach(function (x) {
      var on = x === a;
      x.classList.toggle("on", on);
      var pane = document.getElementById(x.dataset.tab);
      if (pane) pane.hidden = !on;
    });
  });
});

// 전성분 탭: 구성품 칩 전환, 보이는 구성품의 전성분을 쉼표로 이어 복사
(function () {
  var box = document.querySelector("[data-inci]");
  if (!box) return;
  var secs = box.querySelectorAll(".inci-sec");
  function current() {
    var on = box.querySelector("input[name=inci-sec]:checked");
    return on ? on.value : null;
  }
  function show() {
    var v = current();
    secs.forEach(function (s) { s.hidden = v !== null && v !== "" && s.dataset.sec !== v; });
  }
  box.addEventListener("change", function (e) { if (e.target.name === "inci-sec") show(); });
  var btn = box.querySelector("[data-inci-copy]");
  if (btn) btn.addEventListener("click", function () {
    var parts = [];
    var shown = Array.prototype.filter.call(secs, function (s) { return !s.hidden; });
    shown.forEach(function (s) {
      var names = Array.prototype.map.call(s.querySelectorAll(".v"), function (el) { return el.textContent.trim(); });
      var label = shown.length > 1 && s.dataset.sec ? "[" + s.dataset.sec + "] " : "";   // 하나만 고르면 바로 붙여 넣게 머리 없이
      parts.push(label + names.join(", "));
    });
    var text = parts.join("\n");
    var done = function () { var t = btn.textContent; btn.textContent = "복사했어요"; setTimeout(function () { btn.textContent = t; }, 1500); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done);
    else { var ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); done(); }
  });
  show();
})();

// AI 분석: 지난 결과가 있거나 같은 분석이 대기 중이면 누르기 전에 되묻는다(2026-12-15 사용자 요청).
// 지난 분석과 재료(이미지·상품 정보·리뷰·지시문·모델)가 같으면 잘못 누른 것으로 보고 '취소'에 초점을 둔다.
(function () {
  var form = document.querySelector("form[data-rerun]");
  var dlg = document.getElementById("rerun-dialog");
  if (!form || !dlg || typeof dlg.showModal !== "function") return;
  var info = {};
  try { info = JSON.parse(form.dataset.rerun || "{}"); } catch (e) { return; }
  var LABEL = { image: "이미지 분석", review: "리뷰 분석" };
  var AREA = { image: "pi", review: "pr" };
  function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function norm(t) { return (t || "").replace(/\r\n/g, "\n").trim().split("\n").map(function (l) { return l.replace(/\s+$/, ""); }).join("\n"); }

  function send(kind) {
    var h = form.querySelector("input[type=hidden][name=kind]");
    if (!h) { h = document.createElement("input"); h.type = "hidden"; h.name = "kind"; form.appendChild(h); }
    h.value = kind;
    form.submit();
  }

  form.addEventListener("submit", function (e) {
    var btn = e.submitter;
    if (!btn || btn.name !== "kind") return;
    var kinds = btn.value === "both" ? ["image", "review"] : [btn.value];
    var rows = [], changed = [], same = 0, asked = 0;
    kinds.forEach(function (k) {
      var it = info[k];
      if (!it) { changed.push(k); return; }          // 처음 하는 분석
      asked++;
      var ch = (it.changes || []).slice();
      var ta = document.getElementById(AREA[k]);
      if (ta && norm(ta.value) !== norm(ta.defaultValue) && ch.indexOf("지시문") === -1) ch.push("지시문(이번에 고침)");
      var li = document.createElement("li");
      var head = '<span class="what">' + LABEL[k] + "</span>";
      if (it.when) head += '<span class="when">' + esc(it.when) + " 결과 있음</span>";
      var body;
      if (it.pending) body = "같은 분석이 이미 대기 중이거나 진행 중이에요.";
      else if (ch.length) body = "바뀐 것: " + esc(ch.join(", "));
      else body = '<span class="same">지난번과 재료가 같아요' + (it.exact ? "" : "(예전 결과라 장수·개수와 지시문만 비교)") + ".</span>";
      li.innerHTML = head + "<br>" + body;
      rows.push(li);
      if (it.pending || !ch.length) same++; else changed.push(k);
    });
    if (!asked) return;                                // 되물을 것이 없으면 그대로 요청
    e.preventDefault();

    var list = dlg.querySelector(".rerun-list");
    list.innerHTML = "";
    rows.forEach(function (li) { list.appendChild(li); });
    var allSame = same === kinds.length;
    dlg.querySelector("#rerun-title").textContent = allSame ? "지난번과 같은 분석이에요" : "이미 분석한 결과가 있어요";
    dlg.querySelector(".rerun-hint").textContent = allSame
      ? "잘못 누른 거라면 취소하세요. 다시 분석하면 AI를 한 번 더 부르고, 결과 칸이 새 결과로 바뀌어요."
      : "다시 분석하면 결과 칸이 새 결과로 바뀌어요. 이전 결과는 화면에서 보이지 않게 돼요.";
    var bAll = dlg.querySelector("[data-act=all]");
    var bChanged = dlg.querySelector("[data-act=changed]");
    var partial = kinds.length > 1 && changed.length === 1;
    bChanged.hidden = !partial;
    if (partial) bChanged.textContent = LABEL[changed[0]] + "만 하기";
    bAll.textContent = allSame ? "그래도 다시 분석" : (kinds.length > 1 ? "둘 다 다시 분석" : "다시 분석");
    bAll.classList.toggle("btn-primary", !allSame && !partial);
    bChanged.classList.toggle("btn-primary", partial);
    dlg.returnValue = "";
    dlg.showModal();
    (allSame ? dlg.querySelector("button[value=cancel]") : (partial ? bChanged : bAll)).focus();
    dlg.onclose = function () {
      if (dlg.returnValue === "all") send(btn.value);
      else if (dlg.returnValue === "changed") send(changed[0]);
    };
  });
})();

// AI 분석 목록: 여러 상품을 골라 한 번에 내려받기. 상품을 열어 보거나 다른 말로 찾아도 고른 것이 남도록 이 탭에 기억한다.
(function () {
  var form = document.getElementById("bulk-form");
  if (!form) return;
  var KEY = "collector.analysis.picks";
  var boxes = Array.prototype.slice.call(document.querySelectorAll("input[name=pick][form=bulk-form]"));
  var usable = boxes.filter(function (b) { return !b.disabled; });
  var all = document.querySelector("[data-pick-all]");
  var picks = [];
  try { picks = JSON.parse(sessionStorage.getItem(KEY) || "[]"); } catch (e) {}

  function show() {
    usable.forEach(function (b) { b.checked = picks.indexOf(b.value) !== -1; });
    var on = usable.filter(function (b) { return b.checked; }).length;
    all.disabled = usable.length === 0;
    all.checked = on > 0 && on === usable.length;
    all.indeterminate = on > 0 && on < usable.length;
    form.querySelector("[data-pick-count]").textContent = picks.length;
    form.querySelectorAll("button").forEach(function (b) { b.disabled = picks.length === 0; });
    // 지금 목록에 안 보이는 선택은 숨은 칸으로 함께 보낸다
    form.querySelectorAll("input[type=hidden][name=pick]").forEach(function (h) { h.remove(); });
    var shown = usable.map(function (b) { return b.value; });
    picks.forEach(function (v) {
      if (shown.indexOf(v) !== -1) return;
      var h = document.createElement("input");
      h.type = "hidden"; h.name = "pick"; h.value = v;
      form.appendChild(h);
    });
  }
  function set(values, on) {
    picks = picks.filter(function (v) { return values.indexOf(v) === -1; });
    if (on) picks = picks.concat(values);
    try { sessionStorage.setItem(KEY, JSON.stringify(picks)); } catch (e) {}
    show();
  }
  boxes.forEach(function (b) { b.addEventListener("change", function () { set([b.value], b.checked); }); });
  all.addEventListener("change", function () { set(usable.map(function (b) { return b.value; }), all.checked); });
  form.querySelector("[data-pick-clear]").addEventListener("click", function () { set(picks.slice(), false); });
  window.addEventListener("pageshow", show);      // 뒤로 가기로 돌아왔을 때도 맞춘다
  show();
})();
