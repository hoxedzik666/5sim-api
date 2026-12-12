/* One-time link strip: progressive enhancement. Without JS the static list of states stays. */
(function () {
  "use strict";
  var strip = document.getElementById("strip");
  if (!strip) return;
  var btn = document.getElementById("strip-claim");
  var reset = document.getElementById("strip-reset");
  var status = document.getElementById("strip-status");
  var stops = strip.querySelectorAll("[data-stop]");
  var T = {
    active: strip.getAttribute("data-t-active"),
    delivered: strip.getAttribute("data-t-delivered"),
    used: strip.getAttribute("data-t-used")
  };

  function render(state) {
    strip.setAttribute("data-state", state);
    var reached = state === "active" ? 0 : 2; // delivered passes through claimed
    for (var i = 0; i < stops.length; i++) {
      var li = stops[i];
      li.classList.remove("is-current", "is-done");
      if (state === "used") { li.classList.add("is-done"); continue; }
      if (i < reached) li.classList.add("is-done");
      else if (i === reached) li.classList.add("is-current");
    }
    status.textContent = T[state];
    reset.hidden = state === "active";
    btn.disabled = false;
  }

  strip.classList.add("js-on");
  btn.hidden = false;
  render("active");

  btn.addEventListener("click", function () {
    var s = strip.getAttribute("data-state");
    render(s === "active" ? "delivered" : "used");
    if (s !== "active") btn.focus();
  });
  reset.addEventListener("click", function () {
    render("active");
    btn.focus();
  });
})();
