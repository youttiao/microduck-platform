// MicroDuck 策略库 —— 一点点锦上添花。
//
// 目录、详情、任务板在关掉 JavaScript 的时候都能用。这里的东西全是增强：
// 筛选不用整页刷新，代码块能一键复制，卡片上的视频鼠标移上去才播。

(function () {
  "use strict";

  // --- 筛选：改了就把查询串写进地址栏，然后整页走一遍 -------------------------
  // 之所以不用 fetch 重新渲染，是因为没有 JS 的时候筛选是普通的链接。
  // 保持同一套语义，两种情况下行为一致。

  var selects = document.querySelectorAll("select[data-filter]");
  Array.prototype.forEach.call(selects, function (select) {
    select.addEventListener("change", function () {
      var params = new URLSearchParams(window.location.search);
      var key = select.getAttribute("data-filter");
      if (select.value) {
        params.set(key, select.value);
      } else {
        params.delete(key);
      }
      var query = params.toString();
      window.location.search = query ? "?" + query : window.location.pathname;
    });
  });

  // --- 代码块复制 -------------------------------------------------------------

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text);
    }
    // 老浏览器的退路。
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } catch (err) {
      /* 复制不了就算了，文字还在，可以手动选。 */
    }
    document.body.removeChild(area);
    return Promise.resolve();
  }

  Array.prototype.forEach.call(document.querySelectorAll(".code"), function (block) {
    var code = block.querySelector("code");
    if (!code) return;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "复制";
    button.addEventListener("click", function () {
      copyText(code.textContent).then(function () {
        button.textContent = "好了";
        window.setTimeout(function () {
          button.textContent = "复制";
        }, 1600);
      });
    });
    block.appendChild(button);
  });

  // --- 卡片视频：悬停才播，移开就停 -------------------------------------------

  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  Array.prototype.forEach.call(document.querySelectorAll(".card__media video"), function (video) {
    if (reduced) return;
    var card = video.closest(".card");
    if (!card) return;

    card.addEventListener("mouseenter", function () {
      var play = video.play();
      if (play && typeof play.catch === "function") play.catch(function () {});
    });
    card.addEventListener("mouseleave", function () {
      video.pause();
    });
  });
})();
