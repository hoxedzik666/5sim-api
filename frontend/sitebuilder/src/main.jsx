import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

const el = document.querySelector("[data-site-builder-app]");

function readJsonAttribute(node, name) {
  try {
    return JSON.parse(node.dataset[name] || "{}");
  } catch {
    return {};
  }
}

const labels = el ? readJsonAttribute(el, "labels") : {};
const messages = el ? readJsonAttribute(el, "messages") : {};
const errors = el ? readJsonAttribute(el, "errors") : {};

function tr(key, values = {}) {
  const template = messages[key] || labels[key] || key;
  return String(template).replace(/\{([a-zA-Z0-9_]+)\}/g, (_, name) => String(values[name] ?? `{${name}}`));
}

function apiErrorCopy(error, status) {
  const fieldMap = error?.error?.fields && typeof error.error.fields === "object" ? error.error.fields : {};
  const firstCode = Object.values(fieldMap)[0];
  if (status === 409 || error?.error?.code === "site_stale_page") return tr("site.editor.error_stale");
  if (status === 400 && firstCode) return tr("site.editor.error_validation");
  return tr("site.editor.error_request");
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    credentials: "same-origin",
    headers: { Accept: "application/json", ...(options.headers || {}) },
  });
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const failure = new Error(apiErrorCopy(body, response.status));
    failure.status = response.status;
    failure.fields = body?.fields || body?.error?.fields || {};
    failure.code = body?.error?.code || "";
    throw failure;
  }
  return body;
}

