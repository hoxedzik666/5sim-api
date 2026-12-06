// Delivery Hub — progressive enhancement only; every page works without JS.
(function () {
  "use strict";

  // Confirm destructive actions: <form data-confirm="message">
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute && form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }
    var button = form.querySelector("button[type=submit]");
    if (button && !form.hasAttribute("data-no-disable")) {
      // Prevent double submits; re-enabled if the page is restored from bfcache.
      window.setTimeout(function () { button.disabled = true; }, 0);
    }
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("button[type=submit][disabled]").forEach(function (b) {
      if (!b.hasAttribute("data-keep-disabled")) b.disabled = false;
    });
  });

  // Live job status: <div data-job-poll="/api/v1/jobs/1" data-job-status="queued">
  var poll = document.querySelector("[data-job-poll]");
  if (poll) {
    var url = poll.getAttribute("data-job-poll");
    var initial = poll.getAttribute("data-job-status");
    var delay = 1500;
    var tick = function () {
      fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (job) {
          if (job && job.status !== initial) { window.location.reload(); return; }
          delay = Math.min(delay * 1.5, 10000);
          window.setTimeout(tick, delay);
        })
        .catch(function () { window.setTimeout(tick, 10000); });
    };
    window.setTimeout(tick, delay);
  }

  // Copy buttons: <button data-copy="#id">
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var target = document.querySelector(btn.getAttribute("data-copy"));
      if (!target) return;
      var value = "value" in target ? target.value : target.textContent;
      var status = document.getElementById("copy-status");
      var announce = function (message) { if (status) status.textContent = message; };
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        if ("select" in target) target.select();
        announce(btn.getAttribute("data-copy-error") || "Copy unavailable. Select and copy the text.");
        return;
      }
      navigator.clipboard.writeText(value.trim()).then(function () {
        var label = btn.textContent;
        var copied = btn.getAttribute("data-copied") || "✓";
        btn.textContent = copied;
        announce(copied);
        window.setTimeout(function () { btn.textContent = label; }, 1500);
      }).catch(function () {
        if ("select" in target) target.select();
        announce(btn.getAttribute("data-copy-error") || "Copy failed. Select and copy the text.");
      });
    });
  });

  // Auto-submit filter selects: <select data-autosubmit>
  document.querySelectorAll("select[data-autosubmit]").forEach(function (sel) {
    sel.addEventListener("change", function () { sel.form && sel.form.submit(); });
  });

  // Product action form: show only the fields used by the selected action.
  var actionKind = document.getElementById("f-kind");
  if (actionKind) {
    var syncActionFields = function () {
      document.querySelectorAll("[data-action-field]").forEach(function (field) {
        field.hidden = field.getAttribute("data-action-field") !== actionKind.value;
      });
    };
    actionKind.addEventListener("change", syncActionFields);
    syncActionFields();
  }
})();
