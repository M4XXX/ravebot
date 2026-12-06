/* History page script: loads older entries when the sentinel scrolls into view.
   The server sends escaped HTML fragments of the same origin; they are parsed with
   DOMParser and moved in as nodes. Without this script the Load more link pages. */
(function () {
  "use strict";

  var list = document.querySelector("[data-hist-list]");
  var link = document.querySelector("[data-hist-more]");
  if (!list || !("IntersectionObserver" in window)) {
    return;
  }
  if (link) {
    link.hidden = true;
  }

  var loading = false;
  var observer = new IntersectionObserver(function (items) {
    for (var i = 0; i < items.length; i++) {
      if (items[i].isIntersecting) {
        loadMore();
        return;
      }
    }
  });

  function sentinel() {
    return list.querySelector("[data-next]");
  }

  function watch() {
    observer.disconnect();
    var el = sentinel();
    if (el) {
      observer.observe(el);
    }
  }

  function fail() {
    loading = false;
    if (link) {
      // Page on from the current sentinel: earlier loads may have moved it on.
      var el = sentinel();
      var next = el ? el.getAttribute("data-next") : null;
      var anchor = link.querySelector("a");
      if (anchor && /^[0-9]{1,18}$/.test(next || "")) {
        anchor.setAttribute("href", "/history?before=" + next);
      }
      link.hidden = false;
    }
    observer.disconnect();
  }

  function loadMore() {
    var el = sentinel();
    if (loading || !el) {
      return;
    }
    var next = el.getAttribute("data-next");
    if (!/^[0-9]{1,18}$/.test(next || "")) {
      return;
    }
    loading = true;
    fetch("/history/more?before=" + next, {
      headers: { Accept: "text/html" },
      credentials: "same-origin"
    })
      .then(function (resp) {
        // An expired session redirects to /login, which fetch follows: not rows.
        if (!resp.ok || resp.redirected) {
          throw new Error("failed");
        }
        return resp.text();
      })
      .then(function (text) {
        var doc = new DOMParser().parseFromString(text, "text/html");
        var nodes = Array.prototype.slice.call(doc.body.childNodes);
        for (var i = 0; i < nodes.length; i++) {
          list.insertBefore(document.importNode(nodes[i], true), el);
        }
        list.removeChild(el);
        loading = false;
        watch();
      })
      .catch(fail);
  }

  watch();
})();
