/* Discord events page.
   Switch: a change posts the form data as a request answered with JSON; on a refusal or
   a network error the switch is put back and the message is shown.
   Preview: the editor text is sent (debounced) and the answer fills the mock card.
   All DOM is written with textContent, except the description: the server renders its
   markdown to escaped HTML (discord_markdown.py), which is parsed and moved in. */
(function () {
  "use strict";

  var form = document.querySelector("form[data-de-form]");
  var box = form && form.querySelector("[data-de-switch]");
  var status = form && form.querySelector("[data-de-status]");
  var stateLine = form && form.querySelector("[data-de-state]");
  if (form && box && status) {
    initSwitch();
  }
  initPreview();

  function initSwitch() {
  var csrf = form.querySelector('input[name="csrf"]');
  var failed = "The setting could not be saved. Try again.";

  function show(text, ok) {
    status.textContent = text;
    status.className = "msg " + (ok ? "ok" : "err");
  }

  box.addEventListener("change", function () {
    var wanted = box.checked;
    var body = new URLSearchParams();
    body.set("csrf", csrf ? csrf.value : "");
    if (wanted) {
      body.set("enabled", "on");
    }
    box.disabled = true;
    fetch(form.getAttribute("action"), {
      method: "POST",
      headers: { Accept: "application/json" },
      body: body,
      credentials: "same-origin"
    })
      .then(function (resp) {
        return resp.json();
      })
      .then(function (data) {
        if (data && data.ok) {
          show(data.message || "", true);
          if (stateLine) {
            stateLine.textContent = wanted
              ? "Discord events are on."
              : "Discord events are off.";
          }
        } else {
          box.checked = !wanted;
          show((data && data.message) || failed, false);
        }
      })
      .catch(function () {
        box.checked = !wanted;
        show(failed, false);
      })
      .then(function () {
        box.disabled = false;
        box.focus();
      });
  });
  }

  function initPreview() {
    var card = document.querySelector("[data-de-preview]");
    var editor = document.querySelector('textarea[name="text"]');
    if (!card || !editor) {
      return;
    }
    var parts = {};
    ["name", "when", "location", "description", "problems"].forEach(function (key) {
      parts[key] = card.querySelector("[data-de-pv-" + key + "]");
    });
    var token = document.querySelector('input[name="csrf"]');
    var url = card.getAttribute("data-de-preview-url");
    var serial = 0;
    var timer = null;
    var loaded = false;

    function unavailable() {
      /* only before the first preview: later the last good one stays */
      if (!loaded) {
        parts.description.textContent = "Preview unavailable";
      }
    }

    function fill(data) {
      parts.name.textContent = data.name || "";
      parts.when.textContent = data.when || "";
      parts.location.textContent = data.location || "";
      var parsed = new DOMParser().parseFromString(data.description_html || "", "text/html");
      parts.description.replaceChildren.apply(
        parts.description, Array.from(parsed.body.childNodes));
      var problems = data.problems || [];
      parts.problems.textContent = problems.join(" ");
      parts.problems.hidden = problems.length === 0;
    }

    function update() {
      var mine = ++serial;
      var body = new URLSearchParams();
      body.set("csrf", token ? token.value : "");
      body.set("text", editor.value);
      fetch(url, {
        method: "POST",
        headers: { Accept: "application/json" },
        body: body,
        credentials: "same-origin"
      })
        .then(function (resp) {
          return resp.json();
        })
        .then(function (data) {
          if (mine === serial && data && data.description !== undefined) {
            loaded = true;
            fill(data);
          } else if (mine === serial) {
            unavailable();
          }
        })
        .catch(function () {
          /* keep the last preview; the next input tries again */
          if (mine === serial) {
            unavailable();
          }
        });
    }

    editor.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(update, 300);
    });
    update();
  }
})();
