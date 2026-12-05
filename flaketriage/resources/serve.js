/* Browsing help. The pages work without this file: links, forms, and the
   pager are ordinary HTML. This adds copy, row click, and j/k movement. */
(function () {
  "use strict";

  function closest(node, selector) {
    while (node && node.nodeType === 1) {
      if (node.matches(selector)) {
        return node;
      }
      node = node.parentNode;
    }
    return null;
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } catch (err) {
      /* the button stays labelled Copy when the browser refuses */
    }
    document.body.removeChild(area);
  }

  document.addEventListener("click", function (event) {
    var copy = closest(event.target, "[data-copy-target]");
    if (copy) {
      var source = document.getElementById(copy.getAttribute("data-copy-target"));
      if (!source) {
        return;
      }
      var text = source.textContent || "";
      var done = function () {
        copy.textContent = "Copied";
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () {
          fallbackCopy(text);
          done();
        });
      } else {
        fallbackCopy(text);
        done();
      }
      return;
    }
    var row = closest(event.target, "tr[data-href]");
    if (!row || closest(event.target, "a, button, input, select, textarea, label")) {
      return;
    }
    window.location.assign(row.getAttribute("data-href"));
  });

  document.addEventListener("keydown", function (event) {
    if (event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    var tag = (event.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") {
      return;
    }
    if (event.key === "/" && !event.shiftKey) {
      var box = document.querySelector("input[name=q]");
      if (box) {
        event.preventDefault();
        box.focus();
      }
      return;
    }
    var rows = document.querySelectorAll("tr[data-href]");
    if (!rows.length || (event.key !== "j" && event.key !== "k" && event.key !== "Enter")) {
      return;
    }
    var current = document.querySelector("tr[data-href].is-active");
    var index = -1;
    var i;
    for (i = 0; i < rows.length; i += 1) {
      if (rows[i] === current) {
        index = i;
      }
    }
    if (event.key === "Enter") {
      if (current) {
        window.location.assign(current.getAttribute("data-href"));
      }
      return;
    }
    event.preventDefault();
    var next = event.key === "j" ? Math.min(rows.length - 1, index + 1) : Math.max(0, index < 0 ? 0 : index - 1);
    if (current) {
      current.classList.remove("is-active");
    }
    rows[next].classList.add("is-active");
    if (rows[next].scrollIntoView) {
      rows[next].scrollIntoView({ block: "nearest" });
    }
  });
})();
