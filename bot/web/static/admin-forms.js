/* Shared field script of the admin page: live checks, clear buttons, counters, file
   checks on pick, the DJ list filter and the "All on/off" buttons of the admin rights. It reads only data-* attributes the server
   writes and builds DOM with createElement/textContent. The server still checks
   everything; without this script every page works as before. */
(function () {
  "use strict";

  // The same texts as bot/services/dj_validation.py (link checks only warn).
  var HOST_WARNING = "Not a Twitch, YouTube or VRCDN link. It is saved as typed.";
  var SHAPE_WARNING =
    "This does not look like a link (spaces or nothing after the scheme). It is saved as typed.";
  var STREAM_HOSTS = ["twitch", "youtube", "stream.vrcdn"];
  var MAX_LINK = 500;
  var MAX_FILE = 5 * 1024 * 1024;
  var TOKEN = /\{\{|\}\}|\{([^{}]*)\}/g;

  function each(selector, fn) {
    Array.prototype.forEach.call(document.querySelectorAll(selector), fn);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined) {
      node.textContent = text;
    }
    return node;
  }

  function helperOf(input) {
    var id = input.getAttribute("aria-describedby");
    return id ? document.getElementById(id) : null;
  }

  function labelOf(input) {
    var label = input.id ? document.querySelector('label[for="' + input.id + '"]') : null;
    return label ? label.textContent : "the field";
  }

  function boxOf(input) {
    var box = input.parentNode;
    return box && box.classList && box.classList.contains("box") ? box : null;
  }

  // Room for the trailing icons: one or two visible ones.
  function layout(box) {
    var shown = 0;
    Array.prototype.forEach.call(box.children, function (child) {
      if (child.classList.contains("ic") && !child.hidden) {
        shown += 1;
      }
    });
    box.classList.toggle("ic1", shown === 1);
    box.classList.toggle("ic2", shown > 1);
  }

  var icons = typeof WeakMap === "function" ? new WeakMap() : null;

  function iconOf(input) {
    var box = boxOf(input);
    if (!box || !icons) {
      return null;
    }
    var icon = icons.get(input);
    if (!icon) {
      icon = el("span", "ic");
      icon.setAttribute("aria-hidden", "true");
      icon.hidden = true;
      box.insertBefore(icon, input.nextSibling);
      icons.set(input, icon);
    }
    return icon;
  }

  // state: "" (neutral), "ok", "warn" (still saved) or "bad"; text replaces the helper.
  function setState(input, state, text) {
    var helper = helperOf(input);
    if (helper) {
      if (helper.dataset.base === undefined) {
        helper.dataset.base = helper.textContent;
      }
      helper.textContent = text || helper.dataset.base;
      helper.classList.toggle("err", state === "bad");
      helper.classList.toggle("warn", state === "warn");
      helper.classList.toggle("okt", state === "ok" && input.type === "file");
    }
    input.classList.toggle("okb", state === "ok");
    input.classList.toggle("warnb", state === "warn");
    input.classList.toggle("badb", state === "bad");
    if (state === "bad") {
      input.setAttribute("aria-invalid", "true");
    } else {
      input.removeAttribute("aria-invalid");
    }
    var icon = iconOf(input);
    if (icon) {
      icon.hidden = state === "";
      icon.className = "ic " + state;
      icon.textContent = state === "ok" ? "✓" : "!";
      layout(icon.parentNode);
    }
  }

  // --- the rules (data-check) -------------------------------------------------------

  function digits(value) {
    return /^[0-9]+$/.test(value);
  }

  function tooLong(input, value) {
    return input.maxLength > 0 && value.length > input.maxLength;
  }

  function joined(first, second) {
    return second ? first + " " + second : first;
  }

  function checkLink(raw, required) {
    var stripped = raw.trim();
    if (!stripped) {
      return required ? ["bad", "Required"] : ["", ""];
    }
    var typedScheme = stripped.indexOf("://") >= 0;
    var link = typedScheme ? stripped : "https://" + stripped;
    if (link.length > MAX_LINK) {
      return ["bad", "Too long (max. " + MAX_LINK + " characters with https://)."];
    }
    var saved = typedScheme ? "" : "Saved as " + link;
    var at = link.indexOf("://");
    var scheme = link.slice(0, at);
    var rest = link.slice(at + 3).replace(/^\/+|\/+$/g, "");
    if (!/^\p{L}+$/u.test(scheme) || !rest || /\s/.test(link)) {
      return ["warn", joined(SHAPE_WARNING, saved)];
    }
    var lowered = link.toLowerCase();
    var known = STREAM_HOSTS.some(function (host) {
      return lowered.indexOf(host) >= 0;
    });
    if (!known) {
      return ["warn", joined(HOST_WARNING, saved)];
    }
    return ["ok", saved];
  }

  function check(rule, input) {
    var raw = input.value;
    var value = raw.trim();
    var range;
    if (rule === "link") {
      return checkLink(raw, input.required);
    }
    if (!value) {
      return input.required || rule === "required" ? ["bad", "Required"] : ["", ""];
    }
    if (tooLong(input, raw)) {
      return ["bad", "Too long (max. " + input.maxLength + " characters)."];
    }
    if (rule.indexOf("digits") === 0) {
      range = /^digits:(\d+)-(\d+)$/.exec(rule);
      if (!digits(value)) {
        return ["bad", range ? "Only digits, " + range[1] + " to " + range[2] + " long" :
          "Only digits"];
      }
      if (range && (value.length < +range[1] || value.length > +range[2])) {
        return ["bad", "Only digits, " + range[1] + " to " + range[2] + " long (now " +
          value.length + ")"];
      }
      // The server refuses ids from 2^63 on (19 digits above this, or 20 digits).
      if (range && (value.length === 20 || (value.length === 19 && value > "9223372036854775807"))) {
        return ["bad", "Not a valid Discord user ID"];
      }
      return ["ok", ""];
    }
    range = /^int:(\d+)-(\d+)$/.exec(rule);
    if (range) {
      if (!digits(value) || +value < +range[1] || +value > +range[2]) {
        return ["bad", "A whole number from " + range[1] + " to " + range[2] + "."];
      }
      return ["ok", ""];
    }
    if (rule === "hhmm") {
      var time = /^(\d{1,2}):(\d{2})$/.exec(value);
      if (!time || +time[1] > 23 || +time[2] > 59) {
        return ["bad", "Use HH:MM, e.g. 18:00"];
      }
      return ["ok", ""];
    }
    return ["ok", ""]; // required and maxlen: filled and short enough
  }

  function bindCheck(input) {
    var rule = input.dataset.check || "";
    // An empty field turns red only after the admin has typed in it.
    var touched = input.value.trim() !== "";
    function run() {
      var result = check(rule, input);
      if (!touched && result[0] === "bad") {
        result = ["", ""];
      }
      setState(input, result[0], result[1]);
    }
    input.addEventListener("input", function () {
      touched = true;
      run();
    });
    input.addEventListener("change", function () {
      touched = true;
      run();
    });
    run();
  }

  // --- clear buttons (data-clear) ---------------------------------------------------

  function bindClear(input) {
    var box = boxOf(input);
    if (!box) {
      return;
    }
    var button = el("button", "ic x", "×");
    button.type = "button";
    button.setAttribute("aria-label", "Clear " + labelOf(input));
    button.addEventListener("click", function () {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    });
    function show() {
      button.hidden = input.value === "";
      layout(box);
    }
    input.addEventListener("input", show);
    box.appendChild(button);
    show();
  }

  // --- counters and template placeholders -------------------------------------------

  function bindCount(area) {
    var counter = el("small", "count");
    counter.setAttribute("aria-hidden", "true");
    var helper = helperOf(area);
    var after = helper || area;
    after.parentNode.insertBefore(counter, after.nextSibling);
    function run() {
      counter.textContent = area.value.length + " / " + area.maxLength;
    }
    area.addEventListener("input", run);
    run();
  }

  function bindPlaceholders(area) {
    var allowed = (area.dataset.placeholders || "").split(" ");
    function run() {
      var unknown = [];
      var match;
      TOKEN.lastIndex = 0;
      while ((match = TOKEN.exec(area.value)) !== null) {
        var name = match[1];
        if (name !== undefined && allowed.indexOf(name) < 0 && unknown.indexOf(name) < 0) {
          unknown.push(name);
        }
      }
      if (unknown.length) {
        var names = unknown.map(function (n) {
          return "{" + n + "}";
        }).join(", ");
        setState(area, "bad", (unknown.length === 1 ? "Unknown placeholder: " :
          "Unknown placeholders: ") + names);
      } else {
        setState(area, "", "");
      }
    }
    area.addEventListener("input", run);
    run();
  }

  // --- file inputs (data-file): type and size when a file is picked -----------------

  function megabytes(size) {
    if (size < 1024 * 1024) {
      return Math.max(1, Math.round(size / 1024)) + " KB";
    }
    return (size / (1024 * 1024)).toFixed(1) + " MB";
  }

  function fileProblem(kind, file) {
    var name = file.name.toLowerCase();
    if (kind === "gz") {
      return /\.gz$/.test(name) ? "" : "Choose a .gz backup file.";
    }
    if (kind === "font") {
      if (!/\.(ttf|otf)$/.test(name)) {
        return "Use a TTF or OTF font file.";
      }
      return file.size > MAX_FILE ? "The font is too big (max. 5 MB)." : "";
    }
    var image = file.type === "image/png" || file.type === "image/jpeg" ||
      (!file.type && /\.(png|jpe?g)$/.test(name));
    if (!image) {
      return "Use a PNG or JPEG image.";
    }
    return file.size > MAX_FILE ? "The image is too big (max. 5 MB)." : "";
  }

  function bindFile(input) {
    var thumb = null;
    var url = null;
    function kind() {
      var file = input.dataset.file;
      return file === "gz" || file === "font" ? file : "image";
    }
    function run() {
      if (url) {
        URL.revokeObjectURL(url);
        url = null;
      }
      if (thumb) {
        thumb.hidden = true;
      }
      var file = input.files && input.files[0];
      if (!file) {
        setState(input, "", "");
        return;
      }
      var problem = fileProblem(kind(), file);
      if (problem) {
        input.value = ""; // never send a file the server refuses (or answers with 413)
        setState(input, "bad", problem + " Choose another file.");
        return;
      }
      setState(input, "ok", file.name + " (" + megabytes(file.size) + ")");
      if (input.dataset.file === "image") {
        if (!thumb) {
          thumb = el("img", "thumb");
          thumb.alt = "Picked logo";
          input.parentNode.insertBefore(thumb, input.nextSibling);
        }
        url = URL.createObjectURL(file);
        thumb.src = url;
        thumb.hidden = false;
      }
    }
    input.addEventListener("change", run);
  }

  // --- the DJ list filter (data-filter) ---------------------------------------------

  function bindFilter(input) {
    var list = document.querySelector('[data-list="' + input.dataset.filter + '"]');
    var field = input.closest(".fld");
    if (!list) {
      return;
    }
    var rows = list.querySelectorAll("[data-name]");
    var empty = list.querySelector("[data-filter-empty]");
    var count = field ? field.querySelector("[data-filter-count]") : null;
    function run() {
      var needle = input.value.trim().toLowerCase();
      var shown = 0;
      Array.prototype.forEach.call(rows, function (row) {
        var hit = (row.dataset.name || "").indexOf(needle) >= 0;
        row.hidden = !hit;
        if (hit) {
          shown += 1;
        }
      });
      if (count) {
        count.textContent = shown + " of " + rows.length + " DJs match";
      }
      if (empty) {
        empty.hidden = shown !== 0;
      }
    }
    input.addEventListener("input", run);
  }

  // --- admin rights: "All on" / "All off" per group (data-rights-all) --------------
  // The buttons are rendered hidden; without this script every switch works on its own.

  function bindRightsAll(button) {
    var group = button.closest("[data-rights-group]");
    if (!group) {
      return;
    }
    var on = button.dataset.rightsAll === "on";
    button.hidden = false;
    button.addEventListener("click", function () {
      Array.prototype.forEach.call(
        group.querySelectorAll('input[type="checkbox"]'),
        function (box) {
          if (box.checked !== on) {
            box.checked = on;
            box.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
      );
    });
  }

  // --- switches that save themselves (form[data-autosave]) --------------------------
  // Turning on a switch with data-confirm-text asks first and stays off until accepted.
  // The answer is JSON; after a refusal or a network error the switch goes back.

  function ask(box, accepted) {
    var dialog = el("dialog", "ask");
    var title = el("h3", "", box.dataset.confirmTitle || "Are you sure?");
    var text = el("p", "", box.dataset.confirmText);
    var row = el("div", "actions");
    var cancel = el("button", "btn g", "Cancel");
    var ok = el("button", "btn red", box.dataset.confirmOk || "OK");
    title.id = "ask-title";
    text.id = "ask-text";
    dialog.setAttribute("aria-labelledby", title.id);
    dialog.setAttribute("aria-describedby", text.id);
    cancel.type = "button";
    ok.type = "button";
    row.appendChild(cancel);
    row.appendChild(ok);
    dialog.appendChild(title);
    dialog.appendChild(text);
    dialog.appendChild(row);
    cancel.addEventListener("click", function () {
      dialog.close();
    });
    ok.addEventListener("click", function () {
      dialog.close("ok");
    });
    dialog.addEventListener("close", function () { // also after Escape
      dialog.remove();
      box.focus();
      if (dialog.returnValue === "ok") {
        accepted();
      }
    });
    document.body.appendChild(dialog);
    dialog.showModal(); // the first button, Cancel, gets the focus
  }

  function bindAutosave(form) {
    var box = form.querySelector('input[type="checkbox"]');
    var status = form.querySelector("[data-autosave-status]");
    var failed = "The setting could not be saved. Try again.";
    if (!box || !status) {
      return;
    }

    function show(text, ok) {
      status.textContent = text;
      status.className = "msg " + (ok ? "ok" : "err");
    }

    function save(wanted) {
      box.checked = wanted;
      var body = new URLSearchParams(new FormData(form)); // before the switch is disabled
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
          if (!data.ok) {
            box.checked = !wanted;
          }
          show(data.message || (data.ok ? "Saved." : failed), data.ok);
        })
        .catch(function () {
          box.checked = !wanted;
          show(failed, false);
        })
        .then(function () {
          box.disabled = false;
          box.focus();
        });
    }

    box.addEventListener("change", function () {
      if (box.checked && box.dataset.confirmText) {
        box.checked = false;
        ask(box, function () {
          save(true);
        });
      } else {
        save(box.checked);
      }
    });
  }

  each("form[data-autosave]", bindAutosave);
  each("[data-check]", bindCheck);
  each("button[data-rights-all]", bindRightsAll);
  each("[data-clear]", bindClear);
  each("textarea[data-count]", bindCount);
  each("textarea[data-placeholders]", bindPlaceholders);
  each("input[data-file]", bindFile);
  each("input[data-filter]", bindFilter);

  // A save button marked data-save-on-change stays disabled until a field of its form
  // differs from the loaded page. Without this script the button simply stays enabled.
  function formState(form) {
    return Array.prototype.map.call(form.elements, function (field) {
      if (!field.name || field.type === "hidden") {
        return "";
      }
      return field.name + "=" + (field.type === "checkbox" ? field.checked : field.value);
    }).join("&");
  }

  each("[data-save-on-change]", function (button) {
    var form = button.form;
    if (!form) {
      return;
    }
    var initial = formState(form);
    function refresh() {
      button.disabled = formState(form) === initial;
    }
    form.addEventListener("input", refresh);
    form.addEventListener("change", refresh);
    refresh();
  });
})();
