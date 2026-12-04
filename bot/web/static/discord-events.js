/* Discord events page: the switch applies instantly. Posts the form data as JSON-answered
   request; on a refusal or network error the switch is put back and the message is shown.
   All DOM is written with textContent; nothing is inserted as HTML. */
(function () {
  "use strict";

  var form = document.querySelector("form[data-de-form]");
  var box = form && form.querySelector("[data-de-switch]");
  var status = form && form.querySelector("[data-de-status]");
  if (!form || !box || !status) {
    return;
  }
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
      });
  });
})();
