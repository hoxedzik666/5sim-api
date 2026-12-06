// Delivery Hub — progressive enhancement only; every page works without JS.
(function () {
  "use strict";

  // Controls that only work with JS (copy, show/hide) are rendered hidden: <button hidden data-requires-js>
  document.querySelectorAll("[data-requires-js]").forEach(function (el) { el.hidden = false; });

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

  // Secret fields: rendered readable (no-JS fallback), masked here; the toggle shows/hides the value.
  // <div data-secret-field><input data-secret-input> <button data-secret-toggle data-label-show data-label-hide>
  document.querySelectorAll("[data-secret-field]").forEach(function (box) {
    var input = box.querySelector("[data-secret-input]");
    var toggle = box.querySelector("[data-secret-toggle]");
    if (!input || !toggle) return;
    var setMasked = function (masked) {
      input.type = masked ? "password" : "text";
      toggle.textContent = toggle.getAttribute(masked ? "data-label-show" : "data-label-hide") || toggle.textContent;
      box.classList.toggle("is-masked", masked);
    };
    setMasked(true);
    toggle.addEventListener("click", function () { setMasked(input.type === "password"); });
  });

  // Read-only inputs that select their content on focus: <input readonly data-select-on-focus>
  document.querySelectorAll("[data-select-on-focus]").forEach(function (input) {
    input.addEventListener("focus", function () { input.select(); });
  });

  // Buyer action progress: polls GET <data-progress-poll> while actions are pending, with backoff
  // (per-link rate limit). When nothing is pending: reload once if a view is left, else show a note.
  var progress = document.querySelector("[data-progress-poll]");
  if (progress && window.fetch) {
    var progressUrl = progress.getAttribute("data-progress-poll");
    var progressText = progress.querySelector("[data-progress-text]");
    var wait = 3000;
    var polls = 0;
    var finish = function (message, done) {
      progress.classList.add(done ? "is-done" : "is-stalled");
      if (progressText && message) progressText.textContent = message;
    };
    var schedule = function () {
      polls += 1;
      if (polls > 40) { finish(progress.getAttribute("data-progress-stalled"), false); return; }
      window.setTimeout(check, wait);
      wait = Math.min(Math.round(wait * 1.5), 30000);
    };
    var check = function () {
      if (document.hidden) { schedule(); return; }
      fetch(progressUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
        .then(function (r) {
          if (r.status === 403 || r.status === 404 || r.status === 410) return { stop: true };
          return r.ok ? r.json() : null; // 429 / 503: keep backing off
        })
        .then(function (data) {
          if (data && data.stop) { finish(progress.getAttribute("data-progress-stalled"), false); return; }
          var pending = data && data.actions ? data.actions.pending : null;
          if (pending === 0) {
            if (progress.getAttribute("data-progress-reload") === "1") { window.location.reload(); return; }
            finish(progress.getAttribute("data-progress-done"), true);
            return;
          }
          schedule();
        })
        .catch(function () { wait = 30000; schedule(); });
    };
    schedule();
  }

  // Telegram manual-login operator input: POST JSON {input} to the job input API.
  // No-JS users cannot use the JSON endpoint, so the submit button is hidden until JS runs
  // (data-requires-js) and a note explains the requirement; JS hides the note and wires submit.
  var tgInput = document.querySelector("[data-tg-input]");
  if (tgInput && window.fetch) {
    var tgNote = tgInput.querySelector("[data-tg-input-nojs]");
    if (tgNote) tgNote.hidden = true;
    var tgStatus = tgInput.querySelector("[data-tg-input-status]");
    if (tgStatus) tgStatus.hidden = false;
    tgInput.addEventListener("submit", function (event) {
      event.preventDefault();
      var field = tgInput.querySelector("[name=input]");
      var value = field ? field.value.trim() : "";
      if (!value) { if (field) field.focus(); return; }
      var meta = document.querySelector('meta[name="csrf-token"]');
      var submit = tgInput.querySelector("button[type=submit]");
      if (submit) submit.disabled = true;
      if (tgStatus) tgStatus.textContent = "";
      var fail = function () {
        if (tgStatus) tgStatus.textContent = tgInput.getAttribute("data-error") || "";
        if (submit) submit.disabled = false;
      };
      fetch(tgInput.getAttribute("action"), {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-CSRFToken": meta ? meta.getAttribute("content") : ""
        },
        body: JSON.stringify({ input: value })
      }).then(function (r) {
        if (r.ok) { window.location.reload(); return; }
        fail();
      }).catch(fail);
    });
  }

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
