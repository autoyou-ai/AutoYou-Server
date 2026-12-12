"use strict";

const base = location.pathname.startsWith("/agent/app_builder_agent") ? "/agent/app_builder_agent/" : "/";
const chunkBytes = 384 * 1024;
const remoteChunkBytes = 32 * 1024;
const maxBytes = 256 * 1024 * 1024;
const maxFiles = 12000;
const uploadCacheAge = 24 * 60 * 60 * 1000;
const byId = (id) => document.getElementById(id);

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  let body = options.body;
  if (body && !(body instanceof Blob)) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }
  const response = await fetch(`${base}api/${path}`, {...options, headers, body, cache: "no-store", redirect: "error"});
  const data = await response.json().catch(() => ({}));
  if (!response.ok && !(response.status === 409 && data.expected_offset)) {
    const error = new Error(data.detail || data.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

// Keep one pending project in this browser. A blocked or full cache leaves the
// ordinary upload available for as long as the page stays open.
function uploadCache(update) {
  return new Promise((resolve) => {
    let open;
    try {
      open = indexedDB.open("autoyou-app-builder", 1);
    } catch (_) {
      resolve(null);
      return;
    }
    open.onupgradeneeded = () => open.result.createObjectStore("uploads");
    open.onerror = () => resolve(null);
    let blocked = false;
    open.onblocked = () => {
      blocked = true;
      resolve(null);
    };
    open.onsuccess = () => {
      const database = open.result;
      if (blocked) {
        database.close();
        return;
      }
      const transaction = database.transaction("uploads", update ? "readwrite" : "readonly");
      const store = transaction.objectStore("uploads");
      const saved = store.get("pending");
      saved.onsuccess = () => {
        if (!update) return;
        const next = update(saved.result);
        if (next === null) store.delete("pending");
        else if (next !== undefined) store.put(next, "pending");
      };
      transaction.oncomplete = () => {
        database.close();
        resolve(saved.result || null);
      };
      transaction.onabort = () => {
        database.close();
        resolve(null);
      };
    };
  });
}

const initialLogin = byId("initial-app-login");
if (initialLogin) {
  initialLogin.addEventListener("toggle", async () => {
    if (!initialLogin.open || !byId("initial-login-values").hidden) return;
    const status = byId("initial-login-status");
    status.textContent = "Loading login details...";
    try {
      const data = await request("builds/" + initialLogin.dataset.job + "/initial-login", {method: "POST"});
      byId("initial-login-email").textContent = data.email;
      byId("initial-login-password").textContent = data.password;
      byId("initial-login-values").hidden = false;
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    }
  });
}

const runner = byId("run-form");
if (runner) {
  runner.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = runner.querySelector("button");
    const output = byId("run-output");
    output.textContent = "Running...";
    button.disabled = true;
    try {
      const data = await request(`builds/${runner.dataset.job}/invoke`, {
        method: "POST", body: {arguments: byId("run-input").value},
      });
      output.textContent = data.output || "Command finished.";
    } catch (error) {
      output.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

// A running server can still render the older API page after its assets update.
const apiForm = byId("api-form");
if (apiForm) {
  const method = byId("api-method");
  const jsonBody = byId("request-json");
  const output = byId("run-output");
  method.addEventListener("change", () => {
    jsonBody.hidden = method.value === "GET";
    apiForm.querySelector(".body-label").hidden = jsonBody.hidden;
  });
  apiForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const send = apiForm.querySelector("button");
    send.disabled = true;
    output.textContent = "Sending...";
    try {
      const path = byId("api-path").value.trim().replace(/^\/+/, "");
      const baseUrl = new URL(apiForm.dataset.preview, location.origin);
      const target = new URL(path, baseUrl);
      if (target.origin !== baseUrl.origin || !target.pathname.startsWith(baseUrl.pathname)) throw new Error("Enter a path in this app.");
      const options = {method: method.value, credentials: "omit", redirect: "error"};
      if (method.value !== "GET" && jsonBody.value.trim()) {
        options.headers = {"Content-Type": "application/json"};
        options.body = JSON.stringify(JSON.parse(jsonBody.value));
      }
      const response = await fetch(target, options);
      const text = await response.text();
      const excerpt = text.length > 40000 ? text.slice(0, 40000) + "\n[response truncated]" : text;
      output.textContent = `HTTP ${response.status}\n${excerpt}`;
    } catch (error) {
      output.textContent = error.message;
    } finally {
      send.disabled = false;
    }
  });
}

const form = byId("source-form");
if (form) {
  const folder = byId("folder-input");
  const archive = byId("archive-input");
  const zone = byId("drop-zone");
  const transferStatus = byId("transfer");
  const progress = byId("progress");
  const transferLabel = byId("transfer-label");
  const nativeFolderPicker = window.webkit?.messageHandlers?.autoyouAppBuilderFolder;
  const requestedBuild = new URLSearchParams(location.search).get("build");
  let reopen = /^[0-9a-f]{24}$/.test(requestedBuild || "");
  let busy = false;
  let last = "";
  let idempotentUploads = false;
  let pendingUpload;
  let resumeAfter = 0;
  const actionButtons = [form.querySelector("button"), byId("choose-folder"), byId("choose-archive")];

  function notice(message, isError = false) {
    const target = byId("notice");
    target.hidden = !message;
    target.classList.toggle("error", isError);
    target.textContent = message;
  }

  function button(label, action, style = "quiet") {
    const control = document.createElement("button");
    control.type = "button";
    control.className = style;
    control.textContent = label;
    control.addEventListener("click", async () => {
      control.disabled = true;
      notice("");
      try {
        await action();
        await refresh();
      } catch (error) {
        notice(error.message, true);
      } finally {
        control.disabled = false;
      }
    });
    return control;
  }

  function render(builds) {
    const parent = byId("builds");
    const signature = JSON.stringify(builds);
    if (signature === last) return;
    last = signature;
    byId("build-count").textContent = builds.length ? `${builds.length} ${builds.length === 1 ? "app" : "apps"}` : "";
    if (!builds.length) {
      const empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "Your first build will appear here.";
      parent.replaceChildren(empty);
      return;
    }
    parent.replaceChildren(...builds.map((job) => {
      const card = document.createElement("article");
      card.className = "build";
      const details = document.createElement("div");
      const title = document.createElement("h3");
      title.textContent = job.title;
      const state = document.createElement("span");
      state.className = `status ${job.phase}`;
      state.textContent = job.phase[0].toUpperCase() + job.phase.slice(1);
      const message = document.createElement("p");
      message.textContent = job.message;
      if (job.phase === "uploading" && job.size) {
        message.textContent = `${Math.floor(100 * job.uploaded / job.size)}% uploaded`;
      }
      details.append(title, state, message);
      const actions = document.createElement("div");
      actions.className = "actions";
      if (job.launch_path) {
        const open = document.createElement("a");
        open.href = job.launch_path;
        open.textContent = "Open app";
        open.className = "open-app";
        actions.append(open);
      }
      if (["ready", "failed"].includes(job.phase)) {
        actions.append(button(job.phase === "ready" ? "Restart" : "Retry", () => request(`builds/${job.id}/restart`, {method: "POST"})));
      }
      if (["ready", "failed", "uploading"].includes(job.phase) && !busy) {
        actions.append(button("Remove", async () => {
          if (window.confirm(`Remove ${job.title}, its saved project, and its app data?`)) {
            await request(`builds/${job.id}`, {method: "DELETE"});
            if (job.phase === "uploading") await forgetUpload(job.id);
          }
        }, "text-button"));
      }
      card.append(details, actions);
      return card;
    }));
  }

  async function refresh() {
    const data = await request("builds?capabilities=true");
    idempotentUploads = data.idempotent_uploads === true;
    render(data.builds);
    if (reopen) {
      const job = data.builds.find((entry) => entry.id === requestedBuild);
      const launch = `/agent/app_builder_agent/apps/${requestedBuild}/`;
      if (job?.phase === "ready" && job.launch_path === launch) {
        reopen = false;
        const key = `autoyou-app-reopened:${requestedBuild}`;
        let recentlyReopened = false;
        try {
          const now = Date.now();
          recentlyReopened = now - Number(sessionStorage.getItem(key)) < 60000;
          if (!recentlyReopened) sessionStorage.setItem(key, String(now));
        } catch (_) {
          // The app can still open if the browser disables session storage.
        }
        if (!recentlyReopened) location.replace(launch);
      }
    }
    return data;
  }

  async function poll() {
    let delay = 4500;
    try {
      const {builds: jobs, upload_chunk_bytes: limit} = await refresh();
      const resumed = await resumeUpload(jobs, limit);
      if (resumed || jobs.some((job) => !["ready", "failed", "uploading"].includes(job.phase))) delay = 1400;
    } catch (error) {
      notice(error.message, true);
      byId("builds").textContent = "Builds are unavailable.";
      last = "";
      delay = 10000;
    }
    window.setTimeout(poll, delay);
  }

  async function submit(work) {
    if (busy) return;
    busy = true;
    actionButtons.forEach((control) => { control.disabled = true; });
    notice("");
    try {
      if (await work() !== false) notice("Project submitted. Track it in Your builds.");
    } catch (error) {
      notice(error.message, true);
    } finally {
      transferStatus.hidden = true;
      busy = false;
      last = "";
      actionButtons.forEach((control) => { control.disabled = false; });
      try { await refresh(); } catch (_) { /* The background poll retries. */ }
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit(async () => {
      const input = byId("source");
      const value = input.value.trim();
      const kind = /^(?:https?:\/\/|(?:github|gitlab)\.com\/)/i.test(value) ? "url" : "folder";
      await request("builds", {method: "POST", body: {kind, source: value}});
      input.value = "";
    });
  });

  function encodeFolder(entries) {
    const files = entries.map((entry) => entry.file);
    if (!files.length || files.length > maxFiles || files.reduce((total, file) => total + file.size, 0) > maxBytes) {
      throw new Error("Choose a project with up to 12,000 files and 256 MB of data.");
    }
    const manifest = new TextEncoder().encode(JSON.stringify(entries.map((entry) => [entry.path, entry.file.size])));
    if (manifest.length > 4 * 1024 * 1024) throw new Error("The project file list is too large.");
    const prefix = new ArrayBuffer(4);
    new DataView(prefix).setUint32(0, manifest.length);
    return new Blob([prefix, manifest, ...files]);
  }

  async function retryUpload(action, label) {
    for (const delay of [500, 1000, 2000, 4000, 8000, 8000, 0]) {
      const attempt = new AbortController();
      const timeout = setTimeout(() => attempt.abort(), 45000);
      try {
        return await action(attempt.signal);
      } catch (error) {
        const status = error.status;
        if (!delay || (status && status < 500 && ![408, 425, 429].includes(status))) throw error;
      } finally {
        clearTimeout(timeout);
      }
      label.textContent = "Retrying the upload...";
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }

  function isNativeArchive(source) {
    return source && typeof source.handle === "string" && /^[0-9a-f]{32}$/.test(source.handle) &&
      Number.isSafeInteger(source.size) && source.size > 0 && source.size <= maxBytes;
  }

  function uploadSource(upload) {
    return upload?.source ?? upload?.blob;
  }

  async function releaseNativeArchive(source) {
    if (nativeFolderPicker && isNativeArchive(source)) {
      try { await nativeFolderPicker.postMessage({op: "release", handle: source.handle}); } catch (_) {}
    }
  }

  async function readUploadSlice(source, offset, limit) {
    if (source instanceof Blob) return source.slice(offset, offset + limit, "application/octet-stream");
    const length = Math.min(limit, source.size - offset);
    const encoded = await nativeFolderPicker.postMessage({op: "read", handle: source.handle, offset, length});
    if (typeof encoded !== "string") {
      const error = new Error("The saved folder is unavailable. Choose the project folder again.");
      error.status = 410;
      throw error;
    }
    const data = atob(encoded);
    if (data.length !== length) throw new Error("The selected folder could not be read completely.");
    return new Blob([Uint8Array.from(data, (byte) => byte.charCodeAt(0))], {type: "application/octet-stream"});
  }

  async function send(kind, title, source) {
    let retained = false;
    try {
      if (!source.size || source.size > maxBytes + (kind === "upload" ? 4 * 1024 * 1024 + 4 : 0)) {
        throw new Error("The upload is empty or larger than 256 MB.");
      }
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, "0")).join("");
      const body = {kind, source: title, size: source.size, upload_key: key};
      progress.value = 0;
      transferLabel.textContent = "Starting the upload...";
      transferStatus.hidden = false;
      const create = async (signal) => {
        const job = await request("builds", {method: "POST", body, signal});
        if (!/^[0-9a-f]{24}$/.test(job.id) || job.size !== source.size || !validOffset(job.uploaded, source)) {
          throw new Error("The server could not confirm the upload.");
        }
        return job;
      };
      const job = idempotentUploads ? await retryUpload(create, transferLabel) : await create();
      if (/^[0-9a-f]{64}$/.test(job.upload_receipt)) {
        const saved = {id: job.id, receipt: job.upload_receipt, kind, source, expires: Date.now() + uploadCacheAge};
        const previous = pendingUpload;
        pendingUpload = saved;
        const stored = await uploadCache(() => saved);
        const superseded = previous ?? stored;
        if (superseded?.id !== job.id) await releaseNativeArchive(uploadSource(superseded));
        retained = true;
      }
      await uploadFrom(job, source, job.upload_chunk_bytes);
    } finally {
      if (!retained) await releaseNativeArchive(source);
    }
  }

  function validOffset(offset, source) {
    return Number.isSafeInteger(offset) && offset >= 0 && offset <= source.size;
  }

  async function forgetUpload(id) {
    const previous = pendingUpload?.id === id ? pendingUpload : null;
    if (previous) pendingUpload = null;
    const stored = await uploadCache((saved) => saved?.id === id ? null : undefined);
    await releaseNativeArchive(uploadSource(previous ?? (stored?.id === id ? stored : null)));
  }

  async function resumeUpload(jobs, limit) {
    if (busy || Date.now() < resumeAfter) return false;
    if (pendingUpload === undefined) pendingUpload = await uploadCache();
    if (busy || !pendingUpload) return false;
    const {id, receipt, kind, expires} = pendingUpload;
    const source = uploadSource(pendingUpload);
    if (expires <= Date.now() || !(source instanceof Blob || (nativeFolderPicker && isNativeArchive(source)))) {
      await forgetUpload(id);
      return false;
    }
    // A paired browser can reuse its origin for a different computer. Match the
    // receipt from the authenticated build list before sending any saved files.
    const job = jobs.find((entry) => entry.id === id);
    if (!job) return false;
    if (job.phase !== "uploading") {
      await forgetUpload(id);
      return false;
    }
    if (job.upload_receipt !== receipt || job.kind !== kind || job.size !== source.size || !validOffset(job.uploaded, source)) return false;
    await submit(() => uploadFrom(job, source, limit, true));
    return true;
  }

  async function uploadFrom(job, source, limit, resumed = false) {
    const sliceBytes = Number.isInteger(limit) && limit > 0 && limit <= chunkBytes ? limit : remoteChunkBytes;
    let offset = job.uploaded;
    progress.value = Math.floor(100 * offset / source.size);
    transferLabel.textContent = resumed ? "Resuming the upload..." : "Uploading to this AutoYou computer...";
    transferStatus.hidden = false;
    try {
      while (offset < source.size) {
        const part = await readUploadSlice(source, offset, sliceBytes);
        offset = await retryUpload(async (signal) => {
          const result = await request(`builds/${job.id}/upload?offset=${offset}`, {
            method: "PUT", body: part, signal,
          });
          if (!validOffset(result.uploaded, source) || result.uploaded <= offset) {
            throw new Error("The server could not confirm upload progress.");
          }
          return result.uploaded;
        }, transferLabel);
        progress.value = Math.floor(100 * offset / source.size);
        transferLabel.textContent = `${progress.value}% uploaded`;
      }
      transferLabel.textContent = "Saving the uploaded project...";
      await retryUpload(async (signal) => {
        const finished = await request(`builds/${job.id}/finish`, {method: "POST", signal});
        if (finished.id !== job.id) throw new Error("The server could not confirm the saved project.");
      }, transferLabel);
      if (pendingUpload?.id === job.id) await forgetUpload(job.id);
    } catch (error) {
      if (error.status === 410 && pendingUpload?.id === job.id) await forgetUpload(job.id);
      resumeAfter = Date.now() + 30000;
      throw error;
    }
  }

  byId("choose-folder").addEventListener("click", (event) => {
    if (!nativeFolderPicker) {
      folder.click();
      return;
    }
    if (!event.isTrusted) return;
    submit(async () => {
      progress.value = 0;
      transferStatus.hidden = false;
      transferLabel.textContent = "Preparing project folder...";
      const source = await nativeFolderPicker.postMessage({op: "pick"});
      if (source == null) return false;
      if (!isNativeArchive(source) || typeof source.name !== "string" || !source.name.endsWith(".zip")) {
        await releaseNativeArchive(source);
        throw new Error("The selected folder could not be prepared.");
      }
      await send("archive", source.name, source);
    });
  });
  byId("choose-archive").addEventListener("click", () => archive.click());
  folder.addEventListener("change", () => {
    const files = Array.from(folder.files, (file) => ({path: file.webkitRelativePath || file.name, file}));
    folder.value = "";
    if (files.length) submit(() => send("upload", files[0].path.split("/")[0], encodeFolder(files)));
  });
  archive.addEventListener("change", () => {
    const file = archive.files[0];
    archive.value = "";
    if (file) submit(() => send("archive", file.name, file));
  });

  async function readEntry(entry, paths) {
    if (paths.length >= maxFiles) throw new Error("The folder exceeds the 12,000-file limit.");
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      paths.push({path: entry.fullPath.slice(1), file});
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      for (;;) {
        const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
        if (!batch.length) break;
        for (const child of batch) await readEntry(child, paths);
      }
    }
  }

  zone.addEventListener("dragover", (event) => { event.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("over");
    const entries = Array.from(event.dataTransfer.items || [], (item) => item.webkitGetAsEntry?.()).filter(Boolean);
    const files = Array.from(event.dataTransfer.files || []);
    if (entries.length === 1 && entries[0].isDirectory) {
      submit(async () => {
        const paths = [];
        await readEntry(entries[0], paths);
        await send("upload", entries[0].name, encodeFolder(paths));
      });
    } else if (files.length === 1 && /\.(?:zip|tar|tar\.gz|tgz|tar\.bz2|tar\.xz)$/i.test(files[0].name)) {
      submit(() => send("archive", files[0].name, files[0]));
    } else {
      notice("Drop one folder or a ZIP or TAR archive. Choose folder also works on supported browsers.", true);
    }
  });
  poll();
}
