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
