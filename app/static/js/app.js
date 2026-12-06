// Delivery Hub — progressive enhancement only; every page works without JS.
(function () {
  "use strict";

  // Controls that only work with JS (copy, show/hide) are rendered hidden: <button hidden data-requires-js>
  document.querySelectorAll("[data-requires-js]").forEach(function (el) { el.hidden = false; });

  // Confirm destructive actions: <form data-confirm="message">
  // Uses the shared Bootstrap modal (#confirm-modal, base.html) when available, so the
  // confirmation reads like the rest of the UI instead of the browser's native dialog;
  // falls back to window.confirm() if Bootstrap's JS did not load.
  var confirmModalEl = document.getElementById("confirm-modal");
  var confirmBody = confirmModalEl && confirmModalEl.querySelector("[data-confirm-body]");
  var confirmOk = confirmModalEl && confirmModalEl.querySelector("[data-confirm-ok]");
  var confirmModal = confirmModalEl && window.bootstrap ? window.bootstrap.Modal.getOrCreateInstance(confirmModalEl) : null;
  var pendingConfirmForm = null;
  var submitPendingForm = function (form) {
    form.setAttribute("data-confirmed", "1");
    if (form.requestSubmit) { form.requestSubmit(); } else { form.submit(); }
  };
  if (confirmModal && confirmOk) {
    confirmOk.addEventListener("click", function () {
      var form = pendingConfirmForm;
      pendingConfirmForm = null;
      confirmModal.hide();
      if (form) { submitPendingForm(form); }
    });
    confirmModalEl.addEventListener("hidden.bs.modal", function () { pendingConfirmForm = null; });
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute && form.getAttribute("data-confirm");
    if (message && !form.hasAttribute("data-confirmed")) {
      event.preventDefault();
      if (confirmModal && confirmOk) {
        if (confirmBody) { confirmBody.textContent = message; }
        pendingConfirmForm = form;
        confirmModal.show();
      } else if (window.confirm(message)) {
        submitPendingForm(form);
      }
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

  // Telegram manual-login progress page: poll the state endpoint at a fixed 2 s interval.
  // Deliberately not the data-job-poll poller: that one backs off to 10 s and only reacts when the
  // job *status* changes, so a running job asking for a code never showed its prompt.
  // <section data-tg-login="<state url>" data-tg-input-url="<input url>" data-tg-error="...">
  var tgLogin = document.querySelector("[data-tg-login]");
  if (tgLogin && window.fetch) {
    var tgStateUrl = tgLogin.getAttribute("data-tg-login");
    var tgInputUrl = tgLogin.getAttribute("data-tg-input-url");
    var tgLabels = {};
    document.querySelectorAll("[data-tg-label]").forEach(function (el) {
      tgLabels[el.getAttribute("data-tg-label")] = el.textContent;
    });
    var tgDeliveryLabels = {};
    document.querySelectorAll("[data-tg-delivery-label]").forEach(function (el) {
      tgDeliveryLabels[el.getAttribute("data-tg-delivery-label")] = el.textContent;
    });
    var tgLabel = function (code) { return (code && tgLabels[code]) || code || ""; };
    var tgNojs = tgLogin.querySelector("[data-tg-nojs]");
    if (tgNojs) tgNojs.hidden = true;
    var tgStageEl = tgLogin.querySelector("[data-tg-stage]");
    var tgDeliveryEl = tgLogin.querySelector("[data-tg-delivery]");
    var tgLogEl = document.querySelector("[data-tg-log]");
    var tgAttemptBox = tgLogin.querySelector("[data-tg-attempt-error]");
    var tgAttemptsEl = tgLogin.querySelector("[data-tg-attempts]");
    var tgDoneEl = tgLogin.querySelector("[data-tg-done]");
    var tgFailedEl = tgLogin.querySelector("[data-tg-failed]");
    var tgFailedMsg = tgLogin.querySelector("[data-tg-failed-msg]");
    var tgLoginStatus = tgLogin.querySelector("[data-tg-status]");
    var tgForms = {};
    tgLogin.querySelectorAll("[data-tg-form]").forEach(function (form) {
      tgForms[form.getAttribute("data-tg-form")] = form;
    });
    var tgTimer = null;
    var tgSending = false;

    var tgRenderLog = function (entries) {
      if (!tgLogEl) return;
      tgLogEl.textContent = "";
      entries.forEach(function (entry) {
        var li = document.createElement("li");
        li.className = "log-line is-" + (entry.level || "info");
        var stamp = document.createElement("span");
        stamp.className = "log-ts";
        stamp.textContent = entry.ts;
        var msg = document.createElement("span");
        msg.className = "log-msg";
        msg.textContent = tgLabel(entry.msg);
        li.appendChild(stamp);
        li.appendChild(msg);
        tgLogEl.appendChild(li);
      });
      tgLogEl.scrollTop = tgLogEl.scrollHeight;
    };

    var tgRender = function (data) {
      if (tgStageEl) tgStageEl.textContent = tgLabel(data.stage);
      if (tgDeliveryEl) {
        tgDeliveryEl.textContent = data.delivery ? (tgDeliveryLabels[data.delivery] || data.delivery) : "—";
      }
      tgRenderLog(data.log || []);
      Object.keys(tgForms).forEach(function (kind) {
        var form = tgForms[kind];
        if (data.awaiting === kind) {
          if (form.hidden) {
            form.hidden = false;
            var field = form.querySelector("[name=value]");
            if (field) field.focus();
          }
        } else {
          form.hidden = true;
        }
      });
      if (tgAttemptBox) tgAttemptBox.hidden = !(data.stage === "awaiting_code" && data.error === "code_invalid");
      if (tgAttemptsEl) tgAttemptsEl.textContent = (data.attempts || 0) + "/" + (data.max_attempts || 3);
      if (tgDoneEl) tgDoneEl.hidden = data.stage !== "done";
      if (tgFailedEl) tgFailedEl.hidden = data.stage !== "failed";
      if (tgFailedMsg && data.stage === "failed") tgFailedMsg.textContent = tgLabel(data.error || "login_failed");
      return !data.finished;
    };

    var tgTick = function () {
      fetch(tgStateUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          if (!tgRender(data) && tgTimer) { window.clearInterval(tgTimer); tgTimer = null; }
        })
        .catch(function () { /* transient: the next tick retries */ });
    };

    Object.keys(tgForms).forEach(function (kind) {
      tgForms[kind].addEventListener("submit", function (event) {
        event.preventDefault();
        var form = tgForms[kind];
        var field = form.querySelector("[name=value]");
        var value = field ? field.value.trim() : "";
        if (!value || tgSending) { if (field && !value) field.focus(); return; }
        tgSending = true;
        if (tgLoginStatus) tgLoginStatus.textContent = "";
        var meta = document.querySelector('meta[name="csrf-token"]');
        var tgFail = function () {
          tgSending = false;
          if (tgLoginStatus) tgLoginStatus.textContent = tgLogin.getAttribute("data-tg-error") || "";
        };
        fetch(tgInputUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRFToken": meta ? meta.getAttribute("content") : ""
          },
          body: JSON.stringify({ type: kind, value: value })
        }).then(function (r) {
          tgSending = false;
          if (!r.ok) { tgFail(); return; }
          if (field) field.value = "";   // the code/password does not linger in the page
          form.hidden = true;
          tgTick();
        }).catch(tgFail);
      });
    });

    tgTimer = window.setInterval(tgTick, 2000);
    tgTick();
  }

  // Telegram session folder scan: list SESSIONS_DIR (filenames only) and fill the path field.
  // <div data-tg-scan="<url>" data-tg-scan-error data-tg-scan-empty>
  var tgScan = document.querySelector("[data-tg-scan]");
  if (tgScan && window.fetch) {
    var tgScanUrl = tgScan.getAttribute("data-tg-scan");
    var tgScanButton = tgScan.querySelector("[data-tg-scan-button]");
    var tgScanStatus = tgScan.querySelector("[data-tg-scan-status]");
    var tgScanList = tgScan.querySelector("[data-tg-scan-list]");
    var tgScanRow = tgScan.querySelector("[data-tg-scan-row]");
    var tgPathField = document.getElementById("f-session_path");
    if (tgScanButton && tgScanList && tgScanRow) {
      tgScanList.removeChild(tgScanRow);   // the row stays as a template only
      var tgScanSay = function (attr) {
        if (tgScanStatus) tgScanStatus.textContent = tgScan.getAttribute(attr) || "";
      };
      tgScanButton.addEventListener("click", function () {
        tgScanButton.disabled = true;
        if (tgScanStatus) tgScanStatus.textContent = "";
        fetch(tgScanUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (data) {
            tgScanButton.disabled = false;
            tgScanList.textContent = "";
            if (!data) { tgScanSay("data-tg-scan-error"); return; }
            var items = data.items || [];
            if (!items.length) { tgScanSay("data-tg-scan-empty"); return; }
            items.forEach(function (item) {
              var row = tgScanRow.cloneNode(true);
              row.removeAttribute("hidden");
              row.querySelector("[data-tg-scan-name]").textContent = item.filename;
              row.querySelector("[data-tg-scan-meta]").textContent =
                [item.phone, item.saved_at].filter(Boolean).join(" · ");
              row.querySelector("[data-tg-scan-use]").addEventListener("click", function () {
                if (!tgPathField) return;
                tgPathField.value = item.filename;
                tgPathField.focus();
              });
              tgScanList.appendChild(row);
            });
          })
          .catch(function () { tgScanButton.disabled = false; tgScanSay("data-tg-scan-error"); });
      });
    }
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
