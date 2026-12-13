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
