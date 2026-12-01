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
      // 换了筛选条件，第几页就没有意义了 —— 留在第 7 页会看到一片空白。
      params.delete("page");
      var query = params.toString();
      window.location.search = query ? "?" + query : window.location.pathname;
    });
  });

  // --- 代码块复制 -------------------------------------------------------------

  // 老浏览器的退路，也是新浏览器 clipboard 被拒之后的退路。
  function legacyCopy(text) {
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

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      // clipboard API 会因为权限、或者非安全上下文而拒绝。拒绝了就走老路，
      // 别让按钮点了没反应 —— 那比复制失败更让人以为已经复制好了。
      return navigator.clipboard.writeText(text).catch(function () {
        return legacyCopy(text);
      });
    }
    return legacyCopy(text);
  }

  // data-copy-managed 的块自己有按钮（在块外面），这里别再塞一个进去 ——
  // 塞进去的话，从外面复制整段的时候会把按钮上的字也复制走。
  Array.prototype.forEach.call(
    document.querySelectorAll(".code:not([data-copy-managed])"),
    function (block) {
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
    }
  );

  // --- 整段 prompt 的复制按钮 -------------------------------------------------
  //
  // 按钮在外面，文字在里面。复制的是整段的纯文本（浏览器把实体还原成字符），
  // 粘进 agent 里的就是完整的一段说明书。

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-copy-target]"),
    function (button) {
      button.addEventListener("click", function () {
        var target = document.getElementById(button.getAttribute("data-copy-target"));
        if (!target) return;
        var label = button.getAttribute("data-copy-label") || button.textContent;
        copyText(target.textContent).then(function () {
          button.textContent = "好了，粘到你的 agent 里";
          button.classList.add("is-copied");
          window.setTimeout(function () {
            button.textContent = label;
            button.classList.remove("is-copied");
          }, 2200);
        });
      });
    }
  );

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
