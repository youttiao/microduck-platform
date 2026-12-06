// MicroDuck 策略库 —— 一点点锦上添花。
//
// 目录、详情、任务板在关掉 JavaScript 的时候都能用。这里的东西全是增强：
// 筛选不用整页刷新，代码块能一键复制，卡片上的视频滚到看得见的地方才播。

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

  // --- 卡片视频打不开的时候，说出来 ------------------------------------------
  //
  // A community catalogue contains whatever strangers pushed. Some repos ship a
  // "preview" that is not a video at all -- a few hundred bytes with an mp4
  // header and nothing to decode. The card then shows an empty box that looks
  // exactly like one still loading, so the grid quietly lies about which
  // policies have a preview. The browser does tell us: `error` fires with the
  // demuxer giving up.
  //
  // Registered for every card video, whatever the motion preference, and
  // checked once at registration too: a clip that failed while the document was
  // still parsing has already fired its event by the time this runs.

  function markBroken(video) {
    var media = video.closest(".card__media");
    if (!media || media.classList.contains("card__media--broken")) return;
    media.classList.add("card__media--broken");
    var note = document.createElement("span");
    note.className = "card__nope";
    note.textContent = "预览视频打不开";
    media.appendChild(note);
  }

  Array.prototype.forEach.call(document.querySelectorAll(".card__media video"), function (video) {
    if (video.error) markBroken(video);
    else video.addEventListener("error", function () { markBroken(video); });
  });

  // --- 详情页的预览打不开的时候，也是 ------------------------------------------
  //
  // The card says so now; the page it links to has to agree, or the click from
  // an honest label lands on an empty player with controls that do nothing.
  // Replaced with the same box the template uses when there is no preview at
  // all, so the two states read the same way.

  function replaceDetailVideo(video) {
    var box = document.createElement("div");
    box.className = "video video--empty";
    var inner = document.createElement("div");
    var headline = document.createElement("p");
    headline.style.margin = "0 0 0.4rem";
    headline.textContent = "这段预览打不开。";
    var detail = document.createElement("p");
    detail.style.margin = "0";
    detail.style.fontSize = "0.9rem";
    detail.className = "muted";
    // The code cannot know why the video failed: the file may not be a video,
    // the Hub may have been unreachable, the browser may not be able to
    // decode it. Naming one of those states it as a fact -- and on a bad
    // connection it tells the visitor their policy is broken when it is not.
    detail.textContent = "可能是文件不是能播放的视频，也可能是这次没拉下来。";
    inner.appendChild(headline);
    inner.appendChild(detail);
    box.appendChild(inner);
    // The caption under the player says what the preview is ("跟着策略一起发上来
    // 的预览视频，不是真机"). With the player gone it describes nothing, so it goes
    // with it rather than contradicting the box above.
    var note = video.nextElementSibling;
    if (note && note.classList && note.classList.contains("video__note")) {
      note.remove();
    }
    if (video.parentNode) video.parentNode.replaceChild(box, video);
  }

  Array.prototype.forEach.call(document.querySelectorAll("video.video"), function (video) {
    if (video.error) replaceDetailVideo(video);
    else video.addEventListener("error", function () { replaceDetailVideo(video); });
  });

  // --- 卡片视频：只在看得见的时候播 ------------------------------------------
  //
  // The markup deliberately has no `autoplay`: a page of cards used to start
  // every clip at once, which is a couple of dozen simultaneous decodes for a
  // grid nobody is looking at yet. Two things can want a clip playing -- it
  // scrolled into view, or the pointer is on its card -- and they must not
  // fight: pausing on mouseleave used to stop a clip that was still on screen.
  // So each video keeps both facts and one function decides.

  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function play(video) {
    var started = video.play();
    // Autoplay can be refused (data saver, low power, no gesture yet). That is
    // not an error worth logging, and the first frame is already showing.
    if (started && typeof started.catch === "function") started.catch(function () {});
  }

  if (!reduced && "IntersectionObserver" in window) {
    Array.prototype.forEach.call(document.querySelectorAll(".card__media video"), function (video) {
      var card = video.closest(".card");
      var state = { visible: false, hover: false };

      function sync() {
        if (state.visible || state.hover) play(video);
        else video.pause();
      }

      new IntersectionObserver(
        function (records) {
          records.forEach(function (record) {
            state.visible = record.isIntersecting;
          });
          sync();
        },
        // Half the card has to be on screen: a clip that starts while it is
        // still a sliver at the edge is a clip nobody is watching.
        { threshold: 0.5 }
      ).observe(video);

      if (!card) return;
      card.addEventListener("mouseenter", function () {
        state.hover = true;
        sync();
      });
      card.addEventListener("mouseleave", function () {
        state.hover = false;
        sync();
      });
    });
  }
})();
