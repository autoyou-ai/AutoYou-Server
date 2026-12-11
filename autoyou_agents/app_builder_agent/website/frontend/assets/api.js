"use strict";

const get = (id) => document.getElementById(id);
const form = get("api-form");
const preview = new URL(form.dataset.preview, location.origin);
const operationSelect = get("api-operation");
const manual = get("api-manual");
const methodSelect = get("api-method");
const jsonGroup = get("api-json");
const jsonBody = get("request-json");
const send = get("api-send");
const output = get("run-output");
const methods = ["get", "post", "put", "patch", "delete"];
const schemaBytes = 1024 * 1024;
const bodyLimit = 64000;
let operations = [];
let parameterFields = [];
let bodyFields = [];
let edited = false;

const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const scalar = (value) => ["string", "number", "boolean"].includes(typeof value);

function targetFor(path) {
  const value = path.trim();
  if (!value || value.startsWith("//") || /[\\#\x00-\x1f]/.test(value)) {
    throw new Error("Enter a path in this app.");
  }
  const target = new URL(value.replace(/^\//, ""), preview);
  if (target.origin !== preview.origin || !target.pathname.startsWith(preview.pathname)) {
    throw new Error("Enter a path in this app.");
  }
  return target;
}

async function readText(response, limit) {
  if (!response.body) return {text: "", truncated: false};
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let text = "";
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) return {text: text + decoder.decode(), truncated: false};
      if (value.length > limit) {
        text += decoder.decode(value.subarray(0, limit));
        await reader.cancel();
        return {text, truncated: true};
      }
      text += decoder.decode(value, {stream: true});
      limit -= value.length;
    }
  } finally {
    reader.releaseLock();
  }
}

function resolve(value, apiDocument) {
  let overrides;
  for (let hops = 0; record(value) && typeof value.$ref === "string"; hops += 1) {
    const {$ref, ...fields} = value;
    if (hops >= 8 || !$ref.startsWith("#/")) return {};
    overrides = {...fields, ...overrides};
    value = $ref.slice(2).split("/").reduce((parent, token) => {
      const key = token.replace(/~1/g, "/").replace(/~0/g, "~");
      return record(parent) && Object.hasOwn(parent, key) ? parent[key] : undefined;
    }, apiDocument);
  }
  if (!record(value)) return {};
  return overrides ? {...value, ...overrides} : value;
}

function describe(value, apiDocument) {
  const schema = resolve(value, apiDocument);
  if (Array.isArray(schema.allOf) && schema.allOf.length === 1) return {...resolve(schema.allOf[0], apiDocument), ...schema};
  if (Array.isArray(schema.anyOf)) {
    const choices = schema.anyOf.map((option) => resolve(option, apiDocument)).filter((option) => option.type !== "null");
    if (choices.length === 1) return {...choices[0], ...schema, type: choices[0].type};
  }
  return schema;
}

function localPrefix(value) {
  if (typeof value !== "string" || value.length > 512 || !/^\/(?:[A-Za-z0-9_.~-]+\/)*[A-Za-z0-9_.~-]*$/.test(value)) return "";
  if (value.split("/").some((part) => part === "." || part === "..")) return "";
  return value.replace(/\/$/, "");
}

