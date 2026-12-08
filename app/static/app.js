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

  function watchPreviews(videos) {
    Array.prototype.forEach.call(videos, function (video) {
      if (video.error) markBroken(video);
      else video.addEventListener("error", function () { markBroken(video); });
    });
  }

  watchPreviews(document.querySelectorAll(".card__media video"));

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

  function watchPlayback(videos) {
    if (reduced || !("IntersectionObserver" in window)) return;

    Array.prototype.forEach.call(videos, function (video) {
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

  watchPlayback(document.querySelectorAll(".card__media video"));

  // --- 策略目录：feed ------------------------------------------------------
  //
  // 瀑布流本身是 CSS 做的：浏览器自己分栏、自己把栏高配平，所以关掉
  // JavaScript 它也是这个样子。JavaScript 加的是「一直往下滚」——
  //
  // 而要让新的一页策略不把读者已经滚过去的卡片顶乱，就得先把浏览器分的栏
  // 换成真的栏：一栏一个元素，各装各的卡片。新卡片进最短的那一栏，读过
  // 的卡片一根手指都不用动。

  function setupFeed() {
    var feed = document.querySelector("[data-feed]");
    if (!feed) return;

    var grid = feed.querySelector(".grid");
    var status = feed.querySelector(".feed__status");
    var pager = feed.querySelector(".pager");
    var sentinel = feed.querySelector(".feed__sentinel");
    var counter = document.querySelector("[data-count]");
    var total = parseInt(feed.getAttribute("data-total") || "0", 10);
    var nextUrl = feed.getAttribute("data-next") || "";
    var shown = grid.querySelectorAll(".card").length;
    var columns = [];
    var loading = false;

    // --- 栏 ---------------------------------------------------------------

    function buildColumns() {
      var cards = Array.prototype.slice.call(grid.querySelectorAll(".card"));
      if (!cards.length) return;

      // 按左边缘分组：同一栏里的卡片，左边缘是同一个数。
      var groups = [];
      var seen = {};
      cards.forEach(function (card) {
        var box = card.getBoundingClientRect();
        var key = String(Math.round(box.left));
        if (!seen[key]) {
          seen[key] = { left: box.left, width: box.width, cards: [] };
          groups.push(seen[key]);
        }
        seen[key].cards.push(card);
      });
      groups.sort(function (a, b) { return a.left - b.left; });

      // 每栏都照着浏览器量出来的宽度做（用百分比，窗口变窄时栏跟着缩）：
      // 宽度一样，画面就一点不动。
      var totalWidth = grid.getBoundingClientRect().width || 1;
      var frag = document.createDocumentFragment();
      columns = groups.map(function (group) {
        var col = document.createElement("div");
        col.className = "feed__col";
        col.style.width = (group.width / totalWidth) * 100 + "%";
        group.cards.forEach(function (card) { col.appendChild(card); });
        frag.appendChild(col);
        return col;
      });
      while (grid.firstChild) grid.removeChild(grid.firstChild);
      grid.appendChild(frag);
      grid.classList.add("grid--cols");
    }

    function flatten() {
      var cards = [];
      columns.forEach(function (col) {
        Array.prototype.forEach.call(col.children, function (card) {
          cards.push(card);
        });
      });
      columns = [];
      while (grid.firstChild) grid.removeChild(grid.firstChild);
      cards.forEach(function (card) { grid.appendChild(card); });
      grid.classList.remove("grid--cols");
    }

    // --- 加新策略 ----------------------------------------------------------

    function addCards(cards) {
      if (!cards.length) return;

      // 先在屏幕外量一遍高度：媒体框的形状是定的，卡片一有宽度，高度就
      // 知道了。然后每张卡片进当前最短的那一栏。
      var width = columns.length
        ? columns[0].getBoundingClientRect().width
        : grid.getBoundingClientRect().width;
      var measurer = document.createElement("div");
      measurer.className = "feed__measure";
      measurer.style.width = width + "px";
      var videos = [];
      cards.forEach(function (card) {
        measurer.appendChild(card);
        Array.prototype.push.apply(videos, card.querySelectorAll(".card__media video"));
      });
      document.body.appendChild(measurer);

      var heights = cards.map(function (card) { return card.offsetHeight; });
      var load = columns.map(function (col) {
        return col.getBoundingClientRect().height;
      });

      cards.forEach(function (card, i) {
        var target = 0;
        for (var c = 1; c < load.length; c++) {
          if (load[c] < load[target]) target = c;
        }
        columns[target].appendChild(card);
        load[target] += heights[i];
      });

      measurer.remove();

      // 新卡片里的视频也得守页面的规矩：看得见才播，打不开要说出来。
      watchPreviews(videos);
      watchPlayback(videos);
    }

    // --- 加载下一页 --------------------------------------------------------

    function say(text) {
      if (status) status.textContent = text;
    }

    function count() {
      if (counter) {
        counter.textContent = "已显示 " + shown + " / " + total + " 条";
      }
    }

    function more() {
      if (!sentinel || !nextUrl) return;
      var box = sentinel.getBoundingClientRect();
      if (box.top < window.innerHeight + 800) loadMore();
    }

    function loadMore() {
      if (loading || !nextUrl) return;
      loading = true;
      say("正在加载…");
      feed.setAttribute("aria-busy", "true");

      fetch(nextUrl, { headers: { "X-Feed": "1" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.text();
        })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var chunk = doc.querySelector("[data-feed-chunk]");
          var cards = chunk
            ? Array.prototype.slice.call(chunk.querySelectorAll(".card"))
            : [];
          var next = chunk ? chunk.getAttribute("data-next") || "" : "";
          addCards(cards);
          shown += cards.length;
          nextUrl = next;
          count();
          loading = false;
          feed.removeAttribute("aria-busy");
          if (nextUrl) {
            say("往下滚，接着加载");
            more();
          } else {
            say("到底了 —— 共 " + total + " 条策略");
          }
        })
        .catch(function () {
          loading = false;
          feed.removeAttribute("aria-busy");
          say("这一页没加载出来。");
          // 把翻页器还回去：没有 JavaScript 的时候，它是唯一的一条路。
          if (pager) pager.classList.remove("is-off");
        });
    }

    // 浏览器分的栏变成真的栏。宽度照着量出来的做，画面一点不动，但从这一刻
    // 起，新卡片可以进最短的那一栏。
    buildColumns();

    // 翻页器是给关掉 JavaScript 的人留的。开着 JavaScript 的时候，feed
    // 就是那条路。
    if (pager && nextUrl) pager.classList.add("is-off");

    count();
    if (nextUrl) {
      say("往下滚，接着加载");
      more();
    } else {
      say("共 " + total + " 条策略，就是全部了。");
    }

    if (sentinel && "IntersectionObserver" in window) {
      var observer = new IntersectionObserver(
        function (records) {
          records.forEach(function (record) {
            if (record.isIntersecting) loadMore();
          });
        },
        // 提前一屏就开始取，滚到底的时候东西已经在了。
        { rootMargin: "800px 0px" }
      );
      observer.observe(sentinel);
    }

    // 窗口变了，栏数也得变：把卡片还给浏览器，让它重新分栏，再重新装回
    // 真的栏里。
    var timer = null;
    window.addEventListener("resize", function () {
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(function () {
        if (!columns.length) return;
        flatten();
        buildColumns();
      }, 200);
    });
  }

  setupFeed();
})();
