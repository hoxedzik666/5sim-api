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
    if (event.defaultPrevented) return;   // e.g. client-side validation already stopped this submit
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

  // Auto-submit filters: <select data-autosubmit> and <input type="checkbox" data-autosubmit>
  document.querySelectorAll("select[data-autosubmit], input[type=checkbox][data-autosubmit]").forEach(function (sel) {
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

  // Telegram session folder picker: lists SESSIONS_DIR (filenames, a masked phone and a date - never
  // paths, sessions or the full number) and gives every file its own Import button. The button fills
  // the "session file" field and submits the form; the server does the real import.
  // <div data-tg-scan="<url>" data-tg-form="<form id>"> with [data-tg-scan-button], [data-tg-scan-list],
  // <template data-tg-scan-row> and the state boxes [data-tg-scan-nojs|loading|empty|error].
  var tgScan = document.querySelector("[data-tg-scan]");
  if (tgScan && window.fetch) {
    var tgScanUrl = tgScan.getAttribute("data-tg-scan");
    var tgScanForm = document.getElementById(tgScan.getAttribute("data-tg-form") || "");
    var tgScanButton = tgScan.querySelector("[data-tg-scan-button]");
    var tgScanList = tgScan.querySelector("[data-tg-scan-list]");
    var tgScanRow = tgScan.querySelector("template[data-tg-scan-row]");
    var tgPathField = document.getElementById("f-session_path");
    var tgProductField = document.getElementById("f-product_id");
    var tgStates = {};
    ["nojs", "loading", "empty", "error"].forEach(function (name) {
      tgStates[name] = tgScan.querySelector("[data-tg-scan-" + name + "]");
    });
    var tgShowState = function (name) {
      Object.keys(tgStates).forEach(function (key) { if (tgStates[key]) tgStates[key].hidden = key !== name; });
    };
    // "+447700900123" -> "••••0123": the full number never reaches the DOM.
    var tgMask = function (phone) {
      var digits = String(phone || "").replace(/\D/g, "");
      return digits ? "\u2022\u2022\u2022\u2022" + digits.slice(-4) : "";
    };
    var tgDate = function (value) {
      var text = String(value || "");
      return /^\d{4}-\d{2}-\d{2}/.test(text) ? text.slice(0, 16).replace("T", " ") : text;
    };
    if (tgScanButton && tgScanList && tgScanRow && tgScanRow.content) {
      var tgRowSeq = 0;
      var tgScanRun = function () {
        tgScanButton.disabled = true;
        tgScanList.textContent = "";
        tgShowState("loading");
        fetch(tgScanUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (data) {
            tgScanButton.disabled = false;
            if (!data) { tgShowState("error"); return; }
            var items = data.items || [];
            if (!items.length) { tgShowState("empty"); return; }
            tgShowState("");
            items.forEach(function (item) {
              var row = tgScanRow.content.firstElementChild.cloneNode(true);
              var nameEl = row.querySelector("[data-tg-scan-name]");
              var useBtn = row.querySelector("[data-tg-scan-use]");
              nameEl.textContent = item.filename;
              nameEl.id = "tg-file-" + (tgRowSeq += 1);
              useBtn.setAttribute("aria-describedby", nameEl.id);
              row.querySelector("[data-tg-scan-phone]").textContent = tgMask(item.phone);
              row.querySelector("[data-tg-scan-date]").textContent = tgDate(item.saved_at);
              if (item.readable === false) {
                useBtn.disabled = true;
                var flag = document.createElement("span");
                flag.className = "badge badge-warning";
                flag.textContent = tgScanRow.getAttribute("data-label-unreadable") || "";
                row.querySelector(".file-row-meta").appendChild(flag);
              }
              useBtn.addEventListener("click", function () {
                if (!tgPathField || !tgScanForm) return;
                if (tgProductField && !tgProductField.value) {   // the one thing the server needs besides the file
                  tgProductField.dispatchEvent(new Event("focusout", { bubbles: true }));   // shows the inline error
                  tgProductField.focus();
                  return;
                }
                tgPathField.value = item.filename;
                if (tgScanForm.requestSubmit) { tgScanForm.requestSubmit(); } else { tgScanForm.submit(); }
              });
              tgScanList.appendChild(row);
            });
          })
          .catch(function () { tgScanButton.disabled = false; tgShowState("error"); });
      };
      tgScanButton.addEventListener("click", tgScanRun);
      tgScanRun();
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

  // ── Buyer page of a Telegram account (public/telegram.html) ──────────────────
  // Progressive enhancement over plain POST forms: without JS "Get code" posts and comes back (303) and
  // "Refresh" reloads. Hooks: section[data-tg-poll="<status url>"][data-tg-status], [data-tg-state="<status>"]
  // blocks, <output data-tg-code>, form[data-tg-start]. The download form is deliberately left alone
  // (a file download). The login code is only ever written as text of the <output>, never into an
  // attribute or a URL; the phone number is not touched at all.
  var tgPoll = document.querySelector("[data-tg-poll]");
  if (tgPoll && window.fetch) {
    var tgPollUrl = tgPoll.getAttribute("data-tg-poll");
    var tgCurrent = tgPoll.getAttribute("data-tg-status") || "";
    var tgCodeEl = document.querySelector("[data-tg-code]");
    var tgStateBlocks = document.querySelectorAll("[data-tg-state]");
    var tgStartForm = document.querySelector("form[data-tg-start]");
    var tgStepItems = document.querySelectorAll("[aria-labelledby='tg-steps-heading'] ol > li");
    var tgBase = 12000;            // the per-link limit (30 requests / 5 min) is shared with the POST forms
    var tgDelay = tgBase;
    var tgTimer = null;
    var tgBusy = false;
    var tgIsLive = function (status) { return status === "listening" || status === "code_shown"; };
    var tgJitter = function (ms) { return ms + Math.floor(Math.random() * 3000); };   // 12-15 s

    var tgRender = function (status, code) {
      tgStateBlocks.forEach(function (block) { block.hidden = block.getAttribute("data-tg-state") !== status; });
      if (tgCodeEl) tgCodeEl.textContent = status === "code_shown" && code ? String(code) : "";
      tgPoll.setAttribute("data-tg-status", status);
      var step = status === "listening" ? 1 : (status === "code_shown" ? 2 : 0);
      tgStepItems.forEach(function (item, i) { item.classList.toggle("is-step", i === step); });
      if (tgStartForm && tgIsLive(status)) tgStartForm.hidden = true;   // already running: no second start
      tgCurrent = status;
    };

    var tgSchedule = function () {
      if (tgTimer) window.clearTimeout(tgTimer);
      tgTimer = null;
      if (!tgIsLive(tgCurrent)) return;                   // waiting / delivered / timeout: nothing to poll
      tgTimer = window.setTimeout(tgTick, tgJitter(tgDelay));
    };

    var tgTick = function () {
      tgTimer = null;
      if (document.hidden) return;                        // resumed by visibilitychange
      if (tgBusy || !tgIsLive(tgCurrent)) return;
      tgBusy = true;
      fetch(tgPollUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
        .then(function (r) {
          if (r.status === 401) { window.location.reload(); return null; }   // cookie gone or link expired
          if (r.status === 429) { tgDelay = Math.min(tgDelay * 2, 120000); return null; }   // back off, never retry at once
          if (!r.ok) { tgDelay = Math.min(tgDelay * 2, 120000); return null; }
          tgDelay = tgBase;
          return r.json();
        })
        .then(function (data) {
          tgBusy = false;
          if (data && data.status) {
            if (data.status === "delivered" || data.status === "timeout" || data.delivered) {
              window.location.reload();                   // the server renders the final page
              return;
            }
            if (data.status !== tgCurrent || (data.status === "code_shown" && tgCodeEl && tgCodeEl.textContent !== String(data.code || ""))) {
              tgRender(data.status, data.code);
            }
          }
          tgSchedule();
        })
        .catch(function () { tgBusy = false; tgDelay = Math.min(tgDelay * 2, 120000); tgSchedule(); });
    };

    // A hidden tab does not poll; coming back checks soon (respecting the minimum gap).
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden && tgIsLive(tgCurrent) && !tgTimer && !tgBusy) tgSchedule();
    });

    if (tgStartForm) {
      tgStartForm.addEventListener("submit", function (event) {
        event.preventDefault();
        var button = tgStartForm.querySelector("button[type=submit]");
        if (button) button.disabled = true;
        // The buyer layout has no csrf <meta>: the form's own hidden field carries the token.
        var csrfField = tgStartForm.querySelector("input[name=csrf_token]");
        var meta = csrfField ? { getAttribute: function () { return csrfField.value; } } : document.querySelector('meta[name="csrf-token"]');
        var fallback = function () { tgStartForm.submit(); };   // anything unexpected: do what the page does without JS (form.submit() fires no submit event)
        fetch(tgStartForm.getAttribute("action"), {
          method: "POST",
          credentials: "same-origin",
          headers: { Accept: "application/json", "X-CSRFToken": meta ? meta.getAttribute("content") : "" },
          body: new URLSearchParams(new FormData(tgStartForm))
        }).then(function (r) {
          if (r.status === 409 || r.status === 401) { window.location.reload(); return null; }   // not_claimable / lost the claim
          if (!r.ok) { fallback(); return null; }
          return r.json();
        }).then(function (data) {
          if (!data) return;
          tgDelay = tgBase;
          tgRender(data.status && data.status !== "waiting" ? data.status : "listening", "");
          tgSchedule();
        }).catch(function () { window.location.reload(); });
      });
    }

    tgSchedule();
  }

  // ── Forms ────────────────────────────────────────────────────────────────
  // A <details class="advanced"> that holds the target is opened (error links, failed validation).
  var openAdvanced = function (el) {
    var box = el && el.closest ? el.closest("details") : null;
    if (box && !box.open) box.open = true;
  };

  // Password show/hide: <button data-password-toggle aria-controls="<input id>" data-label-show data-label-hide>
  var passwordToggles = [];
  document.querySelectorAll("[data-password-toggle]").forEach(function (btn) {
    var input = document.getElementById(btn.getAttribute("aria-controls"));
    if (!input) return;
    var setShown = function (shown) {
      input.type = shown ? "text" : "password";
      btn.textContent = btn.getAttribute(shown ? "data-label-hide" : "data-label-show") || btn.textContent;
      btn.setAttribute("aria-pressed", shown ? "true" : "false");
    };
    btn.addEventListener("click", function () { setShown(input.type === "password"); });
    passwordToggles.push(function () { setShown(false); });
  });
  // Never leave a revealed password in the bfcache.
  window.addEventListener("pagehide", function () { passwordToggles.forEach(function (reset) { reset(); }); });

  // After a failed submit the server renders <div data-error-summary tabindex="-1">: focus it, and let
  // every item jump to its field (opening the "advanced" block that holds it).
  var errorSummary = document.querySelector("[data-error-summary]");
  if (errorSummary) {
    errorSummary.focus();
    errorSummary.querySelectorAll("[data-error-link]").forEach(function (link) {
      link.addEventListener("click", function (event) {
        var target = document.getElementById((link.getAttribute("href") || "").slice(1));
        if (!target) return;
        event.preventDefault();
        openAdvanced(target);
        target.focus();
      });
    });
  }

  // Show a field only while another select has one of the listed values (progressive enhancement:
  // without JS every field is visible and submitted).
  // <div data-show-when="kind" data-show-values="secret_bundle|other">
  document.querySelectorAll("[data-show-when]").forEach(function (box) {
    var control = document.getElementById("f-" + box.getAttribute("data-show-when"));
    if (!control) return;
    var allowed = (box.getAttribute("data-show-values") || "").split("|");
    var sync = function () {
      box.hidden = allowed.indexOf(control.value) === -1 && !box.querySelector(".has-error");
    };
    control.addEventListener("change", sync);
    sync();
  });

  // Light client-side validation on blur: required, number, http(s) URL, e-mail, number range.
  // Progressive enhancement only: the server stays the authority and re-checks everything.
  // <form data-validate-form data-msg-required="..." ...> with fields inside <div class="field">.
  document.querySelectorAll("form[data-validate-form]").forEach(function (form) {
    form.noValidate = true;   // we show our own messages; without JS the browser's own checks apply
    var message = function (key) { return form.getAttribute("data-msg-" + key) || ""; };
    var skip = function (el) {
      return !el.name || el.disabled || el.type === "hidden" || el.type === "file" || el.type === "checkbox" ||
        el.type === "submit" || el.type === "button" || !!el.closest("[hidden]");
    };
    var problem = function (el) {
      var value = (el.value || "").trim();
      if (!value) return el.required ? "required" : "";
      var kind = el.getAttribute("data-validate");
      if (kind === "number") {
        if (el.type === "number") {
          if (el.validity.badInput) return "number";
          if (el.validity.rangeUnderflow) return "too_small";
          if (el.validity.rangeOverflow) return "too_large";
        } else if (!/^-?\d+([.,]\d+)?$/.test(value)) {
          return "number";
        } else {   // text inputs with inputmode=numeric still honour min / max
          var num = parseFloat(value.replace(",", "."));
          var lo = parseFloat(el.getAttribute("min")), hi = parseFloat(el.getAttribute("max"));
          if (!isNaN(lo) && num < lo) return "too_small";
          if (!isNaN(hi) && num > hi) return "too_large";
        }
      } else if (kind === "http-url") {
        if (!/^https?:\/\/[^\s@]+$/i.test(value)) return "url";
      } else if (kind === "email") {
        if (!/^[^@\s]+@[^@\s]+$/.test(value)) return "email";
      }
      return "";
    };
    var describedBy = function (el, id, on) {
      var ids = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(function (x) { return x && x !== id; });
      if (on) ids.push(id);
      if (ids.length) { el.setAttribute("aria-describedby", ids.join(" ")); } else { el.removeAttribute("aria-describedby"); }
    };
    var showError = function (el, key) {
      var field = el.closest(".field");
      if (!field) return;
      var box = field.querySelector(".error");
      if (!box) {
        box = document.createElement("div");
        box.className = "error";
        box.id = "e-" + el.name;
        box.setAttribute("data-client-error", "");
        field.appendChild(box);
      }
      box.textContent = message(key);
      field.classList.add("has-error");
      el.setAttribute("aria-invalid", "true");
      describedBy(el, box.id, true);
    };
    // A message rendered by the server stays until the user edits the field (it may still be wrong);
    // one created here goes away as soon as the value passes.
    var clearError = function (el, clientOnly) {
      var field = el.closest(".field");
      if (!field) return;
      var box = field.querySelector(".error");
      if (box && clientOnly && !box.hasAttribute("data-client-error")) return;
      if (box) { describedBy(el, box.id, false); box.remove(); }
      field.classList.remove("has-error");
      el.removeAttribute("aria-invalid");
    };
    var validate = function (el) {
      var key = problem(el);
      if (key) { showError(el, key); } else { clearError(el, true); }
      return key;
    };
    form.addEventListener("focusout", function (event) {
      var el = event.target;
      if (el && el.matches && el.matches("input, select, textarea") && !skip(el)) validate(el);
    });
    // Once a field shows an error, clear it as soon as the value becomes acceptable.
    form.addEventListener("input", function (event) {
      var el = event.target;
      if (!el || !el.matches || !el.matches("input, select, textarea") || skip(el)) return;
      var field = el.closest(".field");
      if (field && field.classList.contains("has-error") && !problem(el)) clearError(el);
    });
    form.addEventListener("submit", function (event) {
      var first = null;
      form.querySelectorAll("input, select, textarea").forEach(function (el) {
        if (skip(el)) return;
        if (validate(el)) {
          openAdvanced(el);   // never leave a failing field inside a collapsed block
          if (!first) first = el;
        }
      });
      if (first) {
        event.preventDefault();
        first.focus();
      }
    });
  });
})();