function readOperations(apiDocument) {
  const legacy = apiDocument.swagger === "2.0";
  if (!legacy && (typeof apiDocument.openapi !== "string" || !apiDocument.openapi.startsWith("3."))) return [];
  const result = [];
  for (const [path, definition] of Object.entries(record(apiDocument.paths) ? apiDocument.paths : {})) {
    if (path.length > 512 || !path.startsWith("/") || path.startsWith("//") || /[\\?#\s]/.test(path)) continue;
    const item = resolve(definition, apiDocument);
    for (const method of methods) {
      const operation = resolve(item[method], apiDocument);
      if (!Object.keys(operation).length) continue;
      const parameters = new Map();
      let request = null;
      for (const definitions of [item.parameters, operation.parameters]) {
        if (!Array.isArray(definitions)) continue;
        for (const reference of definitions.slice(0, 48)) {
          const param = resolve(reference, apiDocument);
          if (param.in === "body" && legacy) request = param;
          if (!["path", "query"].includes(param.in) || typeof param.name !== "string" || param.name.length > 128) continue;
          parameters.set(`${param.in}:${param.name}`, {...param, schema: describe(param.schema || param, apiDocument)});
        }
      }
      if (!legacy) request = resolve(operation.requestBody, apiDocument);
      const content = legacy && request ? {"application/json": request} : request?.content;
      const media = record(content?.["application/json"]) ? "application/json"
        : Object.keys(content || {}).find((type) => /^application\/[A-Za-z0-9_.+-]+\+json$/.test(type) && record(content[type]));
      const body = media && method !== "get" ? describe(content[media].schema, apiDocument) : {};
      const example = media ? content[media].example ?? body.example : undefined;
      const servers = operation.servers || item.servers || apiDocument.servers;
      const prefix = localPrefix(legacy ? apiDocument.basePath : servers?.[0]?.url);
      result.push({
        path: prefix + path, method: method.toUpperCase(), parameters: [...parameters.values()], media,
        body, bodyRequired: request?.required === true, example,
        summary: typeof operation.summary === "string" ? operation.summary.slice(0, 120) : "",
      });
      if (result.length >= 100) return result;
    }
  }
  return result;
}

function makeField(container, descriptor, index) {
  const {name, schema} = descriptor;
  const id = `${container.id}-field-${index}`;
  const group = document.createElement("div");
  const label = document.createElement("label");
  label.textContent = name;
  label.htmlFor = id;
  const values = Array.isArray(schema.enum) && schema.enum.filter(scalar).slice(0, 50);
  const choices = values?.length ? values : schema.type === "boolean" ? [true, false] : null;
  const numeric = ["integer", "number"].includes(schema.type);
  const structured = ["array", "object"].includes(schema.type);
  const control = document.createElement(choices ? "select" : structured ? "textarea" : "input");
  control.id = id;
  control.required = descriptor.required;
  if (choices) {
    control.append(new Option(descriptor.required ? "Select a value" : "Omit", ""));
    choices.forEach((choice, i) => control.append(new Option(String(choice), String(i))));
    const preset = choices.indexOf(schema.default);
    if (preset >= 0) control.value = String(preset);
  } else if (numeric) {
    control.type = "number";
    control.step = schema.type === "integer" ? "1" : "any";
    if (Number.isFinite(schema.minimum)) control.min = String(schema.minimum);
    if (Number.isFinite(schema.maximum)) control.max = String(schema.maximum);
    if (Number.isFinite(schema.default)) control.value = String(schema.default);
  } else if (structured) {
    control.maxLength = 12000;
    control.placeholder = schema.type === "array" ? "[]" : "{}";
  } else {
    control.maxLength = 4096;
    if (typeof schema.default === "string") control.value = schema.default.slice(0, 4096);
  }
  group.append(label, control);
  container.querySelector(".api-fields").append(group);
  return {
    ...descriptor,
    read() {
      if (control.value === "") return undefined;
      if (choices) return choices[Number(control.value)];
      if (numeric) return control.valueAsNumber;
      if (!structured) return control.value;
      const value = JSON.parse(control.value);
      if (schema.type === "array" ? Array.isArray(value) : record(value)) return value;
      throw new Error(`Enter a JSON ${schema.type} for ${name}.`);
    },
  };
}

function renderFields(container, descriptors) {
  container.hidden = !descriptors.length;
  container.querySelector(".api-fields").replaceChildren();
  return descriptors.map((descriptor, index) => makeField(container, descriptor, index));
}

function showRequest() {
  const selected = operations[operationSelect.value];
  manual.hidden = manual.disabled = Boolean(selected);
  parameterFields = renderFields(get("api-parameters"), (selected?.parameters || []).map((parameter) => ({
    ...parameter, required: parameter.required === true || parameter.in === "path",
  })));
  const properties = selected?.body?.properties;
  const fields = record(properties) ? Object.entries(properties)
    .map(([name, value]) => ({name, schema: describe(value, selected.apiDocument)}))
    .filter(({schema}) => schema.readOnly !== true) : [];
  const typed = selected?.bodyRequired && fields.length > 0 && fields.length <= 24;
  const required = Array.isArray(selected?.body?.required) ? selected.body.required : [];
  bodyFields = renderFields(get("api-properties"), typed ? fields.map(({name, schema}) => ({
    name, required: required.includes(name), schema,
  })) : []);
  const textBody = selected ? Boolean(selected.media) && selected.method !== "GET" && !typed : methodSelect.value !== "GET";
  jsonGroup.hidden = jsonBody.disabled = !textBody;
  jsonBody.required = textBody && Boolean(selected?.bodyRequired);
  const example = selected?.example === undefined ? "" : JSON.stringify(selected.example, null, 2);
  jsonBody.value = example.length <= bodyLimit ? example : "";
}

function requestFor(selected) {
  const values = parameterFields.map((field) => ({...field, value: field.read()}));
  const path = selected ? selected.path.replace(/\{([^{}]+)\}/g, (_, name) => {
    const value = values.find((field) => field.in === "path" && field.name === name)?.value;
    if (value === undefined || value === "." || value === "..") throw new Error(`Enter a value for ${name}.`);
    return encodeURIComponent(String(value));
  }) : get("api-path").value;
  const target = targetFor(path);
  for (const {in: where, name, value, explode} of values) {
    if (where !== "query" || value === undefined) continue;
    if (Array.isArray(value) && explode !== false) {
      value.forEach((entry) => target.searchParams.append(name, String(entry)));
    } else {
      target.searchParams.set(name, record(value) ? JSON.stringify(value) : String(value));
    }
  }
  const method = selected?.method || methodSelect.value;
  const options = {method, credentials: "omit", redirect: "error", cache: "no-store"};
  if (method !== "GET" && (bodyFields.length || (!jsonBody.disabled && jsonBody.value.trim()))) {
    const body = bodyFields.length ? Object.fromEntries(bodyFields.map((field) => [field.name, field.read()]))
      : JSON.parse(jsonBody.value);
    options.body = JSON.stringify(body);
    if (options.body.length > bodyLimit) throw new Error("The JSON request is too large.");
    options.headers = {"Content-Type": selected?.media || "application/json"};
  }
  return [target, options];
}

form.addEventListener("input", () => { edited = true; });
operationSelect.addEventListener("change", showRequest);
methodSelect.addEventListener("change", () => {
  jsonGroup.hidden = jsonBody.disabled = methodSelect.value === "GET";
});
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const selected = operations[operationSelect.value];
  output.hidden = false;
  output.textContent = "Sending...";
  send.disabled = operationSelect.disabled = true;
  try {
    const [target, options] = requestFor(selected);
    const response = await fetch(target, options);
    const {text, truncated} = await readText(response, 40000);
    let result = text;
    if (!truncated && (response.headers.get("Content-Type") || "").includes("json")) {
      try { result = JSON.stringify(JSON.parse(text), null, 2); } catch {}
    }
    output.textContent = `HTTP ${response.status}\n${result}${truncated ? "\n[response truncated]" : ""}`;
  } catch (error) {
    output.textContent = error.message;
  } finally {
    send.disabled = operationSelect.disabled = false;
  }
});

