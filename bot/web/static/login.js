/* Login page: a show/hide button for the admin password (inputs marked data-reveal).
   Public file: it holds no data and only switches the field type. */
(function () {
  "use strict";

  var fields = document.querySelectorAll("input[data-reveal]");
  Array.prototype.forEach.call(fields, function (input) {
    var box = input.parentNode;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "ic eye";
    button.textContent = "👁";
    button.setAttribute("aria-label", "Show password");
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      button.setAttribute("aria-pressed", show ? "true" : "false");
      button.setAttribute("aria-label", show ? "Hide password" : "Show password");
      input.focus();
    });
    box.classList.add("ic1");
    box.appendChild(button);
  });
})();
