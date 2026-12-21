// Poster template editor of the admin page ("Poster"). Plain JavaScript, no libraries.
// Reads the template from the JSON block #poster-template, lets the admin move and resize
// one box per element on the poster canvas, and writes the edited template into the hidden
// `template` field of the save form. The server checks every value again.
// Texts are set with textContent only.
(function () {
  "use strict";

  // Mirrors bot/poster/template.py.
  var CANVAS_W = 1080;
  var DEFAULT_RATIO = "9:16";
  var RATIOS = { "9:16": 1920, "2:3": 1620, "5:7": 1512, "3:4": 1440, "4:5": 1350 }; // height
  var MIN_LOGO_SCALE = 50;
  var MAX_LOGO_SCALE = 200;
  var MIN_LOGO_WIDTH = 10;
  var MAX_LOGO_WIDTH = 60;
  var MIN_BOX = 20;
  var MIN_SIZE = 8;
  var MAX_SIZE = 300;
  var MAX_DARKEN = 90;
  var MAX_FROST_BLUR = 40;
  var MIN_FROST_TONE = -100;
  var MAX_FROST_TONE = 100;
  var DETAIL_POSITIONS = [[false, "below the name"], [true, "above the name"]];
  var MAX_TWO_COLUMN_ABOVE = 100;
  var MAX_TEXT_BOXES = 10;
  var MAX_SHAPES = 10; // of each shape type
  var MIN_GLOW = 2;
  var MAX_GLOW = 40;
  var MIN_THICKNESS = 1;
  var MAX_THICKNESS = 40;
  var MAX_RADIUS = 200;
  var MAX_SHADOW_OFFSET = 20;
  var MAX_SHADOW_BLUR = 20;
  var MAX_PERCENT = 100;
  var MAX_ANGLE = 360;
  var MAX_TEXT_LENGTH = 200;
  var MAX_PREVIEW_COUNT = 100;
  var MAX_IMAGES = 10;
  var MAX_PRESET_NAME = 40;
  var MAX_PRESETS = 20;
  var IMAGE_TYPE = "image";
  var TITLE_SOURCES = [["text", "Text"], ["image", "Image"]];
  var TEXT_TYPE = "text";
  var TEXT_KINDS = ["title", "date", "subtitle", "footer", TEXT_TYPE];
  var SHAPE_TYPES = ["line", "frame"];
  // Effects are offered for these (not for the club logo and the QR code).
  var EFFECT_TYPES = TEXT_KINDS.concat(["lineup"], SHAPE_TYPES);
  var LABELS = {
    title: "Title",
    date: "Date",
    subtitle: "Subtitle",
    lineup: "DJ lineup",
    club_logo: "Club logo",
    qr: "QR code",
    footer: "Footer text",
    text: "Own text",
    line: "Line",
    frame: "Frame",
    image: "Image"
  };
  var DATE_FORMATS = [
    ["weekday_dmy", "Saturday 14.11.2026"],
    ["dmy", "14.11.2026"],
    ["iso", "2026-11-14"]
  ];
  var TIME_FORMATS = [["24h", "21:00"], ["12h", "9:00 PM"]];
  var PART_KINDS = ["time", "name", "genre", "logo"];
  var PART_ALIGNS = [["left", "left"], ["center", "centre"], ["right", "right"]];
  var PART_PLACES = ["column", "above", "below"];
  var PART_LABELS = { time: "Time", name: "Name", genre: "Genre", logo: "DJ logo" };
  var PLACE_LABELS = { column: "own column", above: "above the name", below: "below the name" };
  var MAX_TIME_COLORS = 4;
  var MAX_TIME_RUN = 12;
  var LOGO_SIDES = [["right", "right"], ["left", "left"]];
  var SNAP_DISTANCE = 8; // screen pixels, converted to canvas pixels per drag
  var PREVIEW_DELAY = 500; // ms after the last change
  var PLACEHOLDERS =
    "{title} {date} {start_time} {location} {genre} {notes} {timezone} {dj_count}";

  var templateBlock = document.getElementById("poster-template");
  var canvas = document.getElementById("pe-canvas");
  if (!templateBlock || !canvas) {
    return;
  }
  var template = JSON.parse(templateBlock.textContent);
  var fonts = JSON.parse(document.getElementById("poster-fonts").textContent);
  var imagesBlock = document.getElementById("poster-images");
  var images = imagesBlock ? JSON.parse(imagesBlock.textContent) : [];

  var list = document.getElementById("pe-elements");
  var addButton = document.getElementById("pe-add");
  var addButtons = {
    line: document.getElementById("pe-add-line"),
    frame: document.getElementById("pe-add-frame")
  };
  var addImageButton = document.getElementById("pe-add-image");
  var darken = document.getElementById("pe-darken");
  var outline = document.getElementById("pe-outline");
  var ratio = document.getElementById("pe-ratio");
  var fontAll = document.getElementById("pe-font-all");
  var fontAllApply = document.getElementById("pe-font-all-apply");
  var background = document.getElementById("pe-bg");
  var status = document.getElementById("pe-status");
  var heading = document.getElementById("pe-selected");
  var props = document.getElementById("pe-props");
  var count = document.getElementById("pe-count");
  var minus = document.getElementById("pe-minus");
  var plus = document.getElementById("pe-plus");
  var eventPicker = document.getElementById("pe-event");
  var saveForm = document.getElementById("pe-save");
  var resetForm = document.getElementById("pe-reset");
  var wrap = document.getElementById("pe-wrap");
  var fsButton = document.getElementById("pe-fs");
  var fsExit = document.getElementById("pe-fs-exit");
  var csrf = saveForm.querySelector('input[name="csrf"]').value;
  var presetSelect = document.getElementById("pe-preset");
  var basedOn = document.getElementById("pe-based-on");
  var modifiedMark = document.getElementById("pe-modified");
  var presetReset = document.getElementById("pe-preset-reset");
  var presetSave = document.getElementById("pe-preset-save");
  var presetUpdate = document.getElementById("pe-preset-update");
  var presetDelete = document.getElementById("pe-preset-delete");
  var presetsBlock = document.getElementById("poster-presets");
  var basedOnBlock = document.getElementById("poster-based-on");
  var presets = presetsBlock ? JSON.parse(presetsBlock.textContent) : [];
  var base = basedOnBlock
    ? JSON.parse(basedOnBlock.textContent)
    : { ref: "", name: "", removed: false };
  var loaded = null; // canonical form of the template as last loaded or stored

  var boxes = {}; // element id -> box node
  var positionFields = {}; // x, y, w, h -> input of the selected element
  var selectedId = null;
  // A page re-rendered with kept edits (refused save, Cancel) holds unsaved changes.
  var dirty = document.getElementById("pe-editor").dataset.edited === "1";
  var leaving = false;
  var previewPending = false; // a preview request is in flight
  var previewQueued = false; // the template changed while it was in flight
  var previewTimer = null;
  var previewUrl = null;
  var drag = null;

  // ---- helpers ----

  function node(tag, attributes, text) {
    var result = document.createElement(tag);
    Object.keys(attributes || {}).forEach(function (name) {
      result.setAttribute(name, attributes[name]);
    });
    if (text !== undefined) {
      result.textContent = text;
    }
    return result;
  }

  // The height of the poster in the chosen format; the width is always CANVAS_W.
  function canvasH() {
    return RATIOS[template.ratio] || RATIOS[DEFAULT_RATIO];
  }

  function clamp(value, low, high) {
    return Math.min(Math.max(value, low), high);
  }

  function find(id) {
    for (var i = 0; i < template.elements.length; i++) {
      if (template.elements[i].id === id) {
        return template.elements[i];
      }
    }
    return null;
  }

  function textBoxCount() {
    return template.elements.filter(function (e) {
      return e.type === TEXT_TYPE;
    }).length;
  }

  function shapeCount(type) {
    return template.elements.filter(function (e) {
      return e.type === type;
    }).length;
  }

  function imageCount() {
    return template.elements.filter(function (e) {
      return e.type === IMAGE_TYPE;
    }).length;
  }

  // The name of an uploaded image, or null when the id is not in the list.
  function imageName(id) {
    for (var i = 0; i < images.length; i++) {
      if (images[i].id === id) {
        return images[i].name;
      }
    }
    return null;
  }

  function isShape(element) {
    return SHAPE_TYPES.indexOf(element.type) >= 0;
  }

  function label(element) {
    if (element.type === IMAGE_TYPE) {
      var shownName = imageName(element.asset);
      return shownName === null ? "Image (" + element.id + ")" : "Image: " + shownName;
    }
    if (element.type !== TEXT_TYPE) {
      return LABELS[element.type] || element.type;
    }
    var shown = element.text.trim();
    if (!shown) {
      return LABELS.text;
    }
    return shown.length > 24 ? shown.slice(0, 23) + "…" : shown;
  }

  // The text on the canvas box. Only the editor shows the image placeholders.
  function canvasLabel(element) {
    if (element.type === IMAGE_TYPE) {
      var name = imageName(element.asset);
      return "Image: " + (name === null ? "none" : name);
    }
    if (element.type === "title" && element.source === "image") {
      return "Title (image)";
    }
    return label(element);
  }

  function changed() {
    dirty = true;
    showModified();
    schedulePreview();
  }

  // Keeps the box inside the canvas and at least MIN_BOX in size, in whole pixels.
  // A line's height is only its grab area: the line itself is `thickness` px high and
  // centred in the box.
  function fit(element) {
    element.w = clamp(Math.round(element.w), MIN_BOX, CANVAS_W);
    element.h = clamp(Math.round(element.h), MIN_BOX, canvasH());
    element.x = clamp(Math.round(element.x), 0, CANVAS_W - element.w);
    element.y = clamp(Math.round(element.y), 0, canvasH() - element.h);
    capThickness(element);
  }

  // A frame's border may not be thicker than half of its shorter side (the server rule).
  // Returns true when the thickness had to be reduced.
  function capThickness(element) {
    if (element.type !== "frame") {
      return false;
    }
    var most = Math.max(MIN_THICKNESS, Math.floor(Math.min(element.w, element.h) / 2));
    if (element.thickness > most) {
      element.thickness = most;
      return true;
    }
    return false;
  }

  // ---- canvas ----

  function place(element) {
    var box = boxes[element.id];
    box.style.left = (element.x / CANVAS_W) * 100 + "%";
    box.style.top = (element.y / canvasH()) * 100 + "%";
    box.style.width = (element.w / CANVAS_W) * 100 + "%";
    box.style.height = (element.h / canvasH()) * 100 + "%";
    box.classList.toggle("off", !element.enabled);
    box.classList.toggle("sel", element.id === selectedId);
    box.classList.toggle("ph", element.type === IMAGE_TYPE && imageName(element.asset) === null);
    box.firstChild.textContent = canvasLabel(element);
  }

  function drawCanvas() {
    canvas.style.setProperty("--pe-h", String(canvasH()));
    Object.keys(boxes).forEach(function (id) {
      boxes[id].remove();
    });
    boxes = {};
    template.elements.forEach(function (element) {
      var box = node("div", {
        "class": "ed-box",
        tabindex: "0",
        role: "button",
        "aria-label": label(element)
      });
      box.dataset.id = element.id;
      box.appendChild(node("span", {}, ""));
      box.appendChild(node("div", { "class": "grip", "aria-hidden": "true" }));
      box.addEventListener("pointerdown", startDrag);
      box.addEventListener("keydown", nudge);
      box.addEventListener("focus", function () {
        if (selectedId !== element.id) {
          select(element.id);
        }
      });
      canvas.appendChild(box);
      boxes[element.id] = box;
      place(element);
    });
  }

  // Screen pixels per canvas pixel; changes when the canvas is resized (full screen,
  // window size).
  function displayScale() {
    return canvas.getBoundingClientRect().width / CANVAS_W;
  }

  function startDrag(event) {
    if (event.button !== 0) {
      return;
    }
    var box = event.currentTarget;
    var element = find(box.dataset.id);
    select(element.id);
    box.focus();
    event.preventDefault();
    box.setPointerCapture(event.pointerId);
    var scale = displayScale();
    drag = {
      element: element,
      resize: event.target.classList.contains("grip"),
      startX: event.clientX,
      startY: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      x: element.x,
      y: element.y,
      w: element.w,
      h: element.h,
      scale: scale,
      snapDistance: SNAP_DISTANCE / scale, // canvas pixels
      lines: snapLines(element),
      used: {}, // lines that snapped in this drag ("x:540"), never snapped again
      held: { x: null, y: null } // the snap (and its guide) each axis keeps while near
    };
    box.addEventListener("pointermove", moveDrag);
    box.addEventListener("pointerup", endDrag);
    box.addEventListener("pointercancel", endDrag);
  }

  function moveDrag(event) {
    if (!drag) {
      return;
    }
    var e = drag.element;
    drag.lastX = event.clientX;
    drag.lastY = event.clientY;
    var dx = (event.clientX - drag.startX) / drag.scale;
    var dy = (event.clientY - drag.startY) / drag.scale;
    if (drag.resize) {
      e.w = clamp(Math.round(drag.w + dx), MIN_BOX, CANVAS_W - e.x);
      e.h = clamp(Math.round(drag.h + dy), MIN_BOX, canvasH() - e.y);
      // Only the moved edges (right, bottom) snap.
      e.w = clamp(Math.round(e.w + snap("x", [e.x + e.w], e.w, MIN_BOX, CANVAS_W - e.x)),
        MIN_BOX, CANVAS_W - e.x);
      e.h = clamp(Math.round(e.h + snap("y", [e.y + e.h], e.h, MIN_BOX, canvasH() - e.y)),
        MIN_BOX, canvasH() - e.y);
    } else {
      e.x = clamp(Math.round(drag.x + dx), 0, CANVAS_W - e.w);
      e.y = clamp(Math.round(drag.y + dy), 0, canvasH() - e.h);
      e.x = clamp(Math.round(e.x + snap("x", [e.x, e.x + e.w / 2, e.x + e.w], e.x, 0,
        CANVAS_W - e.w)), 0, CANVAS_W - e.w);
      e.y = clamp(Math.round(e.y + snap("y", [e.y, e.y + e.h / 2, e.y + e.h], e.y, 0,
        canvasH() - e.h)), 0, canvasH() - e.h);
    }
    if (e.x !== drag.x || e.y !== drag.y || e.w !== drag.w || e.h !== drag.h) {
      if (capThickness(e)) {
        drag.thicknessCapped = true;
      }
      changed();
    }
    place(e);
    showPosition(e);
  }

  function endDrag(event) {
    var box = event.currentTarget;
    box.removeEventListener("pointermove", moveDrag);
    box.removeEventListener("pointerup", endDrag);
    box.removeEventListener("pointercancel", endDrag);
    if (box.hasPointerCapture(event.pointerId)) {
      box.releasePointerCapture(event.pointerId);
    }
    if (drag) {
      release("x");
      release("y");
    }
    var capped = drag && drag.thicknessCapped;
    drag = null;
    if (capped) {
      drawProps(); // show the reduced frame thickness
    }
  }

  // The canvas changed size: a running drag continues from where the box and the pointer
  // are now, with the new scale (and snap distance).
  function rescale() {
    if (!drag) {
      return;
    }
    var scale = displayScale();
    if (!scale) {
      return;
    }
    var e = drag.element;
    drag.startX = drag.lastX;
    drag.startY = drag.lastY;
    drag.x = e.x;
    drag.y = e.y;
    drag.w = e.w;
    drag.h = e.h;
    drag.scale = scale;
    drag.snapDistance = SNAP_DISTANCE / scale;
  }

  // ---- snapping (pointer drags only; keys and number fields never snap) ----

  // Candidate lines in canvas pixels: the canvas centre lines and the edges and centre
  // lines of every other shown box.
  function snapLines(moving) {
    var lines = { x: [CANVAS_W / 2], y: [canvasH() / 2] };
    template.elements.forEach(function (other) {
      if (other.id === moving.id || !other.enabled) {
        return;
      }
      lines.x.push(other.x, other.x + other.w / 2, other.x + other.w);
      lines.y.push(other.y, other.y + other.h / 2, other.y + other.h);
    });
    return lines;
  }

  // Returns how far to shift the box on one axis so that one of its own lines
  // (`positions`, before snapping) sits on a candidate line; 0 for no snap.
  // `value` is the coordinate the shift applies to (x/y for a move, w/h for a resize)
  // and `low`..`high` its allowed range: a line the box cannot reach there is skipped.
  // Each line snaps once per drag: it holds (with its guide) while the pointer stays
  // within SNAP_DISTANCE screen pixels and is used up once the box leaves it.
  function snap(axis, positions, value, low, high) {
    var held = drag.held[axis];
    if (held) {
      var shift = held.line - positions[held.index];
      if (Math.abs(shift) <= drag.snapDistance) {
        return shift;
      }
      release(axis);
    }
    var best = null;
    positions.forEach(function (position, index) {
      drag.lines[axis].forEach(function (line) {
        var distance = Math.abs(line - position);
        var target = Math.round(value + line - position);
        if (distance <= drag.snapDistance && !drag.used[axis + ":" + line] &&
            target >= low && target <= high &&
            (best === null || distance < best.distance)) {
          best = { line: line, index: index, distance: distance };
        }
      });
    });
    if (best === null) {
      return 0;
    }
    drag.used[axis + ":" + best.line] = true;
    best.guide = showGuide(axis, best.line);
    drag.held[axis] = best;
    return best.line - positions[best.index];
  }

  // Ends the snap on one axis and removes its guide.
  function release(axis) {
    var held = drag.held[axis];
    if (held) {
      held.guide.remove();
      drag.held[axis] = null;
    }
  }

  function showGuide(axis, line) {
    var guide = node("div", { "class": "ed-guide", "aria-hidden": "true" });
    var style = guide.style;
    style.position = "absolute";
    style.pointerEvents = "none";
    style.zIndex = "3";
    style.background = "#ff2ad4";
    if (axis === "x") {
      style.top = "0";
      style.bottom = "0";
      style.width = "1px";
      style.left = (line / CANVAS_W) * 100 + "%";
    } else {
      style.left = "0";
      style.right = "0";
      style.height = "1px";
      style.top = (line / canvasH()) * 100 + "%";
    }
    canvas.appendChild(guide);
    return guide;
  }

  function nudge(event) {
    var steps = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1]
    };
    var step = steps[event.key];
    if (!step) {
      return;
    }
    event.preventDefault();
    var element = find(event.currentTarget.dataset.id);
    var by = event.shiftKey ? 10 : 1;
    element.x += step[0] * by;
    element.y += step[1] * by;
    fit(element);
    changed();
    place(element);
    showPosition(element);
  }

  // ---- element list ----

  function drawList() {
    list.replaceChildren();
    template.elements.forEach(function (element) {
      var item = node("li", element.id === selectedId ? { "class": "sel" } : {});
      var toggle = node("input", { type: "checkbox", "aria-label": "Show " + label(element) });
      toggle.checked = element.enabled;
      toggle.addEventListener("change", function () {
        element.enabled = toggle.checked;
        changed();
        place(element);
      });
      var pick = node("button", { type: "button", "class": "pick" }, label(element));
      pick.addEventListener("click", function () {
        select(element.id);
        boxes[element.id].focus(); // arrow keys move the box right away
      });
      item.appendChild(toggle);
      item.appendChild(pick);
      if (element.type === TEXT_TYPE || element.type === IMAGE_TYPE || isShape(element)) {
        var remove = node(
          "button",
          { type: "button", "class": "x", "aria-label": "Remove " + label(element) },
          "×"
        );
        remove.addEventListener("click", function () {
          removeElement(element.id);
        });
        item.appendChild(remove);
      }
      list.appendChild(item);
    });
    addButton.disabled = textBoxCount() >= MAX_TEXT_BOXES;
    SHAPE_TYPES.forEach(function (type) {
      addButtons[type].disabled = shapeCount(type) >= MAX_SHAPES;
    });
    addImageButton.disabled = imageCount() >= MAX_IMAGES;
  }

  function newId(prefix) {
    for (var n = 1; ; n++) {
      if (!find(prefix + n)) {
        return prefix + n;
      }
    }
  }

  // Every effect key at its default (mirrors the defaults of Element in template.py).
  function effectDefaults() {
    return {
      glow: 0,
      glow_color: "",
      shadow: false,
      shadow_x: 4,
      shadow_y: 4,
      shadow_blur: 4,
      shadow_color: "#000000",
      shadow_opacity: 60,
      gradient: false,
      gradient_color: "#FFFFFF",
      gradient_angle: 90,
      asset: 0,
      source: "text"
    };
  }

  function addTextBox() {
    if (textBoxCount() >= MAX_TEXT_BOXES) {
      return;
    }
    var element = {
      id: newId("text"),
      type: TEXT_TYPE,
      x: 32,
      y: 900,
      w: 1016,
      h: 80,
      enabled: true,
      text: "Own text",
      font: fonts.length ? fonts[0].id : "michroma",
      color: "#FFFFFF",
      size: 43,
      frost: false,
      frost_blur: 16,
      frost_tone: 30,
      thickness: 4,
      radius: 0
    };
    Object.assign(element, effectDefaults());
    template.elements.push(element);
    changed();
    drawCanvas();
    select(element.id);
  }

  function addShape(type) {
    if (shapeCount(type) >= MAX_SHAPES) {
      return;
    }
    var element = {
      id: newId(type),
      type: type,
      x: 32,
      y: 900,
      w: 1016,
      h: type === "line" ? 20 : 300,
      enabled: true,
      text: "",
      font: fonts.length ? fonts[0].id : "michroma",
      color: "#FFFFFF",
      size: 43,
      frost: false,
      frost_blur: 16,
      frost_tone: 30,
      thickness: 4,
      radius: type === "frame" ? 20 : 0
    };
    Object.assign(element, effectDefaults());
    template.elements.push(element);
    changed();
    drawCanvas();
    select(element.id);
  }

  function addImage() {
    if (imageCount() >= MAX_IMAGES) {
      return;
    }
    var element = {
      id: newId(IMAGE_TYPE),
      type: IMAGE_TYPE,
      x: 340,
      y: 760,
      w: 400,
      h: 400,
      enabled: true,
      text: "",
      font: fonts.length ? fonts[0].id : "michroma",
      color: "#FFFFFF",
      size: 43,
      frost: false,
      frost_blur: 16,
      frost_tone: 30,
      thickness: 4,
      radius: 0
    };
    Object.assign(element, effectDefaults());
    template.elements.push(element);
    changed();
    drawCanvas();
    select(element.id);
  }

  function removeElement(id) {
    template.elements = template.elements.filter(function (e) {
      return e.id !== id;
    });
    if (selectedId === id) {
      selectedId = null;
    }
    changed();
    drawCanvas();
    refresh();
  }

  // ---- settings of the selected element ----

  function field(labelText, input, wide) {
    var row = node("label", { "class": wide ? "ed-f wide" : "ed-f" });
    row.appendChild(node("span", {}, labelText));
    row.appendChild(input);
    props.appendChild(row);
    return input;
  }

  // `committed` (optional) runs after the value is accepted on `change` (not while typing).
  function numberInput(value, low, high, apply, committed) {
    var input = node("input", {
      "class": "in",
      type: "number",
      min: String(low),
      max: String(high),
      step: "1"
    });
    input.value = String(value);
    input.addEventListener("input", function () {
      var parsed = parseInt(input.value, 10);
      if (!isNaN(parsed)) {
        apply(clamp(parsed, low, high));
        changed();
      }
    });
    input.addEventListener("change", function () {
      var parsed = parseInt(input.value, 10);
      if (isNaN(parsed)) {
        parsed = value;
      }
      value = apply(clamp(parsed, low, high));
      input.value = String(value);
      if (committed) {
        committed();
      }
    });
    return input;
  }

  function selectInput(options, value, apply) {
    var input = node("select", { "class": "in" });
    var known = options.some(function (option) {
      return option[0] === value;
    });
    var asBool = typeof value === "boolean";
    if (!known) {
      options = options.concat([[value, "Removed font (default is used)"]]);
    }
    options.forEach(function (option) {
      input.appendChild(node("option", { value: String(option[0]) }, option[1]));
    });
    input.value = String(value);
    input.addEventListener("change", function () {
      apply(asBool ? input.value === "true" : input.value);
      changed();
    });
    return input;
  }

  function checkbox(value, apply) {
    var input = node("input", { type: "checkbox" });
    input.checked = value;
    input.addEventListener("change", function () {
      apply(input.checked);
      changed();
    });
    return input;
  }

  function fontOptions() {
    return fonts.map(function (font) {
      return [font.id, font.name];
    });
  }

  function frostFields(element) {
    field("Frosted glass behind the box", checkbox(element.frost, function (v) {
      element.frost = v;
      drawProps();
    }));
    if (!element.frost) {
      return;
    }
    field("Blur strength", numberInput(element.frost_blur, 0, MAX_FROST_BLUR, function (v) {
      element.frost_blur = v;
      return v;
    }));
    var tone = node("input", {
      "class": "in",
      type: "range",
      min: String(MIN_FROST_TONE),
      max: String(MAX_FROST_TONE),
      step: "1",
      "aria-label": "Tone, from darker to brighter"
    });
    tone.value = String(element.frost_tone);
    tone.addEventListener("input", function () {
      element.frost_tone = clamp(parseInt(tone.value, 10) || 0, MIN_FROST_TONE, MAX_FROST_TONE);
      changed();
    });
    field("Tone", tone);
    var scale = node("p", { "class": "muted" });
    scale.appendChild(node("span", {}, "Darker"));
    scale.appendChild(node("span", {}, " … "));
    scale.appendChild(node("span", {}, "Brighter"));
    props.appendChild(scale);
  }

  function colorInput(element, key) {
    key = key || "color";
    var input = node("input", { type: "color", "class": "in" });
    input.value = element[key].toLowerCase();
    input.addEventListener("input", function () {
      element[key] = input.value.toUpperCase();
      changed();
    });
    return input;
  }

  function shapeFields(element) {
    field("Colour", colorInput(element));
    field("Thickness (px)", numberInput(element.thickness, MIN_THICKNESS, MAX_THICKNESS,
      function (v) {
        element.thickness = v;
        capThickness(element);
        return element.thickness;
      }));
    if (element.type === "frame") {
      field("Corner radius (px)", numberInput(element.radius, 0, MAX_RADIUS, function (v) {
        element.radius = v;
        return v;
      }));
    }
  }

  function effectFields(element) {
    var shape = isShape(element);
    props.appendChild(node("h4", {}, "Effects"));
    // Glow strength 0 = off, otherwise MIN_GLOW to MAX_GLOW.
    var glowWasOn = element.glow > 0;
    field("Glow strength (0 = off)", numberInput(element.glow, 0, MAX_GLOW, function (v) {
      element.glow = v === 1 ? MIN_GLOW : v;
      return element.glow;
    }, function () {
      if ((element.glow > 0) !== glowWasOn) {
        drawProps(); // show or hide the glow colour fields
      }
    }));
    if (glowWasOn) {
      field("Glow colour: same as " + (shape ? "shape" : "text"),
        checkbox(element.glow_color === "", function (v) {
          element.glow_color = v ? "" : element.color;
          drawProps();
        }));
      if (element.glow_color !== "") {
        field("Glow colour", colorInput(element, "glow_color"));
      }
    }
    field("Drop shadow", checkbox(element.shadow, function (v) {
      element.shadow = v;
      drawProps();
    }));
    if (element.shadow) {
      field("Shadow X", numberInput(element.shadow_x, -MAX_SHADOW_OFFSET, MAX_SHADOW_OFFSET,
        function (v) {
          element.shadow_x = v;
          return v;
        }));
      field("Shadow Y", numberInput(element.shadow_y, -MAX_SHADOW_OFFSET, MAX_SHADOW_OFFSET,
        function (v) {
          element.shadow_y = v;
          return v;
        }));
      field("Shadow blur", numberInput(element.shadow_blur, 0, MAX_SHADOW_BLUR, function (v) {
        element.shadow_blur = v;
        return v;
      }));
      field("Shadow colour", colorInput(element, "shadow_color"));
      field("Shadow opacity (%)", numberInput(element.shadow_opacity, 0, MAX_PERCENT,
        function (v) {
          element.shadow_opacity = v;
          return v;
        }));
    }
    if (shape) {
      return; // a gradient is ignored for lines and frames
    }
    field("Colour gradient", checkbox(element.gradient, function (v) {
      element.gradient = v;
      drawProps();
    }));
    if (element.gradient) {
      field("Second colour", colorInput(element, "gradient_color"));
      field("Angle (0 = left to right, 90 = top to bottom)", numberInput(element.gradient_angle,
        0, MAX_ANGLE, function (v) {
          element.gradient_angle = v;
          return v;
        }));
    }
  }

  function positionField(element, key, labelText) {
    var horizontal = key === "x" || key === "w";
    var limit = horizontal ? CANVAS_W : canvasH();
    var input = numberInput(element[key], key === "w" || key === "h" ? MIN_BOX : 0, limit,
      function (v) {
        element[key] = v;
        var before = element.thickness;
        fit(element);
        place(element);
        if (element.thickness !== before) {
          drawProps(); // show the reduced thickness
        }
        return element[key];
      });
    positionFields[key] = field(labelText, input);
  }

  function showPosition(element) {
    ["x", "y", "w", "h"].forEach(function (key) {
      if (positionFields[key]) {
        positionFields[key].value = String(element[key]);
      }
    });
  }

  // The image select of an image element and of a title in image mode.
  function imageSelect(element) {
    var input = node("select", { "class": "in" });
    input.appendChild(node("option", { value: "0" }, "No image"));
    images.forEach(function (image) {
      input.appendChild(node("option", { value: String(image.id) }, image.name));
    });
    var gone = element.asset !== 0 && imageName(element.asset) === null;
    if (gone) {
      input.appendChild(node("option", { value: String(element.asset) }, "Removed image"));
    }
    input.value = String(element.asset);
    input.addEventListener("change", function () {
      element.asset = parseInt(input.value, 10);
      changed();
      place(element);
      drawProps();
    });
    return input;
  }

  function imageFields(element) {
    field("Image", imageSelect(element));
    if (element.type !== "title" && element.asset !== 0 && imageName(element.asset) === null) {
      props.appendChild(node(
        "p", { "class": "muted" }, "The chosen image was removed. The poster draws nothing here."
      ));
    }
  }

  function titleSourceFields(element) {
    field("Title shown as", selectInput(TITLE_SOURCES, element.source, function (v) {
      element.source = v;
      place(element);
      drawProps();
    }));
    if (element.source === "image") {
      imageFields(element);
      props.appendChild(node(
        "p", { "class": "muted" }, "Without an image the title text is shown."
      ));
    }
  }

  function textFields(element) {
    if (element.type === "title") {
      titleSourceFields(element);
    }
    // No maxlength: browsers count UTF-16 units, the server counts characters.
    var text = node("textarea", { "class": "in" });
    text.value = element.text;
    text.addEventListener("input", function () {
      var characters = Array.from(text.value);
      if (characters.length > MAX_TEXT_LENGTH) {
        text.value = characters.slice(0, MAX_TEXT_LENGTH).join("");
      }
      element.text = text.value;
      changed();
      place(element);
      if (element.type === TEXT_TYPE) {
        drawList();
      }
    });
    field("Text", text, true);
    props.appendChild(node("p", { "class": "muted" }, "Placeholders: " + PLACEHOLDERS));
    field("Font", selectInput(fontOptions(), element.font, function (v) {
      element.font = v;
    }));
    field("Colour", colorInput(element));
    field("Size (px)", numberInput(element.size, MIN_SIZE, MAX_SIZE, function (v) {
      element.size = v;
      return v;
    }));
    if (element.type === "date") {
      field("Date format", selectInput(DATE_FORMATS, template.date_format, function (v) {
        template.date_format = v;
      }));
    }
  }

  function defaultParts(style) {
    function part(kind, x, w, align, place, enabled) {
      return { kind: kind, x: x, w: w, enabled: enabled, align: align, color: "", place: place };
    }
    return [
      part("time", 0, 18, "left", "column", true),
      part("name", 20, 55, "left", "column", true),
      part("genre", 20, 55, "left", "below", style.show_genre),
      part("logo", 80, 20, "center", "column", style.show_logos)
    ];
  }

  function optionPairs(values, labels) {
    return values.map(function (v) {
      return [v, labels[v]];
    });
  }

  function lineupPartFields(element) {
    var style = template.lineup;
    PART_KINDS.forEach(function (kind) {
      var part = style.parts.filter(function (p) {
        return p.kind === kind;
      })[0];
      if (!part) {
        return;
      }
      props.appendChild(node("h4", {}, PART_LABELS[kind]));
      field("Show", checkbox(part.enabled, function (v) {
        part.enabled = v;
      }));
      var stackable = kind === "time" || kind === "genre";
      if (stackable) {
        field("Place", selectInput(optionPairs(PART_PLACES, PLACE_LABELS), part.place, function (v) {
          part.place = v;
          drawProps();
        }));
      }
      if (part.place === "column") {
        field("Left edge (%)", numberInput(part.x, 0, MAX_PERCENT - 1, function (v) {
          part.x = Math.min(v, MAX_PERCENT - part.w);
          return part.x;
        }));
        field("Width (%)", numberInput(part.w, 1, MAX_PERCENT, function (v) {
          part.w = Math.min(v, MAX_PERCENT - part.x);
          return part.w;
        }));
        field("Alignment", selectInput(PART_ALIGNS, part.align, function (v) {
          part.align = v;
        }));
      }
      if (kind !== "logo") {
        field("Use lineup colour", checkbox(part.color === "", function (v) {
          part.color = v ? "" : element.color;
          drawProps();
        }));
        if (part.color !== "") {
          field("Colour", colorInput(part));
        }
      }
    });
    props.appendChild(node("h4", {}, "Time colours"));
    props.appendChild(node("p", { "class": "muted" },
      "Colours cycle along the lineup. None: the time uses its own colour."));
    style.time_colors.forEach(function (_, index) {
      var row = node("div", { "class": "ed-f wide" });
      var input = node("input", { type: "color", "class": "in" });
      input.value = style.time_colors[index].toLowerCase();
      input.addEventListener("input", function () {
        style.time_colors[index] = input.value.toUpperCase();
        changed();
      });
      var remove = node("button", { type: "button", "class": "btn g sm" }, "Remove");
      remove.addEventListener("click", function () {
        style.time_colors.splice(index, 1);
        changed();
        drawProps();
      });
      row.appendChild(node("span", {}, "Colour " + (index + 1)));
      row.appendChild(input);
      row.appendChild(remove);
      props.appendChild(row);
    });
    if (style.time_colors.length < MAX_TIME_COLORS) {
      var add = node("button", { type: "button", "class": "btn g sm" }, "Add time colour");
      add.addEventListener("click", function () {
        style.time_colors.push(element.color);
        changed();
        drawProps();
      });
      props.appendChild(add);
    }
    if (style.time_colors.length > 0) {
      field("Rows per colour", numberInput(style.time_run, 1, MAX_TIME_RUN, function (v) {
        style.time_run = v;
        return v;
      }));
    }
    field("Genre follows time colour", checkbox(style.genre_follows_time, function (v) {
      style.genre_follows_time = v;
    }));
    var back = node("button", { type: "button", "class": "btn g sm" }, "Back to simple layout");
    back.addEventListener("click", function () {
      style.parts = [];
      style.time_colors = [];
      style.time_run = 1;
      style.genre_follows_time = false;
      changed();
      drawProps();
    });
    props.appendChild(back);
  }

  function lineupFields(element) {
    var style = template.lineup;
    field("Name font", selectInput(fontOptions(), style.name_font, function (v) {
      style.name_font = v;
    }));
    field("Detail font", selectInput(fontOptions(), style.detail_font, function (v) {
      style.detail_font = v;
    }));
    field("Colour", colorInput(element));
    field("Largest name (px)", numberInput(style.max_name_size, MIN_SIZE, MAX_SIZE,
      function (v) {
        style.max_name_size = v;
        return v;
      }));
    field("Time format", selectInput(TIME_FORMATS, template.time_format, function (v) {
      template.time_format = v;
    }));
    style.parts = style.parts || [];
    style.time_colors = style.time_colors || [];
    if (style.parts.length === 0) {
      field("Show genre", checkbox(style.show_genre, function (v) {
        style.show_genre = v;
      }));
      field("Show DJ logos", checkbox(style.show_logos, function (v) {
        style.show_logos = v;
      }));
      field("Logo side", selectInput(LOGO_SIDES, style.logo_side, function (v) {
        style.logo_side = v;
      }));
      field("Time and genre", selectInput(DETAIL_POSITIONS, style.detail_above, function (v) {
        style.detail_above = v;
      }));
      var split = node("button", { type: "button", "class": "btn g sm" }, "Use separate columns");
      split.addEventListener("click", function () {
        style.parts = defaultParts(style);
        changed();
        drawProps();
      });
      props.appendChild(split);
    }
    field("Logo size (%)", numberInput(style.logo_scale, MIN_LOGO_SCALE, MAX_LOGO_SCALE,
      function (v) {
        style.logo_scale = v;
        return v;
      }));
    field("Balance logo sizes", checkbox(style.wide_logos, function (v) {
      style.wide_logos = v;
      drawProps();
    }));
    if (style.wide_logos) {
      field("Largest logo width (%)", numberInput(style.logo_max_width, MIN_LOGO_WIDTH,
        MAX_LOGO_WIDTH, function (v) {
          style.logo_max_width = v;
          return v;
        }));
    }
    props.appendChild(node("p", { "class": "muted" },
      "Bigger logos never touch the row above or below, so with many DJs they grow only a "
      + "little. Balanced logos cover about the same area, are centred on each other and lose "
      + "their transparent margins."));
    field("Two columns above (DJs)", numberInput(style.two_column_above, 1,
      MAX_TWO_COLUMN_ABOVE, function (v) {
        style.two_column_above = v;
        return v;
      }));
    if (style.parts.length > 0) {
      lineupPartFields(element);
    }
  }

  function drawProps() {
    props.replaceChildren();
    positionFields = {};
    var element = selectedId === null ? null : find(selectedId);
    heading.textContent = element ? "Selected: " + label(element) : "Selected: nothing";
    if (!element) {
      props.appendChild(node("p", { "class": "muted" }, "Click a box or an element to edit it."));
      return;
    }
    if (element.type === "lineup") {
      lineupFields(element);
    } else if (element.type === IMAGE_TYPE) {
      imageFields(element);
    } else if (TEXT_KINDS.indexOf(element.type) >= 0) {
      textFields(element);
    } else if (isShape(element)) {
      shapeFields(element);
    }
    positionField(element, "x", "X");
    positionField(element, "y", "Y");
    positionField(element, "w", "Width");
    positionField(element, "h", "Height");
    frostFields(element);
    if (EFFECT_TYPES.indexOf(element.type) >= 0) {
      effectFields(element);
    }
  }

  function refresh() {
    drawList();
    drawProps();
    template.elements.forEach(place);
  }

  function select(id) {
    selectedId = id;
    refresh();
  }

  // ---- whole poster ----

  darken.value = String(template.darken);
  darken.max = String(MAX_DARKEN);
  darken.addEventListener("input", function () {
    var parsed = parseInt(darken.value, 10);
    if (!isNaN(parsed)) {
      template.darken = clamp(parsed, 0, MAX_DARKEN);
      changed();
    }
  });
  darken.addEventListener("change", function () {
    darken.value = String(template.darken);
  });
  outline.checked = template.outline;
  outline.addEventListener("change", function () {
    template.outline = outline.checked;
    changed();
  });

  // Changing the format moves and scales every element with the height. The layout before
  // the first change is kept, so trying several formats and going back loses nothing;
  // moving a box or another edit of the positions starts from the new layout.
  var ratioStart = null; // { ratio, boxes, result } of the last format change

  function boxValues() {
    return template.elements.map(function (e) {
      return { id: e.id, x: e.x, y: e.y, w: e.w, h: e.h, thickness: e.thickness };
    });
  }

  function layoutKey() {
    return template.ratio + JSON.stringify(boxValues());
  }

  function changeRatio(next) {
    if (!ratioStart || ratioStart.result !== layoutKey()) {
      ratioStart = { ratio: template.ratio, boxes: boxValues() };
    }
    var factor = RATIOS[next] / RATIOS[ratioStart.ratio];
    template.ratio = next;
    template.elements.forEach(function (element, index) {
      var start = ratioStart.boxes[index];
      element.x = start.x;
      element.w = start.w;
      element.y = start.y * factor;
      element.h = start.h * factor;
      element.thickness = start.thickness;
      fit(element);
    });
    ratioStart.result = layoutKey();
    background.hidden = true; // the old picture has the old format; the preview follows
    drawCanvas();
    refresh();
    rescale();
    changed();
  }

  ratio.value = template.ratio;
  ratio.addEventListener("change", function () {
    changeRatio(ratio.value);
  });

  fontOptions().forEach(function (option) {
    fontAll.appendChild(node("option", { value: option[0] }, option[1]));
  });
  fontAllApply.disabled = !fonts.length;
  fontAllApply.addEventListener("click", function () {
    if (!fontAll.value) {
      return;
    }
    template.elements.forEach(function (element) {
      if ("font" in element) {
        element.font = fontAll.value;
      }
    });
    template.lineup.name_font = fontAll.value;
    template.lineup.detail_font = fontAll.value;
    changed();
    drawProps();
  });

  // ---- preview ----

  function testCount() {
    var parsed = parseInt(count.value, 10);
    return clamp(isNaN(parsed) ? 1 : parsed, 1, MAX_PREVIEW_COUNT);
  }

  function setCount(value) {
    count.value = String(clamp(value, 1, MAX_PREVIEW_COUNT));
  }

  // The test lineup and the event are not part of the template, but they change the
  // preview: same debounced, single-flight path as template edits.
  minus.addEventListener("click", function () {
    setCount(testCount() - 1);
    schedulePreview();
  });
  plus.addEventListener("click", function () {
    setCount(testCount() + 1);
    schedulePreview();
  });
  count.addEventListener("input", schedulePreview);
  count.addEventListener("change", function () {
    setCount(testCount());
    schedulePreview();
  });
  eventPicker.addEventListener("change", function () {
    var sample = eventPicker.value === "";
    count.disabled = !sample;
    minus.disabled = !sample;
    plus.disabled = !sample;
    schedulePreview();
  });

  function showStatus(text, ok) {
    status.textContent = text;
    status.className = ok ? "" : "msg err";
  }

  // Live preview: PREVIEW_DELAY after the last template change. One request at a time
  // (the server renders previews one after another); a change made while a request is
  // in flight sends the newest template once that request is done.
  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(function () {
      previewTimer = null;
      if (previewPending) {
        previewQueued = true;
      } else {
        preview();
      }
    }, PREVIEW_DELAY);
  }

  function cancelScheduledPreview() {
    clearTimeout(previewTimer);
    previewTimer = null;
  }

  // Previews stay quiet in the status line (a live region); only errors show, and the
  // next successful preview clears them.
  function preview() {
    if (previewPending) {
      previewQueued = true;
      return;
    }
    previewPending = true;
    var body = new FormData();
    body.append("csrf", csrf);
    body.append("template", JSON.stringify(template));
    body.append("count", eventPicker.value === "" ? String(testCount()) : "");
    body.append("event", eventPicker.value);
    fetch("/poster/preview", { method: "POST", body: body, credentials: "same-origin" })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (response.ok && type.indexOf("image/jpeg") === 0) {
          return response.blob().then(function (blob) {
            if (previewUrl) {
              URL.revokeObjectURL(previewUrl);
            }
            previewUrl = URL.createObjectURL(blob);
            background.src = previewUrl;
            background.hidden = false;
            if (status.className) {
              showStatus("", true); // the error no longer applies
            }
          });
        }
        if (type.indexOf("text/plain") === 0) {
          return response.text().then(function (text) {
            showStatus(text, false);
          });
        }
        showStatus("The preview could not be made. Reload the page and try again.", false);
        return null;
      })
      .catch(function () {
        showStatus("The preview could not be made. Check the connection and try again.", false);
      })
      .then(function () {
        previewPending = false;
        if (previewQueued) {
          previewQueued = false;
          preview();
        }
      });
  }

  // ---- full screen ----
  // The whole editor block (bar, list, canvas, settings) goes full screen with the
  // Fullscreen API; where that is missing or refused, the same layout is shown as a fixed
  // overlay ("fs-over") over the window. Esc leaves both. The bar's Save button submits
  // the save form (form="pe-save"), so the save handler below writes the template.

  function showFullScreen(on, overlay) {
    wrap.classList.toggle("fs", on);
    wrap.classList.toggle("fs-over", on && overlay);
    document.body.classList.toggle("pe-lock", on && overlay);
    rescale();
  }

  function showOverlay() {
    showFullScreen(true, true);
    fsExit.focus();
  }

  function enterFullScreen() {
    if (!wrap.requestFullscreen || !document.fullscreenEnabled) {
      showOverlay();
      return;
    }
    var request = wrap.requestFullscreen();
    if (request && request.then) {
      request.then(function () {
        showFullScreen(true, false); // the bar may still be hidden until fullscreenchange
        fsExit.focus();
      }, showOverlay);
    }
  }

  // Back to the page layout; the full screen button gets the focus once it is shown.
  function leaveFullScreen() {
    showFullScreen(false, false);
    fsButton.focus();
  }

  function exitFullScreen() {
    if (document.fullscreenElement === wrap) {
      document.exitFullscreen(); // fullscreenchange restores the page layout
    } else {
      leaveFullScreen();
    }
  }

  fsButton.addEventListener("click", enterFullScreen);
  fsExit.addEventListener("click", exitFullScreen);
  document.addEventListener("fullscreenchange", function () {
    if (document.fullscreenElement === wrap) {
      showFullScreen(true, false);
    } else if (wrap.classList.contains("fs") && !wrap.classList.contains("fs-over")) {
      leaveFullScreen(); // the exit button, Esc or the browser's own controls
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && wrap.classList.contains("fs-over")) {
      event.preventDefault();
      exitFullScreen();
    }
  });
  window.addEventListener("resize", rescale);

  // ---- presets ----
  // A preset is a template to start from. Choosing, resetting, saving, updating and deleting
  // presets never changes the template posters use; only Save does. The server checks
  // every value again.

  // The template as text with sorted keys, so two equal templates compare equal.
  function canonical(value) {
    if (Array.isArray(value)) {
      return "[" + value.map(canonical).join(",") + "]";
    }
    if (value !== null && typeof value === "object") {
      return "{" + Object.keys(value).sort().map(function (key) {
        return JSON.stringify(key) + ":" + canonical(value[key]);
      }).join(",") + "}";
    }
    return JSON.stringify(value);
  }

  function findPreset(ref) {
    for (var i = 0; i < presets.length; i += 1) {
      if (presets[i].ref === ref) {
        return presets[i];
      }
    }
    return null;
  }

  function customPresets() {
    return presets.filter(function (preset) {
      return !preset.builtin;
    });
  }

  function isModified() {
    var entry = findPreset(base.ref);
    return entry !== null && canonical(template) !== canonical(entry.template);
  }

  function showModified() {
    modifiedMark.hidden = !isModified();
    if (!modifiedMark.hidden) {
      modifiedMark.textContent = "Modified";
    }
  }

  function drawPresetBar() {
    var entry = findPreset(base.ref);
    while (presetSelect.firstChild) {
      presetSelect.removeChild(presetSelect.firstChild);
    }
    presetSelect.appendChild(node("option", { value: "" }, "Choose a preset"));
    [["Built-in", true], ["Your presets", false]].forEach(function (group) {
      var members = presets.filter(function (preset) {
        return preset.builtin === group[1];
      });
      if (!members.length) {
        return;
      }
      var holder = node("optgroup", { label: group[0] });
      members.forEach(function (preset) {
        holder.appendChild(node("option", { value: preset.ref }, preset.name));
      });
      presetSelect.appendChild(holder);
    });
    presetSelect.value = entry ? entry.ref : "";
    if (entry) {
      basedOn.textContent = "Based on: " + entry.name;
    } else if (base.removed && base.name) {
      basedOn.textContent = "Based on: " + base.name + " (removed)";
    } else {
      basedOn.textContent = "";
    }
    presetReset.disabled = !entry;
    presetUpdate.disabled = !entry || entry.builtin;
    presetDelete.disabled = !entry || entry.builtin;
    showModified();
  }

  // Puts `source` (a template object) into the editor.
  function useTemplate(source) {
    template = JSON.parse(JSON.stringify(source));
    selectedId = null;
    darken.value = String(template.darken);
    outline.checked = template.outline;
    ratio.value = template.ratio;
    background.hidden = true; // until the preview of this template is there
    drawCanvas();
    refresh();
  }

  function loadPreset(ref) {
    var entry = findPreset(ref);
    if (!entry) {
      drawPresetBar();
      return;
    }
    if (canonical(template) !== loaded
        && !window.confirm("Replace your unsaved changes with this preset?")) {
      drawPresetBar(); // keeps the selection on the base
      return;
    }
    useTemplate(entry.template);
    base = { ref: entry.ref, name: entry.name, removed: false };
    loaded = canonical(template);
    changed(); // preview; unsaved
    drawPresetBar();
  }

  // Sends one preset request; resolves with the JSON of the answer, rejects with its text.
  function postPreset(path, fields) {
    var body = new FormData();
    body.append("csrf", csrf);
    Object.keys(fields).forEach(function (name) {
      body.append(name, fields[name]);
    });
    return fetch(path, { method: "POST", body: body, credentials: "same-origin" })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (response.ok && type.indexOf("application/json") === 0) {
          return response.json();
        }
        if (type.indexOf("text/plain") === 0) {
          return response.text().then(function (text) {
            throw new Error(text);
          });
        }
        throw new Error("The preset could not be saved. Reload the page and try again.");
      });
  }

  function presetFailed(error) {
    showStatus(error && error.message ? error.message : "The preset request failed.", false);
  }

  // Takes the answer of a save or update: the new custom list and the preset to base on.
  function presetsSaved(data, message) {
    presets = presets.filter(function (preset) {
      return preset.builtin;
    }).concat(data.presets);
    var entry = findPreset(data.selected);
    base = entry
      ? { ref: entry.ref, name: entry.name, removed: false }
      : { ref: "", name: "", removed: false };
    loaded = canonical(template);
    drawPresetBar();
    showStatus(message, true);
  }

  function nameProblem(name) {
    if (Array.from(name).length < 1 || Array.from(name).length > MAX_PRESET_NAME) {
      return "The preset name must be 1 to " + MAX_PRESET_NAME + " characters.";
    }
    if (/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(name)) {
      return "The preset name must not contain control characters.";
    }
    return "";
  }

  presetSelect.addEventListener("change", function () {
    loadPreset(presetSelect.value);
  });
  presetReset.addEventListener("click", function () {
    if (findPreset(base.ref)) {
      loadPreset(base.ref);
    }
  });
  presetSave.addEventListener("click", function () {
    if (customPresets().length >= MAX_PRESETS) {
      showStatus("There are already " + MAX_PRESETS + " presets. Delete one first.", false);
      return;
    }
    var answer = window.prompt("Name of the new preset (up to " + MAX_PRESET_NAME
      + " characters)", "");
    if (answer === null) {
      return;
    }
    var name = answer.trim();
    var problem = nameProblem(name);
    if (problem) {
      showStatus(problem, false);
      return;
    }
    postPreset("/poster/presets/save", { name: name, template: JSON.stringify(template) })
      .then(function (data) {
        presetsSaved(data, "Preset saved.");
      })
      .catch(presetFailed);
  });
  presetUpdate.addEventListener("click", function () {
    var entry = findPreset(base.ref);
    if (!entry || entry.builtin) {
      return;
    }
    if (!window.confirm("Overwrite the preset \"" + entry.name
        + "\" with the current layout?")) {
      return;
    }
    postPreset("/poster/presets/update", { preset: entry.ref, template: JSON.stringify(template) })
      .then(function (data) {
        presetsSaved(data, "Preset updated.");
      })
      .catch(presetFailed);
  });
  presetDelete.addEventListener("click", function () {
    var entry = findPreset(base.ref);
    if (!entry || entry.builtin) {
      return;
    }
    if (!window.confirm("Delete the preset " + entry.name + "?")) {
      return;
    }
    postPreset("/poster/presets/delete", { preset: entry.ref })
      .then(function (data) {
        presets = presets.filter(function (preset) {
          return preset.builtin;
        }).concat(data.presets);
        base = { ref: entry.ref, name: entry.name, removed: true };
        drawPresetBar();
        showStatus("Preset deleted.", true);
      })
      .catch(presetFailed);
  });

  // ---- save, reset, leaving ----

  saveForm.addEventListener("submit", function () {
    saveForm.querySelector('input[name="template"]').value = JSON.stringify(template);
    saveForm.querySelector('input[name="preset"]').value = base.ref;
    leaving = true;
    cancelScheduledPreview();
    previewQueued = false;
  });
  resetForm.addEventListener("submit", function () {
    // Sent along so Cancel on the confirmation can bring the edits back.
    resetForm.querySelector('input[name="template"]').value = JSON.stringify(template);
    resetForm.querySelector('input[name="preset"]').value = base.ref;
    leaving = true;
    cancelScheduledPreview();
    previewQueued = false;
  });
  // Leaving through a link of the page asks in a dialog; closing the tab, reloading or
  // the browser's own buttons still get the browser's standard warning (beforeunload).
  var leaveDialog = null;

  function buildLeaveDialog() {
    var dialog = document.createElement("dialog");
    dialog.className = "leave-dlg";
    dialog.setAttribute("aria-labelledby", "leave-title");
    var title = document.createElement("h3");
    title.id = "leave-title";
    title.textContent = "Unsaved changes";
    var text = document.createElement("p");
    text.textContent = "You changed the poster template and did not save it. "
      + "Leaving this page now loses these changes.";
    var row = document.createElement("div");
    row.className = "actions";
    var discard = document.createElement("button");
    discard.type = "button";
    discard.className = "btn red";
    discard.textContent = "Discard changes";
    var save = document.createElement("button");
    save.type = "button";
    save.className = "btn";
    save.textContent = "Save changes to template";
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn g";
    cancel.textContent = "Cancel";
    var right = document.createElement("span");
    right.className = "leave-right";
    right.appendChild(cancel);
    right.appendChild(save);
    row.appendChild(discard);
    row.appendChild(right);
    dialog.appendChild(title);
    dialog.appendChild(text);
    dialog.appendChild(row);
    discard.addEventListener("click", function () {
      leaving = true;
      window.location.href = dialog.dataset.href;
    });
    cancel.addEventListener("click", function () {
      dialog.close();
    });
    save.addEventListener("click", function () {
      dialog.close();
      saveForm.requestSubmit();
    });
    document.body.appendChild(dialog);
    return dialog;
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest ? event.target.closest("a[href]") : null;
    if (!link || !dirty || leaving || event.defaultPrevented || event.button !== 0
        || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
        || (link.target && link.target !== "_self") || link.hasAttribute("download")
        || typeof HTMLDialogElement !== "function") {
      return;
    }
    var url = new URL(link.href, window.location.href);
    if (url.origin === window.location.origin && url.pathname === window.location.pathname
        && url.search === window.location.search && url.hash) {
      return; // an in-page anchor
    }
    event.preventDefault();
    leaveDialog = leaveDialog || buildLeaveDialog();
    leaveDialog.dataset.href = link.href;
    leaveDialog.showModal();
  });

  window.addEventListener("beforeunload", function (event) {
    if (dirty && !leaving) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  addButton.addEventListener("click", addTextBox);
  addImageButton.addEventListener("click", addImage);
  SHAPE_TYPES.forEach(function (type) {
    addButtons[type].addEventListener("click", function () {
      addShape(type);
    });
  });

  drawCanvas();
  refresh();
  // What the editor last loaded: the base preset, or the page's template without a base.
  // Kept edits (dirty) have no clean state without a base, so they always count as unsaved.
  loaded = findPreset(base.ref)
    ? canonical(findPreset(base.ref).template)
    : dirty ? null : canonical(template);
  drawPresetBar();
  preview();
})();
