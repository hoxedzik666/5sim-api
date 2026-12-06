// Delivery Hub — small, deliberate jQuery motion. Every effect answers a user action
// (dismissing a flash, confirming a copy, revealing a secret) or happens once on load.
// No blanket hover/entrance effects. All durations collapse to 0 under reduced motion.
(function ($) {
  "use strict";
  if (!$) { return; }

  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var fast = reduced ? 0 : 140;
  var base = reduced ? 0 : 220;

  $(function () {
    // One orchestrated load moment: the flash message (if any) is the first thing to greet
    // the user after an action, so it eases in instead of just appearing.
    var $flashes = $("[data-flash]");
    if ($flashes.length) {
      $flashes.css({ opacity: 0 }).each(function (i) {
        $(this).delay(i * 60).animate({ opacity: 1 }, base);
      });
    }
    // Click a flash to dismiss it — a deliberate action gets a matching exit.
    $flashes.css("cursor", "pointer");
    $(document).on("click", "[data-flash]", function () {
      var $el = $(this);
      $el.stop(true).animate({ opacity: 0 }, fast, function () {
        $el.slideUp(fast, function () { $el.remove(); });
      });
    });

    // Copy button feedback: a short CSS pulse (.is-pulse, app.css) on the button that was
    // actually clicked, layered on top of app.js's own text swap for data-copy.
    $(document).on("click", "[data-copy]", function () {
      var $btn = $(this).removeClass("is-pulse");
      window.setTimeout(function () { $btn.addClass("is-pulse"); }, 0);
      window.setTimeout(function () { $btn.removeClass("is-pulse"); }, 180);
    });

    // Secret show/hide: fade the value instead of snapping between masked and revealed.
    $(document).on("click", "[data-secret-toggle]", function () {
      var $box = $(this).closest("[data-secret-field]");
      var $input = $box.find("[data-secret-input]");
      if (!$input.length || reduced) { return; }
      $input.stop(true).animate({ opacity: 0.2 }, fast).animate({ opacity: 1 }, fast);
    });
  });
})(window.jQuery);