async function loadOperations() {
  if (!form.dataset.schema) return;
  const cancel = new AbortController();
  const timer = setTimeout(() => cancel.abort(), 8000);
  try {
    const response = await fetch(targetFor(form.dataset.schema), {
      signal: cancel.signal, credentials: "omit", redirect: "error", cache: "no-store",
    });
    if (!response.ok) return;
    const {text, truncated} = await readText(response, schemaBytes);
    if (truncated) return;
    const apiDocument = JSON.parse(text);
    if (!record(apiDocument)) return;
    operations = readOperations(apiDocument).map((operation) => ({...operation, apiDocument}));
    if (!operations.length) return;
    operationSelect.append(new Option("Custom request", ""));
    operations.forEach(({method, path, summary}, index) => {
      operationSelect.append(new Option(`${method} ${path}${summary ? ` - ${summary}` : ""}`, String(index)));
    });
    get("api-operations").hidden = false;
    if (!edited && !send.disabled) {
      const firstRead = operations.findIndex((operation) => operation.method === "GET"
        && operation.parameters.every((field) => field.in !== "path" && !field.required));
      operationSelect.value = String(Math.max(0, firstRead));
      showRequest();
    }
  } catch {
    // The custom request form is available when the app has no usable schema.
  } finally {
    clearTimeout(timer);
  }
}

loadOperations();
