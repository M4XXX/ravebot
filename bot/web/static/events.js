/* Event overview page script: the book popup with DJ search, the DJ info popup with
   cancel, and the remembered "Show past events" / sort choice. It reads only data-*
   attributes the server writes and builds DOM with createElement/textContent. The
   server checks every booking and cancel again. */
(function () {
  "use strict";

  var STORE = "ravebot.events.view";
  var bookForm = document.getElementById("ev-book-form");
  var cancelForm = document.getElementById("ev-cancel-form");
  var eventForm = document.getElementById("ev-event-form");
  var cardsBox = document.getElementById("ev-cards");
  var cards = {};
  var openPop = null;

  try {
    cards = JSON.parse(cardsBox ? cardsBox.getAttribute("data-cards") || "{}" : "{}");
  } catch (e) {
    cards = {};
  }

  // --- remembered view ---------------------------------------------------------------

  function storeView(past, order) {
    try {
      localStorage.setItem(STORE, JSON.stringify({ past: past, order: order }));
    } catch (e) {
      /* storage blocked: the links still work */
    }
  }

  // The view the server rendered (also right on an error page shown at /events/book).
  function currentView() {
    var bar = document.querySelector(".ev-bar");
    return {
      past: bar ? bar.getAttribute("data-past") === "1" : false,
      order: bar && bar.getAttribute("data-order") === "desc" ? "desc" : "asc"
    };
  }

  (function applyStored() {
    // Only the plain page: an error page keeps the POST URL and its message.
    var params = new URLSearchParams(location.search);
    if (location.pathname !== "/events" || params.has("past") || params.has("order") || params.has("done")) {
      return;
    }
    var stored = null;
    try {
      stored = JSON.parse(localStorage.getItem(STORE) || "null");
    } catch (e) {
      stored = null;
    }
    if (!stored || (!stored.past && stored.order !== "desc")) {
      return;
    }
    var next = new URLSearchParams();
    if (stored.past) {
      next.set("past", "1");
    }
    next.set("order", stored.order === "desc" ? "desc" : "asc");
    location.replace("/events?" + next.toString());
  })();

  document.querySelectorAll(".ev-past").forEach(function (link) {
    link.addEventListener("click", function () {
      var view = currentView();
      storeView(!view.past, view.order);
    });
  });
  document.querySelectorAll(".ev-sort").forEach(function (link) {
    link.addEventListener("click", function () {
      storeView(currentView().past, link.getAttribute("data-order") === "desc" ? "desc" : "asc");
    });
  });

  // --- popups ------------------------------------------------------------------------

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = text;
    }
    return node;
  }

  function close() {
    if (openPop) {
      openPop.hidden = true;
      openPop = null;
    }
  }

  function place(pop, anchor) {
    pop.hidden = false; // offsetParent is null while the popup is hidden
    var host = pop.offsetParent || document.body;
    var hostBox = host.getBoundingClientRect();
    var box = anchor.getBoundingClientRect();
    var left = box.left - hostBox.left;
    var maxLeft = hostBox.width - pop.offsetWidth - 4;
    pop.style.left = Math.max(0, Math.min(left, maxLeft)) + "px";
    pop.style.top = box.bottom - hostBox.top + 6 + "px";
    openPop = pop;
  }

  function setField(form, name, value) {
    form.querySelector('input[name="' + name + '"]').value = value;
  }

  function filterDjs(text) {
    var needle = text.trim().toLowerCase();
    bookForm.querySelectorAll('.ev-list button[name="dj"]').forEach(function (button) {
      button.hidden = needle !== "" && button.textContent.toLowerCase().indexOf(needle) === -1;
    });
  }

  function openBook(button) {
    close();
    setField(bookForm, "uid", button.getAttribute("data-uid"));
    setField(bookForm, "slot", button.getAttribute("data-slot"));
    bookForm.querySelector("[data-title]").textContent =
      "Book a DJ for Slot " + button.getAttribute("data-slot") + ", " + button.getAttribute("data-time");
    var search = document.getElementById("ev-search");
    if (search) {
      search.value = "";
      filterDjs("");
    }
    place(bookForm, button);
    if (search) {
      search.focus();
    }
  }

  function openDj(button) {
    close();
    var id = button.getAttribute("data-dj");
    var card = cards[id] || { name: button.textContent, discord: null, bookings: [] };
    var past = button.getAttribute("data-past") === "1";
    setField(cancelForm, "uid", button.getAttribute("data-uid"));
    setField(cancelForm, "slot", button.getAttribute("data-slot"));
    setField(cancelForm, "dj", id);

    var info = cancelForm.querySelector("[data-info]");
    info.replaceChildren();
    info.hidden = false;
    cancelForm.querySelector("[data-confirm]").hidden = true;
    info.appendChild(el("h4", "", card.name));
    var list = el("dl");
    list.appendChild(el("dt", "", "Discord"));
    list.appendChild(el("dd", "", card.discord || "-"));
    list.appendChild(el("dt", "", "Upcoming"));
    var upcoming = el("dd");
    if (card.bookings && card.bookings.length) {
      card.bookings.forEach(function (line) {
        upcoming.appendChild(el("div", "", line));
      });
    } else {
      upcoming.textContent = "-";
    }
    list.appendChild(upcoming);
    info.appendChild(list);

    var actions = el("div", "racts");
    if (!past) {
      var cancel = el("button", "btn red sm", "Cancel booking");
      cancel.type = "button";
      cancel.addEventListener("click", function () {
        info.hidden = true;
        cancelForm.querySelector("[data-confirm]").hidden = false;
      });
      actions.appendChild(cancel);
    }
    var edit = el("a", "btn g sm", "Edit DJ →");
    edit.href = "/djs/edit?id=" + encodeURIComponent(id);
    actions.appendChild(edit);
    var shut = el("button", "btn g sm", "Close");
    shut.type = "button";
    shut.addEventListener("click", close);
    actions.appendChild(shut);
    info.appendChild(actions);
    place(cancelForm, button);
  }

  function names(button, attr) {
    try {
      var list = JSON.parse(button.getAttribute(attr) || "[]");
      return Array.isArray(list) ? list : [];
    } catch (e) {
      return [];
    }
  }

  function openEvent(button) {
    close();
    setField(eventForm, "uid", button.getAttribute("data-uid"));
    eventForm.querySelector("[data-title]").textContent =
      button.getAttribute("data-event") + " \u00b7 " + button.getAttribute("data-date");
    var people = eventForm.querySelector("[data-people]");
    people.replaceChildren();
    var dm = names(button, "data-dm");
    var hand = names(button, "data-hand");
    people.appendChild(el("dt", "", "Get a DM"));
    people.appendChild(el("dd", "", dm.length ? dm.join(", ") : "-"));
    if (hand.length) {
      people.appendChild(el("dt", "", "Tell by hand"));
      people.appendChild(el("dd", "", hand.join(", ")));
    }
    eventForm.querySelector("[data-info]").hidden = false;
    eventForm.querySelector("[data-confirm]").hidden = true;
    place(eventForm, button);
  }

  document.addEventListener("click", function (event) {
    var target = event.target instanceof Element ? event.target : null;
    if (!target) {
      return;
    }
    var book = target.closest(".ev-book");
    var dj = target.closest(".ev-dj");
    var status = target.closest(".ev-status");
    if (status && eventForm) {
      event.stopPropagation();
      openEvent(status);
    } else if (book && bookForm) {
      event.stopPropagation();
      openBook(book);
    } else if (dj && cancelForm) {
      event.stopPropagation();
      openDj(dj);
    } else if (target.closest("[data-close]")) {
      close();
    } else if (target.closest("[data-ask]")) {
      var askForm = target.closest("form");
      askForm.querySelector("[data-info]").hidden = true;
      askForm.querySelector("[data-confirm]").hidden = false;
    } else if (target.closest("[data-back]")) {
      var backForm = target.closest("form");
      backForm.querySelector("[data-confirm]").hidden = true;
      backForm.querySelector("[data-info]").hidden = false;
    } else if (openPop && !openPop.contains(target)) {
      close();
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      close();
    }
  });

  var search = document.getElementById("ev-search");
  if (search) {
    search.addEventListener("input", function () {
      filterDjs(search.value);
    });
    search.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault(); // Enter must not submit the first DJ by accident
      }
    });
  }
})();
