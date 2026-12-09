// The vote button on the motion library.
//
// One vote per person per motion: the server decides that, not the browser --
// it is the only place that can tell "the same person" from "somebody else",
// because the visitor id is a signed cookie the server reads.
//
// The button works without JavaScript too: the count is in the page, and the
// vote needs a click either way. This only saves the round trip and the
// page reload.

(function () {
  "use strict";

  function send(slug) {
    return fetch("/api/motions/" + encodeURIComponent(slug) + "/vote", {
      method: "POST",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    }).then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    });
  }

  function paint(button, data) {
    var count = button.querySelector(".btn__count");
    var label = button.querySelector(".btn__label");
    if (count) count.textContent = String(data.votes);
    if (label) label.textContent = data.counted ? "已经赞过了" : "想要这个";
    button.classList.toggle("is-voted", !!data.voted);
    button.setAttribute("aria-pressed", data.voted ? "true" : "false");
    button.disabled = !!data.voted;
  }

  function bump(slug, votes) {
    var nodes = document.querySelectorAll(".card__likes[data-slug='" + slug + "'] .card__like-count");
    for (var i = 0; i < nodes.length; i++) nodes[i].textContent = String(votes);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest(".btn--vote") : null;
    if (!button) return;
    var slug = button.getAttribute("data-slug");
    if (!slug || button.disabled) return;
    button.disabled = true;
    send(slug)
      .then(function (data) {
        paint(button, { votes: data.votes, counted: data.counted, voted: data.counted });
        bump(slug, data.votes);
      })
      .catch(function () {
        button.disabled = false;
      });
  });
})();