// 5SIM catalog: fetch-based country selection on /settings/integrations/fivesim/catalog
(function () {
  "use strict";

  var container = document.querySelector("[data-fivesim-catalog]");
  if (!container) return;

  var list = document.getElementById("catalog-country-list");
  var panel = document.getElementById("catalog-operators-panel");
  var panelBody = document.getElementById("catalog-operators-body");
  var heading = document.getElementById("catalog-operators-heading");
  var searchInput = document.querySelector("[data-catalog-search]");
  var csrfMeta = document.querySelector("meta[name=csrf-token]");

  var urlTemplate = container.getAttribute("data-operators-url") || "";
  var strLoading = container.getAttribute("data-str-loading") || "Loading…";
  var strError = container.getAttribute("data-str-error") || "Failed to load operators.";
  var strOperatorsFor = container.getAttribute("data-str-operators-for") || "Operators · {country}";
  var strNoOperators = container.getAttribute("data-str-no-operators") || "No operators available.";
  var strColOperator = container.getAttribute("data-str-col-operator") || "Operator";
  var strColProduct = container.getAttribute("data-str-col-product") || "Product";
  var strColQty = container.getAttribute("data-str-col-qty") || "Available";
  var strColPrice = container.getAttribute("data-str-col-price") || "Price";

  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  if (searchInput && list) {
    searchInput.addEventListener("input", function () {
      var q = searchInput.value.trim().toLowerCase();
      list.querySelectorAll(".catalog-country").forEach(function (li) {
        var name = li.querySelector(".catalog-country-name");
        li.hidden = !!(q && name && !name.textContent.toLowerCase().includes(q));
      });
    });
  }

  if (!panel || !panelBody || !heading || !urlTemplate) return;

  function setLoading() {
    panel.setAttribute("aria-busy", "true");
    panelBody.innerHTML = "<div class=\"panel-body\"><p class=\"catalog-loading\"><i class=\"bi bi-arrow-repeat\" aria-hidden=\"true\"></i> " + esc(strLoading) + "</p></div>";
  }

  function renderEmpty(msg) {
    panelBody.innerHTML = "<div class=\"panel-body\"><div class=\"empty\"><h3>" + esc(msg) + "</h3></div></div>";
  }

  function renderOperators(ops, countryName) {
    heading.textContent = strOperatorsFor.replace("{country}", countryName);
    if (!ops.length) { renderEmpty(strNoOperators); return; }
    var rows = "";
    ops.forEach(function (op) {
      var prods = op.products || [];
      prods.forEach(function (prod, i) {
        rows += "<tr" + (i === 0 ? " class=\"op-first\"" : "") + ">";
        if (i === 0) rows += "<td class=\"catalog-op-name\" rowspan=\"" + prods.length + "\">" + esc(op.slug) + "</td>";
        rows += "<td>" + esc(prod.name) + "</td>";
        rows += "<td class=\"num\">" + (prod.qty || 0) + "</td>";
        rows += "<td class=\"num catalog-price\">" + (prod.price || 0).toFixed(2) + "</td>";
        rows += "</tr>";
      });
    });
    panelBody.innerHTML = "<div class=\"table-wrap\" tabindex=\"0\"><table class=\"data catalog-table\"><thead><tr>"
      + "<th>" + esc(strColOperator) + "</th>"
      + "<th>" + esc(strColProduct) + "</th>"
      + "<th class=\"num\">" + esc(strColQty) + "</th>"
      + "<th class=\"num\">" + esc(strColPrice) + "</th>"
      + "</tr></thead><tbody>" + rows + "</tbody></table></div>";
  }

  document.addEventListener("click", function (e) {
    var link = e.target.closest(".catalog-country-link");
    if (!link) return;
    e.preventDefault();
    var li = link.closest("[data-catalog-country]");
    if (!li) return;
    var slug = li.getAttribute("data-catalog-country");
    var countryName = (li.querySelector(".catalog-country-name") || {}).textContent || slug;

    if (list) {
      list.querySelectorAll(".catalog-country").forEach(function (el) {
        var active = el === li;
        el.classList.toggle("is-selected", active);
        el.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
    window.history.pushState({}, "", link.href);
    heading.textContent = strOperatorsFor.replace("{country}", countryName);
    setLoading();

    var url = urlTemplate.replace("__country__", encodeURIComponent(slug));
    fetch(url, {
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRFToken": csrfMeta ? csrfMeta.content : "" }
    })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function (data) {
        renderOperators(data.operators || [], countryName);
        panel.setAttribute("aria-busy", "false");
      })
      .catch(function () {
        panelBody.innerHTML = "<div class=\"panel-body\"><p class=\"text-muted\">" + esc(strError) + "</p></div>";
        panel.setAttribute("aria-busy", "false");
      });
  });
}());