function makeId(taken = new Set()) {
  let candidate = "";
  do {
    if (window.crypto?.getRandomValues) {
      const bytes = new Uint8Array(4);
      window.crypto.getRandomValues(bytes);
      candidate = `b-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
    } else {
      candidate = `b-${Math.floor(Math.random() * 0xffffffff).toString(16).padStart(8, "0")}`;
    }
  } while (taken.has(candidate));
  return candidate;
}

function freshData(field) {
  if (field.kind === "items") return [];
  if (field.default !== undefined && field.default !== null) return field.default;
  if (field.kind === "bool") return false;
  if (field.kind === "int") return field.min ?? 0;
  return "";
}

function freshBlock(type, takenIds) {
  return { type: type.type, id: makeId(takenIds), data: Object.fromEntries(type.fields.map((field) => [field.name, freshData(field)])) };
}

function fieldError(errorsByPath, path) {
  const code = errorsByPath[path];
  if (!code) return "";
  return errors[code] || messages[code] || code;
}

function InputField({ spec, value, onChange, error, id, path, errorsByPath, disabled, itemIndex }) {
  const label = labels[spec.label_key] || spec.name;
  const inputId = `${id}${itemIndex === undefined ? "" : `-${itemIndex}`}`;
  const errorId = error ? `${inputId}-error` : undefined;
  const help = spec.kind === "link" ? messages["site.help.link"] : spec.kind === "icon" ? messages["site.help.icon"] : "";
  const helpId = help ? `${inputId}-help` : undefined;
  const describedBy = [helpId, errorId].filter(Boolean).join(" ") || undefined;

  if (spec.kind === "items") {
    const rows = Array.isArray(value) ? value : [];
    const addRow = () => {
      if (rows.length >= spec.max_items) return;
      const blank = Object.fromEntries((spec.fields || []).map((field) => [field.name, freshData(field)]));
      onChange([...rows, blank]);
    };
    const updateRow = (index, fieldName, fieldValue) => {
      onChange(rows.map((row, rowIndex) => rowIndex === index ? { ...row, [fieldName]: fieldValue } : row));
    };
    const removeRow = (index) => onChange(rows.filter((_, rowIndex) => rowIndex !== index));
    return (
      <fieldset className="sb-items">
        <legend className="form-label">{label}</legend>
        {error && <p className="sb-field-error" role="alert">{error}</p>}
        {rows.map((row, index) => (
          <div className="sb-item-row" key={`${inputId}-${index}`}>
            <div className="sb-item-fields">
              {(spec.fields || []).map((subfield) => (
                <InputField
                  key={subfield.name}
                  spec={subfield}
                  value={row?.[subfield.name] ?? ""}
                  onChange={(next) => updateRow(index, subfield.name, next)}
                  error={fieldError(errorsByPath, `${path}.${index}.${subfield.name}`)}
                  id={`${inputId}-${subfield.name}`}
                  path={`${path}.${index}.${subfield.name}`}
                  errorsByPath={errorsByPath}
                  disabled={disabled}
                  itemIndex={index}
                />
              ))}
            </div>
            <button type="button" className="btn btn-outline-danger sb-row-remove" onClick={() => removeRow(index)}
                    disabled={disabled || rows.length <= spec.min_items}
                    aria-label={tr("site.editor.remove_item", { index: index + 1 })}>
              {tr("site.editor.remove")}
            </button>
          </div>
        ))}
        <button type="button" className="btn btn-outline-secondary" onClick={addRow} disabled={disabled || rows.length >= spec.max_items}>
          {tr("site.editor.add_item")}
        </button>
      </fieldset>
    );
  }

  if (spec.kind === "bool") {
    return (
      <div className="form-check sb-check-field">
        <input className="form-check-input" type="checkbox" id={inputId} checked={Boolean(value)} disabled={disabled}
               aria-describedby={describedBy} onChange={(event) => onChange(event.target.checked)} />
        <label className="form-check-label" htmlFor={inputId}>{label}</label>
        {error && <div className="sb-field-error" id={errorId} role="alert">{error}</div>}
      </div>
    );
  }

  if (spec.kind === "choice") {
    return (
      <div className="mb-3">
        <label className="form-label" htmlFor={inputId}>{label}</label>
        <select className="form-select" id={inputId} value={value ?? ""} disabled={disabled} aria-invalid={Boolean(error)} aria-describedby={describedBy}
                onChange={(event) => onChange(event.target.value)}>
          {(spec.choices || []).map((choice) => (
            <option key={choice} value={choice}>{labels[`site.choice.${choice}`] || choice}</option>
          ))}
        </select>
        {error && <div className="sb-field-error" id={errorId} role="alert">{error}</div>}
      </div>
    );
  }

  const multiline = spec.kind === "textarea";
  const inputType = spec.kind === "int" ? "number" : "text";
  const common = {
    id: inputId,
    className: multiline ? "form-control" : "form-control",
    value: value ?? "",
    maxLength: spec.max_len || undefined,
    min: spec.min ?? undefined,
    max: spec.max ?? undefined,
    inputMode: spec.kind === "int" ? "numeric" : undefined,
    autoComplete: "off",
    disabled,
    "aria-invalid": Boolean(error),
    "aria-describedby": describedBy,
    onChange: (event) => onChange(spec.kind === "int" ? (event.target.value === "" ? "" : Number(event.target.value)) : event.target.value),
  };
  return (
    <div className="mb-3">
      <label className="form-label" htmlFor={inputId}>{label}</label>
      {multiline ? <textarea {...common} rows={spec.max_len > 1000 ? 6 : 3} /> : <input {...common} type={inputType} />}
      {help && <div className="form-text" id={helpId}>{help}</div>}
      {error && <div className="sb-field-error" id={errorId} role="alert">{error}</div>}
    </div>
  );
}

function SiteBuilder({ root }) {
  const apiPage = root.dataset.apiPage;
  const apiBlocks = root.dataset.apiBlocks;
  const apiTypes = root.dataset.apiTypes;
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const [types, setTypes] = useState([]);
  const [blocks, setBlocks] = useState([]);
  const [savedBlocks, setSavedBlocks] = useState([]);
  const [version, setVersion] = useState(root.dataset.updatedAt || "");
  const [status, setStatus] = useState("loading");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [fieldErrors, setFieldErrors] = useState({});
  const errorSummaryRef = useRef(null);
  const [newType, setNewType] = useState("");
  const [maxBlocks, setMaxBlocks] = useState(40);

  const dirty = useMemo(() => JSON.stringify(blocks) !== JSON.stringify(savedBlocks), [blocks, savedBlocks]);
  const typeByName = useMemo(() => Object.fromEntries(types.map((type) => [type.type, type])), [types]);

  useEffect(() => {
    if (status === "error" && Object.keys(fieldErrors).length > 0) errorSummaryRef.current?.focus();
  }, [status, fieldErrors]);

  useEffect(() => {
    function warnOnUnsaved(event) {
      if (!dirty) return;
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warnOnUnsaved);
    return () => window.removeEventListener("beforeunload", warnOnUnsaved);
  }, [dirty]);

  useEffect(() => {
    let active = true;
    Promise.all([requestJson(apiPage), requestJson(apiTypes)])
      .then(([page, typeData]) => {
        if (!active) return;
        const initial = Array.isArray(page.draft_blocks) ? page.draft_blocks : [];
        setTypes(typeData.types || []);
        setMaxBlocks(typeData.limits?.max_blocks || 40);
        setBlocks(initial);
        setSavedBlocks(initial);
        setVersion(page.updated_at || root.dataset.updatedAt || "");
        setNewType(typeData.types?.[0]?.type || "");
        setStatus("ready");
        const fallback = root.parentElement?.querySelector("[data-site-builder-fallback]");
        if (fallback) fallback.hidden = true;
        root.hidden = false;
      })
      .catch((error) => {
        if (!active) return;
        setNotice(error.message || tr("site.editor.error_load"));
        setStatus("error");
      });
    return () => { active = false; };
  }, [apiPage, apiTypes, root]);

  const updateBlock = useCallback((blockId, transform) => {
    setBlocks((current) => current.map((block) => block.id === blockId ? transform(block) : block));
    setStatus("ready");
    setFieldErrors({});
    setNotice("");
  }, []);

  function addBlock(event) {
    event.preventDefault();
    const type = typeByName[newType];
    if (!type || blocks.length >= maxBlocks) return;
    setBlocks((current) => [...current, freshBlock(type, new Set(current.map((block) => block.id)))]);
    setStatus("ready");
    setNotice("");
    setFieldErrors({});
  }

  function moveBlock(index, direction) {
    setBlocks((current) => {
      const next = [...current];
      const target = index + direction;
      if (target < 0 || target >= next.length) return current;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
    setStatus("ready");
    setNotice("");
    setFieldErrors({});
  }

  function deleteBlock(index) {
    if (!window.confirm(tr("site.confirm_delete_block"))) return;
    setBlocks((current) => current.filter((_, blockIndex) => blockIndex !== index));
    setStatus("ready");
    setNotice("");
    setFieldErrors({});
  }

  async function saveDraft(event) {
    event.preventDefault();
    if (busy || !dirty) return;
    setBusy(true);
    setStatus("saving");
    setNotice("");
    setFieldErrors({});
    try {
      const result = await requestJson(apiBlocks, {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ blocks, updated_at: version }),
      });
      setBlocks(result.blocks || []);
      setSavedBlocks(result.blocks || []);
      setVersion(result.updated_at || version);
      setStatus("saved");
      setNotice(tr("site.editor.saved"));
    } catch (error) {
      setStatus("error");
      setFieldErrors(error.fields || {});
      setNotice(error.message || tr("site.editor.error_request"));
      if (error.status === 409) setNotice(tr("site.editor.error_stale"));
    } finally {
      setBusy(false);
    }
  }

  if (status === "loading") {
    return <p className="sb-status" role="status" aria-live="polite">{tr("site.editor.loading")}</p>;
  }
  if (status === "error" && blocks.length === 0) {
    return (
      <div className="alert alert-danger" role="alert">
        <p>{notice || tr("site.editor.error_load")}</p>
        <a className="btn btn-outline-secondary" href={window.location.href}>{tr("site.editor.reload")}</a>
      </div>
    );
  }

  return (
    <section className="site-builder-react" aria-label={tr("site.builder")} aria-busy={busy}>
      <div className="sb-toolbar">
        <p className="sb-status" role="status" aria-live="polite">
          {busy ? tr("site.editor.saving") : dirty ? tr("site.editor.unsaved") : status === "saved" ? tr("site.editor.saved") : tr("site.editor.ready")}
        </p>
        <button type="button" className="btn btn-primary" onClick={saveDraft} disabled={busy || !dirty}>
          {busy ? tr("site.editor.saving") : tr("site.editor.save")}
        </button>
      </div>

      {notice && <div className={`alert ${status === "error" ? "alert-danger" : "alert-success"}`} role={status === "error" ? "alert" : "status"}>{notice}</div>}
      {status === "error" && fieldErrors && Object.keys(fieldErrors).length > 0 && (
        <div className="alert alert-danger" role="alert" tabIndex={-1} ref={errorSummaryRef} aria-labelledby="site-editor-error-summary">
          <h2 className="h6" id="site-editor-error-summary">{tr("site.editor.error_summary")}</h2>
          <ul className="mb-0">
            {Object.entries(fieldErrors).map(([path, code]) => (
              <li key={path}><code>{path}</code>: {errors[code] || code}</li>
            ))}
          </ul>
        </div>
      )}

      {blocks.length === 0 && (
        <div className="alert alert-secondary" role="status">
          <p>{tr("site.editor.empty")}</p>
        </div>
      )}

      <div className="sb-block-list">
        {blocks.map((block, index) => {
          const type = typeByName[block.type];
          if (!type) return null;
          return (
            <article className="card sb-block-card" key={block.id} aria-labelledby={`${block.id}-heading`}>
              <header className="card-header sb-block-header">
                <h2 className="h5 mb-0" id={`${block.id}-heading`}>
                  <span className="sb-block-number">{index + 1}</span>
                  {labels[type.label_key] || block.type}
                </h2>
                <div className="sb-block-actions" aria-label={tr("site.editor.block_actions", { type: labels[type.label_key] || block.type })}>
                  <button type="button" className="btn btn-outline-secondary" onClick={() => moveBlock(index, -1)}
                          disabled={busy || index === 0} aria-label={tr("site.editor.move_up", { type: labels[type.label_key] || block.type })}>
                    {tr("site.action.move_up")}
                  </button>
                  <button type="button" className="btn btn-outline-secondary" onClick={() => moveBlock(index, 1)}
                          disabled={busy || index === blocks.length - 1} aria-label={tr("site.editor.move_down", { type: labels[type.label_key] || block.type })}>
                    {tr("site.action.move_down")}
                  </button>
                  <button type="button" className="btn btn-outline-danger" onClick={() => deleteBlock(index)} disabled={busy}
                          aria-label={tr("site.editor.delete", { type: labels[type.label_key] || block.type })}>
                    {tr("site.action.delete")}
                  </button>
                </div>
              </header>
              <div className="card-body">
                {type.fields.length === 0 ? (
                  <p className="text-body-secondary mb-0">{tr("site.block_no_fields")}</p>
                ) : (
                  <div className="row">
                    {type.fields.map((field) => (
                      <div className={`col-12 ${field.kind === "textarea" || field.kind === "items" ? "" : "col-lg-6"}`} key={field.name}>
                        <InputField
                          spec={field}
                          value={block.data?.[field.name] ?? freshData(field)}
                          error={fieldError(fieldErrors, `${index}.${field.name}`)}
                          id={`${block.id}-${field.name}`}
                          path={`${index}.${field.name}`}
                          errorsByPath={fieldErrors}
                          disabled={busy}
                          onChange={(value) => updateBlock(block.id, (current) => ({
                            ...current,
                            data: { ...current.data, [field.name]: value },
                          }))}
                        />
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </article>
          );
        })}
      </div>

      <form className="sb-add-form" onSubmit={addBlock}>
        <label className="form-label" htmlFor="sb-new-type">{tr("site.block_type")}</label>
        <div className="sb-add-controls">
          <select className="form-select" id="sb-new-type" value={newType} onChange={(event) => setNewType(event.target.value)} disabled={busy || blocks.length >= maxBlocks}>
            {types.map((type) => <option key={type.type} value={type.type}>{labels[type.label_key] || type.type}</option>)}
          </select>
          <button type="submit" className="btn btn-outline-primary" disabled={busy || blocks.length >= maxBlocks || !newType}>
            {tr("site.add_block")}
          </button>
        </div>
        {blocks.length >= maxBlocks && <p className="form-text">{tr("site.editor.limit_reached", { count: maxBlocks })}</p>}
      </form>

      <div className="sb-footer-actions">
        <a className="btn btn-outline-secondary" href={root.dataset.previewUrl} target="_blank" rel="noopener">
          {tr("site.preview")}
        </a>
        <a className="btn btn-outline-secondary" href={root.dataset.detailUrl}>
          {tr("site.page_settings")}
        </a>
      </div>
    </section>
  );
}

if (el) createRoot(el).render(<SiteBuilder root={el} />);
