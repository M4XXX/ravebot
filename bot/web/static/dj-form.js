/* Add and edit DJ page (one form): Discord check, poster lineup preview and Discord lineup mock.
   All DOM is built with createElement/textContent; nothing is inserted as HTML. */
(function () {
  "use strict";

  var PREVIEW_DELAY = 500;
  var form = document.querySelector('form[action="/djs/add"], form[action="/djs/edit"]');
  if (!form) {
    return;
  }
  var csrf = form.querySelector('input[name="csrf"]');
  var nameInput = form.querySelector('input[name="name"]');
  var idInput = form.querySelector('input[name="discord_id"]');
  // The Discord user name (input name="discord_name"); absent when editing a Discord DJ.
  var userInput = form.querySelector('input[name="discord_name"]');
  var logoInput = form.querySelector('input[name="logo"]');
  var idField = form.querySelector('input[name="id"]'); // only when editing
  var checkButton = document.querySelector("[data-dj-check]");
  var resultBox = document.querySelector("[data-dj-result]");
  var posterImg = document.querySelector("[data-dj-poster]");
  var discordBox = document.querySelector("[data-dj-discord]");
  if (!csrf || !nameInput || !idInput || !logoInput || !resultBox) {
    return;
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

  function clear(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  // --- Discord check ---------------------------------------------------------------

  var checkSerial = 0;

  function showResult(data) {
    clear(resultBox);
    var warn = data.state === "unknown" || data.state === "not_member" ||
      data.state === "guest_pending" || data.state === "already_dj" ||
      data.state === "invalid" || data.sees_channel === false;
    var row = el("div", warn ? "row warn" : "row");
    if (data.avatar) {
      var avatar = el("img", "av");
      avatar.src = data.avatar;
      avatar.alt = "";
      row.appendChild(avatar);
    } else {
      row.appendChild(el("div", "av"));
    }
    var who = el("div", "who");
    who.appendChild(el("b", "", data.name || (data.state === "guest" ? "Guest" : "Discord user")));
    who.appendChild(el("small", "", data.text));
    row.appendChild(who);
    if (data.discord_id) {
      who.appendChild(el("small", "", "Discord user ID " + data.discord_id));
    }
    if (data.will_be) {
      row.appendChild(el("span", "tag", "Will be: " + data.will_be));
    }
    resultBox.appendChild(row);
  }

  function showCheckError(text) {
    clear(resultBox);
    resultBox.appendChild(el("p", "msg err", text));
  }

  function runCheck() {
    var serial = ++checkSerial;
    if (checkButton) {
      checkButton.disabled = true;
    }
    var body = new FormData();
    body.append("csrf", csrf.value);
    // A disabled input is not sent, the same as when the form is submitted.
    if (!idInput.disabled) {
      body.append("discord_id", idInput.value);
    }
    if (userInput && !userInput.disabled) {
      body.append("discord_name", userInput.value);
    }
    fetch("/djs/check", { method: "POST", body: body, credentials: "same-origin" })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (!response.ok || type.indexOf("application/json") !== 0) {
          throw new Error("bad response");
        }
        return response.json();
      })
      .then(function (data) {
        if (serial === checkSerial) {
          showResult(data);
        }
      })
      .catch(function () {
        if (serial === checkSerial) {
          showCheckError("The check could not be made. Try again.");
        }
      })
      .then(function () {
        if (serial === checkSerial && checkButton) {
          checkButton.disabled = false;
        }
      });
  }

  if (checkButton) {
    checkButton.addEventListener("click", runCheck);
  }

  function onDiscordInput() {
    checkSerial++; // an answer for the old ID or name no longer applies
    if (checkButton) {
      checkButton.disabled = false;
    }
    clear(resultBox);
    exclusive();
  }

  // ID or name, never both: a value in one disables the other (a disabled input is not
  // submitted). With both filled (a refused form shown again) both stay usable, so the
  // admin can clear one. A read-only ID (editing) never takes part.
  function exclusive() {
    if (!userInput || idInput.readOnly) {
      return;
    }
    var hasId = idInput.value.trim() !== "";
    var hasName = userInput.value.trim() !== "";
    idInput.disabled = hasName && !hasId;
    userInput.disabled = hasId && !hasName;
  }

  idInput.addEventListener("input", onDiscordInput);
  if (userInput) {
    userInput.addEventListener("input", onDiscordInput);
  }
  exclusive();

  if (idField) {
    runCheck(); // editing: show the status of the saved Discord ID or name on page open
  }

  // --- Discord lineup mock ---------------------------------------------------------------

  function buildDiscord() {
    if (!discordBox) {
      return;
    }
    clear(discordBox);
    var shown = nameInput.value.trim() || "New DJ";
    var dc = el("div", "dc");
    var bot = el("div", "bot");
    bot.appendChild(el("div", "bav"));
    var main = el("div");
    main.style.minWidth = "0";
    var nm = el("div", "nm", "RaveBot");
    nm.appendChild(el("span", "bt", "APP"));
    nm.appendChild(el("span", "when", "Today at 18:00"));
    main.appendChild(nm);
    var em = el("div", "em");
    em.appendChild(el("b", "", discordBox.dataset.title || ""));
    var date = el("div", "", (discordBox.dataset.date || "") + " " + ((discordBox.dataset.times || "").split("|")[0]));
    date.style.fontSize = "13px";
    date.style.marginTop = "2px";
    em.appendChild(date);
    var rows = el("div", "rows");
    // The sample event comes from the server (same one as the poster preview).
    var data = discordBox.dataset;
    var times = (data.times || "").split("|");
    var names = (data.names || "").split("|");
    var djs = [[names[0] || "", ""], [shown, "new"], [names[1] || "", ""]];
    djs.forEach(function (dj, index) {
      var row = el("div");
      row.appendChild(el("b", "", "Slot " + (index + 1)));
      row.appendChild(el("span", "", " \u00b7 " + (times[index] || "") + " \u00b7 "));
      row.appendChild(el("span", dj[1], dj[0]));
      rows.appendChild(row);
    });
    em.appendChild(rows);
    main.appendChild(em);
    bot.appendChild(main);
    dc.appendChild(bot);
    discordBox.appendChild(dc);
  }

  // --- poster lineup preview -------------------------------------------------------------

  var previewTimer = null;
  var previewPending = false;
  var previewQueued = false;
  var previewUrl = null;
  var previewNote = null;

  function showPreviewNote(text) {
    if (!posterImg) {
      return;
    }
    if (!text) {
      if (previewNote) {
        previewNote.hidden = true;
      }
      return;
    }
    if (!previewNote) {
      previewNote = el("p", "msg err");
      previewNote.setAttribute("role", "status");
      posterImg.parentNode.insertBefore(previewNote, posterImg.nextSibling);
    }
    previewNote.textContent = text;
    previewNote.hidden = false;
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(function () {
      previewTimer = null;
      if (previewPending) {
        previewQueued = true;
      } else {
        requestPreview();
      }
    }, PREVIEW_DELAY);
  }

  // One request at a time (the server renders one after another); a change made while a
  // request is in flight sends the newest name and logo once it is done.
  function requestPreview() {
    if (!posterImg) {
      return;
    }
    if (!nameInput.value.trim()) {
      posterImg.hidden = true;
      showPreviewNote("");
      return;
    }
    previewPending = true;
    var body = new FormData();
    body.append("csrf", csrf.value);
    body.append("name", nameInput.value);
    if (idField) {
      body.append("id", idField.value); // the server uses the saved logo if none is picked
    }
    if (logoInput.files && logoInput.files.length > 0) {
      body.append("logo", logoInput.files[0]);
    }
    fetch("/djs/preview/poster", { method: "POST", body: body, credentials: "same-origin" })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (response.ok && type.indexOf("image/jpeg") === 0) {
          return response.blob().then(function (blob) {
            if (previewUrl) {
              URL.revokeObjectURL(previewUrl);
            }
            previewUrl = URL.createObjectURL(blob);
            posterImg.src = previewUrl;
            posterImg.hidden = false;
            showPreviewNote("");
          });
        }
        if (type.indexOf("text/plain") === 0) {
          return response.text().then(showPreviewNote);
        }
        showPreviewNote("The preview could not be made. Reload the page and try again.");
        return null;
      })
      .catch(function () {
        showPreviewNote("The preview could not be made. Check the connection and try again.");
      })
      .then(function () {
        previewPending = false;
        if (previewQueued) {
          previewQueued = false;
          requestPreview();
        }
      });
  }

  nameInput.addEventListener("input", function () {
    buildDiscord();
    schedulePreview();
  });
  logoInput.addEventListener("change", schedulePreview);

  buildDiscord();
  if (nameInput.value.trim()) {
    schedulePreview();
  }
})();
