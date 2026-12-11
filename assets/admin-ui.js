// Copyright (c) 2026 OpenStorey LLC. All rights reserved.
// Licensed under the AutoYou Source-Available License.
// See LICENSE in the project root for license information.

(function () {
    "use strict";

    async function openLivePairing() {
        if (document.getElementById("ayu-live-pair")) return;
        var dialog = document.createElement("dialog");
        dialog.id = "ayu-live-pair";
        dialog.setAttribute("aria-label", "Live connect another device");
        dialog.style.cssText = "width:min(960px,96vw);max-height:96vh;padding:24px;border:0;border-radius:20px;background:var(--ayu-surface,#fff);color:inherit";
        dialog.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center"><h2>Live connect</h2><button type="button" data-live="close">Done</button></div>'
            + '<p role="status" data-live-status>Preparing your computer…</p>'
            + '<button type="button" data-live="setup">Share computer setup</button>'
            + '<div data-live-split style="display:flex;gap:16px;height:50vh;margin:16px 0"><video data-live-camera autoplay muted playsinline style="width:50%;object-fit:contain;background:#111;border-radius:16px"></video>'
            + '<div data-live-code style="width:50%;display:flex;flex-direction:column;align-items:center;justify-content:center"><img alt="Live pairing code" style="max-width:100%;max-height:90%;image-rendering:pixelated;display:none"><span data-live-counter>Scan a request, or share computer setup.</span></div></div>'
            + '<label>Paste a pairing message or shared link<textarea data-live-paste rows="2" style="width:100%"></textarea></label>'
            + '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:12px"><button type="button" data-live="paste">Use message</button><button type="button" data-live="camera">Start camera</button>'
            + '<button type="button" data-live="full">Full camera</button><button type="button" data-live="share">Share</button><button type="button" data-live="copy">Copy message</button></div>';
        document.body.appendChild(dialog);
        dialog.showModal();
        var status = dialog.querySelector("[data-live-status]"), video = dialog.querySelector("video"), image = dialog.querySelector("img");
        var frames = [], outgoing = "", invite, stream, interval, timer, polling = false, scanning = false, closed = false, sharingSetup = false;
        var assembly = { digest: "", count: 0, parts: new Map(), completed: "", started: 0 }, lastReply = "", lastReceived = "";
        function show(payload) {
            frames = payload.qr_frames || []; outgoing = payload.text || "";
            image.style.display = frames.length ? "block" : "none";
            if (frames.length) image.src = frames[0];
        }
        async function assemble(text) {
            if (new TextEncoder().encode(text).length > 65536) throw new Error("Pairing message is too large");
            if (text.indexOf("ayqr1:") !== 0) return text;
            var parts = text.split(":"), count = Number(parts[3]), index = Number(parts[2]);
            if (parts.length !== 5 || !/^[a-f0-9]{64}$/.test(parts[1]) || !Number.isInteger(count) || !Number.isInteger(index) || index < 0 || index >= count || count > 110 || parts[4].length > 800) throw new Error("Invalid QR frame");
            var bytes = Uint8Array.from(atob(parts[4]), function (c) { return c.charCodeAt(0); });
            if (!bytes.length || bytes.length > 600) throw new Error("Invalid QR frame");
            if (assembly.completed === parts[1]) return null;
            if (assembly.digest !== parts[1] || Date.now() - assembly.started > 120000) assembly = { digest: parts[1], count: count, parts: new Map(), completed: assembly.completed, started: Date.now() };
            if (assembly.count !== count) throw new Error("QR frame counts do not match");
            assembly.parts.set(index, bytes);
            status.textContent = "Reading code " + assembly.parts.size + " of " + count + " · hold steady.";
            if (assembly.parts.size !== count) return null;
            var size = Array.from(assembly.parts.values()).reduce(function (n, b) { return n + b.length; }, 0);
            if (size > 65536) throw new Error("Pairing message is too large");
            var data = new Uint8Array(size), offset = 0;
            for (var i = 0; i < count; i++) { data.set(assembly.parts.get(i), offset); offset += assembly.parts.get(i).length; }
            var hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data))).map(function (n) { return n.toString(16).padStart(2, "0"); }).join("");
            if (hash !== assembly.digest) throw new Error("QR frames do not match; scan again");
            assembly.completed = hash;
            return new TextDecoder("utf-8", { fatal: true }).decode(data);
        }
        async function receive(text) {
            if (text.indexOf("autoyou://pair/live#message=") === 0) {
                var encoded = text.split("#message=")[1].replace(/-/g, "+").replace(/_/g, "/");
                if (encoded.length > 131072) throw new Error("Pairing message is too large");
                text = new TextDecoder().decode(Uint8Array.from(atob(encoded), function (c) { return c.charCodeAt(0); }));
            }
            var message = await assemble(text);
            if (message === null || message === lastReceived) return;
            if (!invite) throw new Error("The computer is still preparing. Try again.");
            var request = message.charAt(0) === "/" ? { protocol: "autoyou-live-pair/1", kind: "request", invite_id: invite.invite_id, request_id: crypto.randomUUID(), message: message } : JSON.parse(message);
            var reply = await postJson("/api/live-pair", { action: "exchange", request: request, raw_response: message.charAt(0) === "/" });
            sharingSetup = false;
            lastReceived = message;
            lastReply = reply.result.request_id;
            show(reply);
            status.textContent = "Let the new device scan your updated code.";
        }
        async function scan() {
            if (closed || scanning || !stream || video.readyState < 2) return;
            scanning = true;
            try {
                var text = "";
                if (window.BarcodeDetector) {
                    var codes = await new BarcodeDetector({ formats: ["qr_code"] }).detect(video);
                    if (codes.length) text = codes[0].rawValue;
                } else {
                    var canvas = document.createElement("canvas");
                    canvas.width = 960; canvas.height = Math.round(video.videoHeight / video.videoWidth * 960);
                    canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
                    text = (await postJson("/api/live-pair/scan", { image: canvas.toDataURL("image/jpeg", 0.7) })).text;
                }
                if (text) await receive(text);
            } catch (error) { assembly.completed = ""; status.textContent = error.message; }
            finally { scanning = false; }
        }
        async function close() {
            if (closed) return;
            closed = true; clearInterval(interval); clearInterval(timer);
            if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
            dialog.close(); dialog.remove();
            await postJson("/api/live-pair", { action: "cancel" }).catch(function () {});
            invite = null; frames = []; outgoing = "";
        }
        dialog.addEventListener("cancel", function (event) { event.preventDefault(); close(); });
        dialog.addEventListener("click", async function (event) {
            var target = event.target.closest("[data-live]");
            if (!target) return;
            try {
                switch (target.dataset.live) {
                case "close": await close(); break;
                case "setup":
                    if (!invite) throw new Error("The computer is still preparing. Try again.");
                    var setup = await postJson("/api/live-pair", { action: "refresh", invite_id: invite.invite_id });
                    invite = setup.result; sharingSetup = true; show(setup);
                    status.textContent = "Let the new device scan your setup, then scan its request."; break;
                case "paste": await receive(dialog.querySelector("[data-live-paste]").value.trim()); break;
                case "camera":
                    if (stream) { stream.getTracks().forEach(function (track) { track.stop(); }); stream = null; target.textContent = "Start camera"; }
                    else { stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }); video.srcObject = stream; await video.play(); target.textContent = "Stop camera"; }
                    break;
                case "full":
                    var code = dialog.querySelector("[data-live-code]"); code.hidden = !code.hidden; code.style.display = code.hidden ? "none" : "flex"; video.style.width = code.hidden ? "100%" : "50%"; target.textContent = code.hidden ? "Split screen" : "Full camera"; break;
                case "copy": await navigator.clipboard.writeText(outgoing); status.textContent = "Message copied. Share it with the new device."; break;
                case "share":
                    if (!outgoing) throw new Error("Scan a request or share computer setup first.");
                    var url = "autoyou://pair/live#message=" + btoa(unescape(encodeURIComponent(outgoing))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=/g, "");
                    if (navigator.share) await navigator.share({ title: "AutoYou live connect", text: url });
                    else { await navigator.clipboard.writeText(url); status.textContent = "Link copied. Share it with the new device."; }
                    break;
                }
            } catch (error) { assembly.completed = ""; status.textContent = error.message; }
        });
        try {
            var previous = await requestJson("/api/live-pair/status");
            lastReply = previous.result ? previous.result.request_id : "";
            invite = (await postJson("/api/live-pair", { action: "start" })).result;
            if (closed) { await postJson("/api/live-pair", { action: "cancel" }); return; }
            status.textContent = "Scan the new device's request, or share computer setup.";
            interval = setInterval(function () {
                if (frames.length) { var i = Math.floor(Date.now() / 650) % frames.length; image.src = frames[i]; dialog.querySelector("[data-live-counter]").textContent = "Hold steady · code " + (i + 1) + " of " + frames.length; }
                scan();
            }, 650);
            var refreshAt = Date.now();
            timer = setInterval(async function () {
                if (closed || polling || scanning) return;
                polling = true;
                try {
                    if (sharingSetup && Date.now() - refreshAt > 20000) { var refreshed = await postJson("/api/live-pair", { action: "refresh", invite_id: invite.invite_id }); invite = refreshed.result; show(refreshed); refreshAt = Date.now(); }
                    var incoming = await requestJson("/api/live-pair/status");
                    if (incoming.result && incoming.result.request_id !== lastReply) { lastReply = incoming.result.request_id; sharingSetup = false; show(incoming); status.textContent = "Incoming connection · let the new device scan this reply."; }
                } catch (error) { status.textContent = error.message; }
                finally { polling = false; }
            }, 2000);
        } catch (error) { status.textContent = error.message; }
    }

    var NAV = [
        { id: "overview", label: "Overview", icon: "home" },
        { id: "chat", label: "Chat & History", icon: "msg" },
        { id: "live", label: "Live View", icon: "eye" },
        { id: "interact", label: "Interact", icon: "agents" },
        { id: "setup", label: "Setup & Boot", icon: "bolt" },
        { id: "ai", label: "AI & Models", icon: "cpu" },
        { id: "agents", label: "Agents", icon: "agents" },
        { id: "content", label: "My Content", icon: "page" },
        { id: "page", label: "Websites & Browser", icon: "page" },
        { id: "messaging", label: "Messaging", icon: "msg" },
        { id: "video", label: "Video & Calls", icon: "video" },
        { id: "permissions", label: "Permissions", icon: "shield" },
        { id: "speech", label: "Speech", icon: "mic" },
        { id: "connectivity", label: "Connectivity", icon: "wifi" },
        { id: "security", label: "Security", icon: "shield" },
        { id: "guides", label: "Help & Guides", icon: "book" }
    ];

    var ICONS = {
        menu: "M3 6h18M3 12h18M3 18h18",
        close: "M18 6L6 18M6 6l12 12",
        more: "M5 12h.01M12 12h.01M19 12h.01",
        home: "M3 10.5L12 3l9 7.5V21a1 1 0 01-1 1H5a1 1 0 01-1-1V10.5z M9 22V12h6v10",
        eye: "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z M12 15a3 3 0 100-6 3 3 0 000 6z",
        eyeOff: "M3 3l18 18M10.58 10.58A2 2 0 0012 14a2 2 0 001.42-.58M9.88 4.24A10.8 10.8 0 0112 4c6.5 0 10 8 10 8a18.5 18.5 0 01-3.14 4.28M6.61 6.61A18.6 18.6 0 002 12s3.5 8 10 8a10.8 10.8 0 005.39-1.39",
        cpu: "M9 3H5a2 2 0 00-2 2v4m6-6h10a2 2 0 012 2v4M9 3v18m0 0h10a2 2 0 002-2V9M9 21H5a2 2 0 01-2-2V9m0 0h18",
        agents: "M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2M9 7a4 4 0 100 8 4 4 0 000-8zM23 21v-2a4 4 0 00-3-3.87M16 3.13a4 4 0 010 7.75",
        page: "M3 5h18a1 1 0 011 1v12a1 1 0 01-1 1H3a1 1 0 01-1-1V6a1 1 0 011-1zM1 10h22",
        msg: "M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z",
        video: "M23 7l-7 5 7 5V7zM1 5h15v14H1z",
        mic: "M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3zM19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8",
        wifi: "M5 12.55a11 11 0 0114.08 0M1.42 9a16 16 0 0121.16 0M8.53 16.11a6 6 0 016.95 0M12 20h.01",
        shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
        book: "M4 19.5A2.5 2.5 0 016.5 17H20M4 19.5A2.5 2.5 0 004 17V5a2 2 0 012-2h12a2 2 0 012 2v14H6.5A2.5 2.5 0 014 19.5z",
        play: "M5 3l14 9-14 9V3z",
        pause: "M6 4h4v16H6zM14 4h4v16h-4z",
        stop: "M18 18H6V6h12v12z",
        refresh: "M23 4v6h-6M1 20v-6h6M3.51 9a9 9 0 0114.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0020.49 15",
        save: "M19 21H5a2 2 0 01-2-2V5a2 2 0 012-2h11l5 5v11a2 2 0 01-2 2zM17 21v-8H7v8M7 3v5h8",
        plus: "M12 5v14M5 12h14",
        trash: "M3 6h18M8 6V4h8v2M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6",
        external: "M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6M15 3h6v6M10 14L21 3",
        logout: "M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9",
        power: "M18.36 6.64a9 9 0 11-12.73 0M12 2v10",
        cloud: "M18 10h-1.26A8 8 0 103 16.3",
        key: "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 11-7.778 7.778 5.5 5.5 0 017.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4",
        search: "M21 21l-4.35-4.35M17 11A6 6 0 115 11a6 6 0 0112 0z",
        check: "M20 6L9 17l-5-5",
        info: "M12 22a10 10 0 100-20 10 10 0 000 20zM12 16v-4M12 8h.01",
        bolt: "M13 2L3 14h9l-1 8 10-12h-9l1-8z",
        copy: "M8 4H6a2 2 0 00-2 2v14a2 2 0 002 2h12a2 2 0 002-2V8l-4-4H8zM14 4v4h4",
        qr: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM15 15h2v2h-2zM18 14h2v6h-2zM14 18h2v2h-2z",
        minus: "M5 12h14",
        camera: "M23 19a2 2 0 01-2 2H3a2 2 0 01-2-2V8a2 2 0 012-2h4l2-3h6l2 3h4a2 2 0 012 2zM12 17a4 4 0 100-8 4 4 0 000 8z",
        arrowUp: "M12 19V5M5 12l7-7 7 7",
        arrowDown: "M12 5v14M19 12l-7 7-7-7",
        arrowLeft: "M19 12H5M12 19l-7-7 7-7",
        arrowRight: "M5 12h14M12 5l7 7-7 7",
        center: "M12 2a10 10 0 100 20 10 10 0 000-20zm0 6a4 4 0 100 8 4 4 0 000-8z",
        edit: "M12 20h9M16.5 3.5a2.12 2.12 0 013 3L7 19l-4 1 1-4L16.5 3.5z",
        download: "M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3",
        file: "M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8zM14 2v6h6",
        wave: "M2 12h2M6 8v8M10 4v16M14 7v10M18 10v4M22 12h0"
    };

    var root = document.getElementById("autoyou-admin-root");
    // The Assistant website hosts this existing setup panel in its settings.
    // It is still served by the authenticated admin origin and uses the same
    // local-admin checks as the rest of this page.
    var assistantSetupView = new URLSearchParams(window.location.search).get("assistant_setup") === "1";
    var noticeTimer = null;
    var renderState = {
        markup: null,
        passiveQueued: false,
        composing: false,
        pointerDown: false,
        pointerTimer: null
    };

    var interactTimer = null;
    var state = {
        screen: "overview",
        navOpen: false,
        bootstrap: null,
        forms: {},
        notice: null,
        modal: null,
        softwareUpdate: { payload: null, loading: false, checked: false },
        profileImage: { key: "", dataUrl: "", loading: false, checked: false },
        localPair: { payload: null, loading: false, error: "" },
        interact: { payload: null, feeds: [], loading: false, saving: false, revision: 0, error: "" },
        mcpSetup: { generatedToken: "", configDownloaded: false },
        selectedAgentName: "",
        sections: {},
        agentQuery: "",
        agentCategory: "all",
        disclosure: {},
        setup: {
            loading: false,
            payload: null,
            stale: true,
            activeStep: 0,
            linkedScreen: "",
            linkedStep: 0,
            linkedMode: "guided",
            answers: {},
            recipe: null,
            mode: "guided",
            guidedStep: 0,
            applied: false,
            applying: false,
            progress: "",
            applyError: "",
            modelCheckError: ""
        },
        aiLibrary: {
            local: null,
            catalog: null,
            downloads: null,
            behavior: null,
            openclawStatus: null,
            hermesStatus: null,
            piStatus: null,
            customStatus: null,
            details: {},
            detailLoadingKey: "",
            selectedCatalogKey: "",
            pendingSelection: null,
            catalogLoading: false,
            localLoading: false,
            downloadsLoading: false,
            behaviorLoading: false,
            openclawLoading: false,
            hermesLoading: false,
            piLoading: false,
            customLoading: false,
            query: "",
            source: "ollama",
            catalogPage: 1,
            catalogHasMore: false,
            catalogError: ""
        },
        localAi: { status: null, error: "", timer: null },
        pendingActions: {},
        videoFileUpload: {
            fileName: "",
            fileSize: 0,
            status: "idle",
            progress: null,
            serverPath: "",
            error: ""
        },
        instructions: {
            loading: false,
            payload: null,
            mode: "sections",
            selectedVariable: ""
        },
        agentWorkbench: {
            loading: false,
            stale: true,
            payload: null,
            detail: null,
            activeTab: "builder",
            tests: {},
            aiRestartRequired: false,
            aiRestartMessage: ""
        },
        desktopAssets: {
            loading: false,
            payload: null,
            selectedAgent: "",
            formAgent: "",
            error: ""
        },
        operations: {
            loading: false,
            mediaDevicesLoading: false,
            stale: true,
            signalStatus: null,
            signalMessages: null,
            signalDetail: null,
            signalDeviceName: null,
            telegramSenders: null,
            messagingContacts: null,
            telegramUserStatus: null,
            telegramUserMessages: null,
            whatsappStatus: null,
            cloudStatus: null,
            cloudDevices: null,
            datachannel: null,
            playback: null,
            playbackStatus: null,
            webrtcCapabilities: null,
            audioDevices: null,
            cameraDevices: null,
            monitors: null,
            queue: null,
            taskSummary: null,
            errors: {}
        },
        chat: {
            loaded: false,
            loading: false,
            sessions: [],
            viewer: null,
            search: "",
            filter: "all",
            selected: null,
            userId: "",
            sessionId: "",
            messages: [],
            files: [],
            training: [],
            trainingSummary: null,
            trainingLibrary: null,
            view: "thread",
            filesOpen: false,
            renaming: false,
            titleDraft: "",
            pendingTitle: "",
            composer: "",
            attachments: [],
            recording: null,
            turns: [],
            mobileHistoryOpen: false,
            call: {
                phase: "idle",
                status: "Voice pipeline is waiting for a call.",
                readiness: "unknown",
                muted: false,
                sessionId: "",
                pc: null,
                dataChannel: null,
                localStream: null,
                remoteStream: null,
                chunks: {}
            }
        },
        profileMenuOpen: false,
        pageLocalScan: { running: false, discovered: [], checked: false },
        securityPasswordVisible: false,
        speechLibrary: {
            loading: false,
            status: null,
            downloads: null
        },
        jailbreak: {
            loading: false,
            status: null,
            prompt: null
        },
        agentSecurity: {
            loading: false,
            profiles: [],
            lastEnrolment: null,
            verifyError: null,
            enrolmentVerified: false,
            available: true,
            error: null
        },
        guides: {
            selectedId: "",
            byId: {},
            loading: false,
            loadingId: ""
        }
    };

    var liveIntervals = {
        modelJobs: null,
        speechJobs: null,
        pairingModal: null,
        telegramSenders: null,
        chatFollowUps: null
    };

    var liveTimers = {
        totpCode: null
    };

    var bootSweepState = {
        mounted: false,
        running: false,
        timer: null,
        score: 0,
        bestScore: 0,
        startTime: 0,
        rampTick: 0,
        bestLoaded: false,
        highScores: []
    };

    var inFlightGetRequests = Object.create(null);

    async function requestJson(url, options) {
        var isPlainGet = !options || (
            (!options.method || String(options.method).toUpperCase() === "GET") &&
            !options.signal &&
            !options.body &&
            !options.headers &&
            !options.cache &&
            !options.credentials &&
            !options.mode &&
            !options.redirect
        );
        if (isPlainGet && inFlightGetRequests[url]) {
            return inFlightGetRequests[url];
        }
        var promise = (async function () {
            var attempt = 0;
            while (true) {
                var res;
                var text;
                try {
                    res = await fetch(url, options);
                    text = await res.text();
                } catch (fetchError) {
                    if (isPlainGet && attempt < 1 && (!fetchError || fetchError.name !== "AbortError")) {
                        attempt += 1;
                        await new Promise(function (resolve) { setTimeout(resolve, 250); });
                        continue;
                    }
                    throw fetchError;
                }
                var json = null;
                try { json = JSON.parse(text); } catch (e) {}
                if (!res.ok) {
                    var msg = res.statusText;
                    if (json) {
                        msg = json.detail || json.message || json.error || msg;
                    } else if (text) {
                        msg = text;
                    }
                    var error = new Error(msg);
                    error.status = res.status;
                    throw error;
                }
                return json;
            }
        })();
        if (!isPlainGet) {
            return promise;
        }
        inFlightGetRequests[url] = promise;
        try {
            return await promise;
        } finally {
            delete inFlightGetRequests[url];
        }
    }

    async function postJson(url, payload) {
        return requestJson(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
    }

    function isAdminFormControl(element) {
        if (!element || element.nodeType !== 1) {
            return false;
        }
        if (element.isContentEditable) {
            return true;
        }
        var tag = String(element.tagName || "").toLowerCase();
        if (tag === "textarea" || tag === "select") {
            return true;
        }
        if (tag !== "input") {
            return false;
        }
        var type = String(element.getAttribute("type") || "text").toLowerCase();
        return ["button", "file", "hidden", "image", "reset", "submit"].indexOf(type) === -1;
    }

    function activeAdminControl() {
        var element = document.activeElement;
        if (!root || !element || !root.contains(element) || !isAdminFormControl(element)) {
            return null;
        }
        return element;
    }

    function hasActiveAdminControl() {
        // A pressed pointer counts too: a background render between mousedown and
        // mouseup replaces the button under the cursor and the click is lost.
        // Selected text counts as well: a refresh would clear what the reader is copying.
        return renderState.composing || renderState.pointerDown || Boolean(activeAdminControl()) || hasActiveTextSelection();
    }

    function attrSelector(name, value) {
        return "[" + name + "=\"" + String(value || "").replace(/\\/g, "\\\\").replace(/"/g, "\\\"") + "\"]";
    }

    function captureControlSelection(element, snapshot) {
        if (typeof element.selectionStart !== "number" || typeof element.selectionEnd !== "number") {
            return;
        }
        try {
            snapshot.selectionStart = element.selectionStart;
            snapshot.selectionEnd = element.selectionEnd;
            snapshot.selectionDirection = element.selectionDirection || "none";
        } catch (error) {}
    }

    function captureActiveControl() {
        var element = activeAdminControl();
        if (!element) {
            return null;
        }
        syncBoundControl(element);
        var snapshot = {
            screen: state.screen,
            tag: String(element.tagName || "").toLowerCase(),
            type: String(element.getAttribute("type") || "").toLowerCase(),
            bind: element.getAttribute("data-bind") || "",
            virtualBind: element.getAttribute("data-virtual-bind") || "",
            action: element.getAttribute("data-action") || "",
            role: element.getAttribute("data-role") || "",
            id: element.id || "",
            name: element.getAttribute("name") || "",
            value: typeof element.value === "string" ? element.value : "",
            checked: typeof element.checked === "boolean" ? element.checked : null,
            scrollTop: typeof element.scrollTop === "number" ? element.scrollTop : 0,
            scrollLeft: typeof element.scrollLeft === "number" ? element.scrollLeft : 0
        };
        captureControlSelection(element, snapshot);
        return snapshot;
    }

    function controlMatchesSnapshot(element, snapshot) {
        if (!element || !snapshot || !isAdminFormControl(element)) {
            return false;
        }
        var tag = String(element.tagName || "").toLowerCase();
        if (snapshot.tag && tag !== snapshot.tag) {
            return false;
        }
        if (tag === "input") {
            var type = String(element.getAttribute("type") || "").toLowerCase();
            if (snapshot.type && type !== snapshot.type) {
                return false;
            }
        }
        if (snapshot.bind && element.getAttribute("data-bind") !== snapshot.bind) {
            return false;
        }
        if (snapshot.virtualBind && element.getAttribute("data-virtual-bind") !== snapshot.virtualBind) {
            return false;
        }
        if (snapshot.action && element.getAttribute("data-action") !== snapshot.action) {
            return false;
        }
        if (snapshot.role && element.getAttribute("data-role") !== snapshot.role) {
            return false;
        }
        return true;
    }

    function findControlForSnapshot(snapshot) {
        if (!root || !snapshot) {
            return null;
        }
        var selectors = [];
        if (snapshot.bind) {
            selectors.push(attrSelector("data-bind", snapshot.bind));
        }
        if (snapshot.virtualBind) {
            selectors.push(attrSelector("data-virtual-bind", snapshot.virtualBind));
        }
        if (snapshot.id) {
            selectors.push(attrSelector("id", snapshot.id));
        }
        if (snapshot.name) {
            selectors.push(attrSelector("name", snapshot.name));
        }
        if (snapshot.action) {
            selectors.push(attrSelector("data-action", snapshot.action));
        }
        if (snapshot.role) {
            selectors.push(attrSelector("data-role", snapshot.role));
        }
        for (var index = 0; index < selectors.length; index += 1) {
            var matches = root.querySelectorAll(selectors[index]);
            for (var matchIndex = 0; matchIndex < matches.length; matchIndex += 1) {
                if (controlMatchesSnapshot(matches[matchIndex], snapshot)) {
                    return matches[matchIndex];
                }
            }
        }
        return null;
    }

    function restoreActiveControl(snapshot) {
        if (!snapshot || snapshot.screen !== state.screen || !root) {
            return;
        }
        var element = findControlForSnapshot(snapshot);
        if (!element || element.disabled) {
            return;
        }
        var chatDraftChanged = snapshot.role === "chat-input" && state.chat.composer !== snapshot.value;
        if (!chatDraftChanged && typeof element.value === "string" && element.value !== snapshot.value) {
            element.value = snapshot.value;
            syncBoundControl(element);
        }
        if (typeof element.checked === "boolean" && snapshot.checked !== null && element.checked !== snapshot.checked) {
            element.checked = snapshot.checked;
            syncBoundControl(element);
        }
        try {
            element.focus({ preventScroll: true });
        } catch (error) {
            try { element.focus(); } catch (focusError) {}
        }
        if (typeof element.setSelectionRange === "function" && typeof snapshot.selectionStart === "number" && typeof snapshot.selectionEnd === "number") {
            try {
                element.setSelectionRange(snapshot.selectionStart, snapshot.selectionEnd, snapshot.selectionDirection || "none");
            } catch (error) {}
        }
        if (typeof element.scrollTop === "number") {
            element.scrollTop = snapshot.scrollTop || 0;
        }
        if (typeof element.scrollLeft === "number") {
            element.scrollLeft = snapshot.scrollLeft || 0;
        }
    }

    // Every applied render rebuilds the page, which would drop keyboard focus to
    // the page body. Keep it on the tab, button, link or disclosure that had it.
    function captureActiveTab() {
        var element = document.activeElement;
        if (!root || !element || !root.contains(element) || isAdminFormControl(element)) {
            return null;
        }
        var shell = root.firstElementChild;
        var snapshot = { screen: (shell && shell.getAttribute("data-screen")) || state.screen, action: element.getAttribute("data-action") || "", href: "", disclosure: "", index: 0 };
        if (!snapshot.action && element.tagName === "A") snapshot.href = element.getAttribute("href") || "";
        if (!snapshot.action && element.tagName === "SUMMARY" && element.parentElement) snapshot.disclosure = element.parentElement.getAttribute("data-disclosure") || "";
        var selector = focusTargetSelector(snapshot);
        if (!selector) return null;
        snapshot.index = Math.max(0, Array.prototype.indexOf.call(root.querySelectorAll(selector), element));
        return snapshot;
    }

    function focusTargetSelector(snapshot) {
        if (snapshot.action) return attrSelector("data-action", snapshot.action);
        if (snapshot.href) return "a" + attrSelector("href", snapshot.href);
        if (snapshot.disclosure) return "details" + attrSelector("data-disclosure", snapshot.disclosure) + " > summary";
        return "";
    }

    function restoreActiveTab(snapshot) {
        if (!snapshot || snapshot.screen !== state.screen || !root) {
            return;
        }
        var current = document.activeElement;
        if (current && current !== document.body && root.contains(current)) {
            return;
        }
        var matches = root.querySelectorAll(focusTargetSelector(snapshot));
        var element = matches[snapshot.index] || matches[0];
        if (!element || element.disabled) {
            return;
        }
        try {
            element.focus({ preventScroll: true });
        } catch (error) {}
    }

    // Inner scroll boxes are rebuilt with the page and would jump back to their
    // top. Images and videos also start at zero height until they load, which
    // shortens the page for a moment and pulls the reader up. Remember where
    // everything was, hold the page height until media settles, and put it back.
    var KEEP_SCROLL_SELECTOR = ".ayu-nav, .ayu-route-list, .ayu-guide-toc, .ayu-chat-history-list, .ayu-chat-transcript, .ayu-chat-files-body, pre, [data-keep-scroll]";
    var scrollHoldTimer = null;

    function keepScrollKeys() {
        var counts = {};
        return Array.from(root.querySelectorAll(KEEP_SCROLL_SELECTOR)).map(function (element) {
            var panel = element.closest("[data-panel-title]");
            var base = (element.getAttribute("data-keep-scroll") || element.className || element.tagName) + "|" + (panel ? panel.getAttribute("data-panel-title") : "");
            counts[base] = (counts[base] || 0) + 1;
            return { key: base + "|" + counts[base], element: element };
        });
    }

    function captureScrollState() {
        if (!root || !root.firstElementChild) return null;
        var page = document.scrollingElement || document.documentElement;
        var boxes = {};
        keepScrollKeys().forEach(function (entry) {
            if (entry.element.scrollTop || entry.element.scrollLeft) boxes[entry.key] = [entry.element.scrollTop, entry.element.scrollLeft];
        });
        // The screen on display, not state.screen: a navigation has already changed that.
        return { screen: root.firstElementChild.getAttribute("data-screen") || "", top: page ? page.scrollTop : 0, left: page ? page.scrollLeft : 0, height: root.offsetHeight, boxes: boxes };
    }

    function releaseScrollHold() {
        if (scrollHoldTimer) { window.clearTimeout(scrollHoldTimer); scrollHoldTimer = null; }
        if (root) root.style.minHeight = "";
    }

    function restoreScrollState(snapshot) {
        if (!snapshot || snapshot.screen !== state.screen || !root) return;
        if (snapshot.top > 0 && snapshot.height) {
            root.style.minHeight = snapshot.height + "px";
            var pending = Array.from(root.querySelectorAll("img, video")).filter(function (media) {
                return media.tagName === "IMG" ? !media.complete : media.readyState < 1;
            });
            var settle = function () {
                pending = pending.filter(function (media) { return media.tagName === "IMG" ? !media.complete : media.readyState < 1; });
                if (!pending.length) releaseScrollHold();
            };
            pending.forEach(function (media) {
                media.addEventListener(media.tagName === "IMG" ? "load" : "loadedmetadata", settle, { once: true });
                media.addEventListener("error", settle, { once: true });
            });
            if (scrollHoldTimer) window.clearTimeout(scrollHoldTimer);
            scrollHoldTimer = window.setTimeout(releaseScrollHold, pending.length ? 1500 : 0);
        }
        var page = document.scrollingElement || document.documentElement;
        if (page && (Math.abs(page.scrollTop - snapshot.top) > 1 || Math.abs(page.scrollLeft - snapshot.left) > 1)) {
            page.scrollTop = snapshot.top;
            page.scrollLeft = snapshot.left;
        }
        keepScrollKeys().forEach(function (entry) {
            var saved = snapshot.boxes[entry.key];
            if (!saved) return;
            entry.element.scrollTop = saved[0];
            entry.element.scrollLeft = saved[1];
        });
    }

    function hasActiveTextSelection() {
        var selection = window.getSelection ? window.getSelection() : null;
        return Boolean(selection && !selection.isCollapsed && selection.rangeCount && root && root.contains(selection.anchorNode));
    }

    function flushPassiveRender() {
        if (!renderState.passiveQueued || hasActiveAdminControl()) {
            return;
        }
        renderApp({ passive: true, force: true });
    }

    function flushPassiveRenderSoon() {
        window.setTimeout(flushPassiveRender, 0);
    }

    function adminAssetUrl(url) {
        var value = String(url || "").trim();
        if (value.indexOf("/assets/") === 0) {
            return value.slice(1);
        }
        return value;
    }

    function adminProfileImageKey(userID, url) {
        return userID && /^\/?assets\/admin\/profile-image(?:\?|$)/.test(url)
            ? JSON.stringify([String(userID), String(url)]) : "";
    }

    function adminProfileImageUrl(userID, url) {
        var key = adminProfileImageKey(userID, url);
        return /^\/?assets\/admin\/profile-image(?:\?|$)/.test(url)
            ? (key && state.profileImage.key === key ? state.profileImage.dataUrl : "") : adminAssetUrl(url);
    }

    async function syncAdminProfileImage() {
        var admin = getByPath(state.bootstrap, "admin", {});
        var userID = String(admin.avatar_user_id || admin.server_id || "");
        var url = String(admin.avatar_url || "");
        var key = adminProfileImageKey(userID, url);
        if (state.profileImage.key !== key) {
            state.profileImage = { key: key, dataUrl: "", loading: false, checked: false };
        }
        var photo = state.profileImage;
        if (!key || photo.loading || photo.checked) return;
        photo.loading = true;
        try {
            // JSON follows the same authenticated fetch/proxy path as bootstrap.
            // Keep private photo bytes in memory, scoped to this server and version.
            var payload = await requestJson("/api/admin/profile-image", { cache: "no-store" });
            var currentAdmin = getByPath(state.bootstrap, "admin", {});
            if (state.profileImage !== photo || adminProfileImageKey(
                String(currentAdmin.avatar_user_id || currentAdmin.server_id || ""), String(currentAdmin.avatar_url || "")) !== key) return;
            var data = String(payload.data_base64 || "");
            var mime = String(payload.mime_type || "").toLowerCase();
            var responseUrl = String(payload.avatar_url || "");
            if (payload.has_photo && String(payload.profile_user_id || "") === userID &&
                adminProfileImageKey(userID, responseUrl) && /^image\/(png|jpeg|gif|webp)$/.test(mime) &&
                data.length > 0 && data.length <= 4 * Math.ceil(2 * 1024 * 1024 / 3) &&
                data.length % 4 === 0 && /^[A-Za-z0-9+/]*={0,2}$/.test(data)) {
                currentAdmin.avatar_url = responseUrl;
                photo.key = adminProfileImageKey(userID, responseUrl);
                photo.dataUrl = "data:" + mime + ";base64," + data;
            }
        } catch (error) {
            // Keep the initials on connection/authentication errors. Refresh retries.
        } finally {
            photo.loading = false;
            photo.checked = true;
            if (state.profileImage === photo && photo.dataUrl) renderApp({ passive: true });
        }
    }

    function dataUrlToBlob(dataUrl) {
        var parts = String(dataUrl || "").split(",");
        var header = parts[0] || "";
        var payload = parts[1] || "";
        var mimeMatch = header.match(/^data:([^;]+);base64$/i);
        var mime = mimeMatch ? mimeMatch[1] : "application/octet-stream";
        var binary = window.atob(payload);
        var bytes = new Uint8Array(binary.length);
        for (var index = 0; index < binary.length; index += 1) {
            bytes[index] = binary.charCodeAt(index);
        }
        return new Blob([bytes], { type: mime });
    }

    function canvasToBlob(canvas, type, quality) {
        return new Promise(function (resolve, reject) {
            if (!canvas) {
                reject(new Error("Avatar canvas could not be created."));
                return;
            }
            if (canvas.toBlob) {
                canvas.toBlob(function (blob) {
                    if (blob) {
                        resolve(blob);
                        return;
                    }
                    try {
                        resolve(dataUrlToBlob(canvas.toDataURL(type, quality)));
                    } catch (error) {
                        reject(error);
                    }
                }, type, quality);
                return;
            }
            try {
                resolve(dataUrlToBlob(canvas.toDataURL(type, quality)));
            } catch (error) {
                reject(error);
            }
        });
    }

    function loadImageFromFile(file) {
        return new Promise(function (resolve, reject) {
            var objectUrl = URL.createObjectURL(file);
            var image = new Image();
            image.onload = function () {
                URL.revokeObjectURL(objectUrl);
                resolve(image);
            };
            image.onerror = function () {
                URL.revokeObjectURL(objectUrl);
                reject(new Error("Selected file could not be opened as an image."));
            };
            image.src = objectUrl;
        });
    }

    function avatarBlobExtension(type) {
        var normalizedType = String(type || "").toLowerCase();
        if (normalizedType === "image/png") {
            return "png";
        }
        if (normalizedType === "image/webp") {
            return "webp";
        }
        return "jpg";
    }

    function drawSquareAvatarCanvas(image, size) {
        var canvas = document.createElement("canvas");
        var context = canvas.getContext("2d");
        var width = Number(image.naturalWidth || image.width || size) || size;
        var height = Number(image.naturalHeight || image.height || size) || size;
        var sourceSize = Math.max(1, Math.min(width, height));
        var sourceX = Math.max(0, Math.floor((width - sourceSize) / 2));
        var sourceY = Math.max(0, Math.floor((height - sourceSize) / 2));
        canvas.width = size;
        canvas.height = size;
        if (!context) {
            throw new Error("Avatar image processing is unavailable in this browser.");
        }
        context.fillStyle = "#10192b";
        context.fillRect(0, 0, size, size);
        context.imageSmoothingEnabled = true;
        context.imageSmoothingQuality = "high";
        context.drawImage(image, sourceX, sourceY, sourceSize, sourceSize, 0, 0, size, size);
        return canvas;
    }

    async function optimizeProfileImage(file) {
        if (!file) {
            throw new Error("Choose an image file first.");
        }
        var isGif = String(file.type || "").toLowerCase() === "image/gif" || /\.gif$/i.test(file.name || "");
        if (String(file.type || "").indexOf("image/") !== 0 && !isGif) {
            throw new Error("Profile image must be an image file.");
        }
        if (isGif) {
            if (file.size > 2 * 1024 * 1024) {
                throw new Error("Animated profile images must be smaller than 2 MB.");
            }
            return { blob: file, filename: file.name || "profile-avatar.gif" };
        }
        var image = await loadImageFromFile(file);
        var attempts = [
            { size: 96, type: "image/webp", quality: 0.78 },
            { size: 80, type: "image/webp", quality: 0.72 },
            { size: 96, type: "image/jpeg", quality: 0.72 },
            { size: 72, type: "image/jpeg", quality: 0.64 }
        ];
        var best = null;
        for (var index = 0; index < attempts.length; index += 1) {
            var attempt = attempts[index];
            var blob = await canvasToBlob(drawSquareAvatarCanvas(image, attempt.size), attempt.type, attempt.quality);
            if (!blob || !blob.size) {
                continue;
            }
            var normalizedType = String(blob.type || attempt.type || "image/jpeg");
            var candidate = {
                blob: blob,
                filename: "profile-avatar." + avatarBlobExtension(normalizedType)
            };
            if (!best || blob.size < best.blob.size) {
                best = candidate;
            }
            if (blob.size <= 18 * 1024) {
                return candidate;
            }
        }
        if (!best) {
            throw new Error("Profile image could not be optimized.");
        }
        return best;
    }

    async function uploadProfileImage(file) {
        var optimized = await optimizeProfileImage(file);
        var form = new FormData();
        form.append("image", optimized.blob, optimized.filename);
        var response = await requestJson("/api/admin/profile-image", {
            method: "POST",
            body: form
        });
        applyBootstrap(response.bootstrap ? response.bootstrap : response);
        state.profileMenuOpen = false;
        setNotice("success", "Profile image updated.");
        return response;
    }

    async function openProfileCropper(file) {
        if (!file) return;
        if (String(file.type || "").indexOf("image/") !== 0 && !/\.(jpe?g|png|webp|gif|bmp|avif)$/i.test(file.name || "")) {
            setNotice("error", "Please select an image file.");
            return;
        }
        try {
            var img = await loadImageFromFile(file);
            var naturalW = Number(img.naturalWidth || img.width || 300) || 300;
            var naturalH = Number(img.naturalHeight || img.height || 300) || 300;
            var cropSize = 240;
            var baseScale = Math.max(cropSize / naturalW, cropSize / naturalH);
            state.profileCropper = {
                file: file,
                image: img,
                naturalWidth: naturalW,
                naturalHeight: naturalH,
                cropSize: cropSize,
                viewportSize: 320,
                baseScale: baseScale,
                zoom: 1.0,
                minZoom: 0.5,
                maxZoom: 5.0,
                offsetX: 0,
                offsetY: 0,
                isDragging: false,
                dragStartX: 0,
                dragStartY: 0,
                startOffsetX: 0,
                startOffsetY: 0,
                saving: false
            };
            state.profileMenuOpen = false;
            renderApp();
        } catch (err) {
            setNotice("error", err.message || "Failed to load image.");
        }
    }

    function renderProfileCropperModal() {
        var c = state.profileCropper;
        if (!c) return "";
        var zoomPct = Math.round(c.zoom * 100) + "%";
        var saveLabel = c.saving ? "Saving..." : "Save Profile Picture";
        var saveTopLabel = c.saving ? "Saving..." : "Save";
        var saveDisabled = c.saving ? " disabled aria-busy=\"true\"" : "";

        return "<div class=\"ayu-modal\" role=\"presentation\">" +
            "<button type=\"button\" class=\"ayu-modal-dismiss\" data-action=\"cropper-cancel\" aria-label=\"Cancel\"></button>" +
            "<div class=\"ayu-modal-card ayu-cropper-card\" role=\"dialog\" aria-modal=\"true\" aria-label=\"Edit Profile Picture\">" +
                "<div class=\"ayu-modal-head\">" +
                    "<div>" +
                        "<h2>Edit Profile Picture</h2>" +
                        "<p>Drag to reposition, zoom in/out, and center to crop your circular profile photo.</p>" +
                    "</div>" +
                    "<div class=\"ayu-inline-actions ayu-cropper-head-actions\">" +
                        "<button type=\"button\" class=\"ayu-btn ayu-btn-primary ayu-btn-sm\" data-action=\"cropper-save\"" + saveDisabled + ">" +
                            (c.saving ? "<span class=\"ayu-btn-spinner\"></span>" : icon("check")) +
                            "<span>" + escapeHtml(saveTopLabel) + "</span>" +
                        "</button>" +
                        button("Close", "cropper-cancel", "secondary", "close", "sm") +
                    "</div>" +
                "</div>" +
                "<div class=\"ayu-cropper-body\">" +
                    "<div class=\"ayu-cropper-workspace\">" +
                        "<div class=\"ayu-cropper-canvas-wrap\">" +
                            "<canvas class=\"ayu-cropper-canvas\" width=\"" + c.viewportSize + "\" height=\"" + c.viewportSize + "\"></canvas>" +
                            "<div class=\"ayu-cropper-guide-hint\">Drag to reposition &bull; Scroll to zoom</div>" +
                        "</div>" +
                        "<div class=\"ayu-cropper-side\">" +
                            "<div class=\"ayu-cropper-preview-card\">" +
                                "<div class=\"ayu-hint\">Live Preview</div>" +
                                "<div class=\"ayu-cropper-preview-avatar\">" +
                                    "<canvas class=\"ayu-cropper-preview-canvas\" width=\"80\" height=\"80\"></canvas>" +
                                "</div>" +
                            "</div>" +
                            "<div class=\"ayu-cropper-nudge-pad\">" +
                                "<div class=\"ayu-hint\">Nudge</div>" +
                                "<div class=\"ayu-cropper-dpad\">" +
                                    button("", "cropper-nudge-up", "secondary", "arrowUp", "sm", "title=\"Move Up\" aria-label=\"Move Up\"") +
                                    "<div class=\"ayu-cropper-dpad-row\">" +
                                        button("", "cropper-nudge-left", "secondary", "arrowLeft", "sm", "title=\"Move Left\" aria-label=\"Move Left\"") +
                                        button("Center", "cropper-center", "ghost", "center", "sm", "title=\"Reset Center\" aria-label=\"Reset Center\"") +
                                        button("", "cropper-nudge-right", "secondary", "arrowRight", "sm", "title=\"Move Right\" aria-label=\"Move Right\"") +
                                    "</div>" +
                                    button("", "cropper-nudge-down", "secondary", "arrowDown", "sm", "title=\"Move Down\" aria-label=\"Move Down\"") +
                                "</div>" +
                            "</div>" +
                        "</div>" +
                    "</div>" +
                    "<div class=\"ayu-cropper-toolbar\">" +
                        "<div class=\"ayu-cropper-zoom-controls\">" +
                            button("", "cropper-zoom-out", "secondary", "minus", "sm", "title=\"Zoom Out\" aria-label=\"Zoom Out\"") +
                            "<input type=\"range\" class=\"ayu-cropper-zoom-slider\" min=\"0.5\" max=\"5.0\" step=\"0.05\" value=\"" + c.zoom + "\" data-action=\"cropper-zoom-slider\" aria-label=\"Zoom\">" +
                            button("", "cropper-zoom-in", "secondary", "plus", "sm", "title=\"Zoom In\" aria-label=\"Zoom In\"") +
                            "<span class=\"ayu-cropper-zoom-badge\">" + zoomPct + "</span>" +
                            button("Fit", "cropper-reset", "ghost", "refresh", "sm", "title=\"Fit / Reset\" aria-label=\"Fit / Reset\"") +
                        "</div>" +
                    "</div>" +
                "</div>" +
                "<div class=\"ayu-cropper-footer\">" +
                    button("Choose another file", "cropper-choose-other", "ghost", "plus", "sm") +
                    "<div class=\"ayu-inline-actions\">" +
                        button("Cancel", "cropper-cancel", "secondary", "close", "sm") +
                        "<button type=\"button\" class=\"ayu-btn ayu-btn-primary ayu-btn-sm\" data-action=\"cropper-save\"" + saveDisabled + ">" +
                            (c.saving ? "<span class=\"ayu-btn-spinner\"></span>" : icon("check")) +
                            "<span>" + escapeHtml(saveLabel) + "</span>" +
                        "</button>" +
                    "</div>" +
                "</div>" +
            "</div>" +
        "</div>";
    }

    function drawCropperCanvas() {
        var c = state.profileCropper;
        if (!c || !c.image) return;
        var rootEl = root || document;
        var canvas = rootEl.querySelector(".ayu-cropper-canvas");
        var previewCanvas = rootEl.querySelector(".ayu-cropper-preview-canvas");
        if (!canvas) return;

        var ctx = canvas.getContext("2d");
        if (!ctx) return;

        var W = c.viewportSize;
        var H = c.viewportSize;
        var R = c.cropSize / 2;
        var cx = W / 2;
        var cy = H / 2;

        var scale = c.baseScale * c.zoom;
        var drawW = c.naturalWidth * scale;
        var drawH = c.naturalHeight * scale;
        var drawX = cx + c.offsetX - drawW / 2;
        var drawY = cy + c.offsetY - drawH / 2;

        ctx.clearRect(0, 0, W, H);
        ctx.fillStyle = "#090d16";
        ctx.fillRect(0, 0, W, H);

        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(c.image, drawX, drawY, drawW, drawH);

        ctx.save();
        ctx.fillStyle = "rgba(7, 11, 20, 0.72)";
        ctx.beginPath();
        ctx.rect(0, 0, W, H);
        ctx.arc(cx, cy, R, 0, Math.PI * 2, true);
        ctx.fill();

        ctx.beginPath();
        ctx.arc(cx, cy, R, 0, Math.PI * 2);
        ctx.strokeStyle = "rgba(255, 255, 255, 0.9)";
        ctx.lineWidth = 2.5;
        ctx.setLineDash([6, 6]);
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(cx - 8, cy);
        ctx.lineTo(cx + 8, cy);
        ctx.moveTo(cx, cy - 8);
        ctx.lineTo(cx, cy + 8);
        ctx.strokeStyle = "rgba(255, 255, 255, 0.4)";
        ctx.lineWidth = 1.5;
        ctx.setLineDash([]);
        ctx.stroke();
        ctx.restore();

        if (previewCanvas) {
            var pctx = previewCanvas.getContext("2d");
            if (pctx) {
                var pSize = previewCanvas.width;
                pctx.clearRect(0, 0, pSize, pSize);
                pctx.save();
                pctx.fillStyle = "#10192b";
                pctx.fillRect(0, 0, pSize, pSize);
                pctx.beginPath();
                pctx.arc(pSize / 2, pSize / 2, pSize / 2, 0, Math.PI * 2);
                pctx.clip();

                var pScale = pSize / (2 * R);
                pctx.imageSmoothingEnabled = true;
                pctx.imageSmoothingQuality = "high";
                pctx.drawImage(
                    c.image,
                    (drawX - (cx - R)) * pScale,
                    (drawY - (cy - R)) * pScale,
                    drawW * pScale,
                    drawH * pScale
                );
                pctx.restore();
            }
        }
    }

    function updateCropperZoomUi() {
        var c = state.profileCropper;
        if (!c) return;
        var rootEl = root || document;
        var slider = rootEl.querySelector(".ayu-cropper-zoom-slider");
        if (slider) slider.value = String(c.zoom);
        var badge = rootEl.querySelector(".ayu-cropper-zoom-badge");
        if (badge) badge.textContent = Math.round(c.zoom * 100) + "%";
    }

    function syncCropper() {
        var c = state.profileCropper;
        if (!c) return;
        var rootEl = root || document;
        var canvas = rootEl.querySelector(".ayu-cropper-canvas");
        if (!canvas) return;

        drawCropperCanvas();

        if (canvas._cropperBound) return;
        canvas._cropperBound = true;

        canvas.addEventListener("pointerdown", function (event) {
            if (!state.profileCropper) return;
            var cropper = state.profileCropper;
            try { canvas.setPointerCapture(event.pointerId); } catch (e) {}
            cropper.isDragging = true;
            cropper.dragStartX = event.clientX;
            cropper.dragStartY = event.clientY;
            cropper.startOffsetX = cropper.offsetX;
            cropper.startOffsetY = cropper.offsetY;
            canvas.style.cursor = "grabbing";
        });

        canvas.addEventListener("pointermove", function (event) {
            if (!state.profileCropper) return;
            var cropper = state.profileCropper;
            if (!cropper.isDragging) return;
            var dx = event.clientX - cropper.dragStartX;
            var dy = event.clientY - cropper.dragStartY;
            cropper.offsetX = cropper.startOffsetX + dx;
            cropper.offsetY = cropper.startOffsetY + dy;
            drawCropperCanvas();
        });

        var stopDrag = function (event) {
            if (!state.profileCropper) return;
            var cropper = state.profileCropper;
            cropper.isDragging = false;
            canvas.style.cursor = "grab";
            try { canvas.releasePointerCapture(event.pointerId); } catch (e) {}
        };
        canvas.addEventListener("pointerup", stopDrag);
        canvas.addEventListener("pointercancel", stopDrag);

        canvas.addEventListener("wheel", function (event) {
            if (!state.profileCropper) return;
            event.preventDefault();
            var cropper = state.profileCropper;
            var factor = event.deltaY < 0 ? 1.08 : 0.92;
            cropper.zoom = Math.max(cropper.minZoom, Math.min(cropper.maxZoom, cropper.zoom * factor));
            updateCropperZoomUi();
            drawCropperCanvas();
        }, { passive: false });
    }

    async function saveCroppedProfileImage() {
        var c = state.profileCropper;
        if (!c || c.saving) return;
        c.saving = true;
        renderApp();

        try {
            var scale = c.baseScale * c.zoom;
            var R = c.cropSize / 2;
            var cx = c.viewportSize / 2;
            var cy = c.viewportSize / 2;

            var drawW = c.naturalWidth * scale;
            var drawH = c.naturalHeight * scale;
            var drawX = cx + c.offsetX - drawW / 2;
            var drawY = cy + c.offsetY - drawH / 2;

            var srcX = ((cx - R) - drawX) / scale;
            var srcY = ((cy - R) - drawY) / scale;
            var srcSize = (2 * R) / scale;

            var targetSize = 256;
            var outCanvas = document.createElement("canvas");
            outCanvas.width = targetSize;
            outCanvas.height = targetSize;
            var outCtx = outCanvas.getContext("2d");
            if (!outCtx) throw new Error("Canvas context unavailable.");

            outCtx.fillStyle = "#10192b";
            outCtx.fillRect(0, 0, targetSize, targetSize);
            outCtx.imageSmoothingEnabled = true;
            outCtx.imageSmoothingQuality = "high";
            outCtx.drawImage(c.image, srcX, srcY, srcSize, srcSize, 0, 0, targetSize, targetSize);

            var formats = [
                { type: "image/webp", quality: 0.84 },
                { type: "image/webp", quality: 0.74 },
                { type: "image/jpeg", quality: 0.78 },
                { type: "image/jpeg", quality: 0.65 }
            ];
            var bestBlob = null;
            for (var i = 0; i < formats.length; i++) {
                var blob = await canvasToBlob(outCanvas, formats[i].type, formats[i].quality);
                if (blob && blob.size) {
                    if (!bestBlob || blob.size < bestBlob.size) {
                        bestBlob = blob;
                    }
                    if (blob.size <= 56 * 1024) {
                        bestBlob = blob;
                        break;
                    }
                }
            }
            if (!bestBlob) throw new Error("Failed to encode cropped profile image.");

            var ext = avatarBlobExtension(bestBlob.type);
            var form = new FormData();
            form.append("image", bestBlob, "profile-avatar." + ext);

            var response = await requestJson("/api/admin/profile-image", {
                method: "POST",
                body: form
            });

            state.profileCropper = null;
            applyBootstrap(response.bootstrap ? response.bootstrap : response);
            setNotice("success", "Profile picture updated successfully.");
        } catch (err) {
            if (c) c.saving = false;
            renderApp();
            setNotice("error", err.message || "Failed to save profile picture.");
        }
    }

    function uploadVideoFileWithProgress(form, onProgress) {
        return new Promise(function (resolve, reject) {
            var xhr = new XMLHttpRequest();
            xhr.open("POST", "/api/webrtc/video-file/upload", true);
            xhr.upload.onprogress = function (event) {
                if (!event.lengthComputable || typeof onProgress !== "function") {
                    return;
                }
                onProgress(Math.max(0, Math.min(100, (event.loaded / event.total) * 100)));
            };
            xhr.onload = function () {
                var text = xhr.responseText || "";
                var json = null;
                try { json = text ? JSON.parse(text) : null; } catch (e) {}
                if (xhr.status >= 200 && xhr.status < 300) {
                    resolve(json || {});
                    return;
                }
                var msg = xhr.statusText || "Upload failed";
                if (json) {
                    msg = json.detail || json.message || json.error || msg;
                } else if (text) {
                    msg = text;
                }
                reject(new Error(msg));
            };
            xhr.onerror = function () {
                reject(new Error("Video upload failed before the server responded."));
            };
            xhr.onabort = function () {
                reject(new Error("Video upload was cancelled."));
            };
            xhr.send(form);
        });
    }

    async function uploadVideoFile(file) {
        if (!file) {
            throw new Error("Choose a video file first.");
        }
        var type = String(file.type || "").toLowerCase();
        if (type && type.indexOf("video/") !== 0 && type !== "application/octet-stream") {
            throw new Error("Selected file must be a video file.");
        }
        var uploadName = file.name || "video-file";
        var uploadSize = Number(file.size || 0);
        state.videoFileUpload = {
            fileName: uploadName,
            fileSize: uploadSize,
            status: "uploading",
            progress: 0,
            serverPath: "",
            error: ""
        };
        renderApp();
        var form = new FormData();
        form.append("video", file, uploadName || "video-file.mp4");
        try {
            var response = await uploadVideoFileWithProgress(form, function (progress) {
                state.videoFileUpload = Object.assign({}, state.videoFileUpload, {
                    status: "uploading",
                    progress: progress,
                    error: ""
                });
                renderApp();
            });
            setByPath(state.forms, "videoCall.outbound_source", "video_file");
            setByPath(state.forms, "videoCall.outbound_video_file", true);
            setByPath(state.forms, "videoCall.video_file.path", response.file_path || "");
            state.videoFileUpload = Object.assign({}, state.videoFileUpload, {
                status: "uploaded",
                progress: 100,
                serverPath: response.file_path || "",
                error: ""
            });
            renderApp();
            await patchConfig({ video_call: videoCallFormPayload() }, "Video file uploaded.");
            await ensureOperationsData(true);
            return response;
        } catch (error) {
            state.videoFileUpload = Object.assign({}, state.videoFileUpload, {
                status: "failed",
                error: error.message || String(error)
            });
            renderApp();
            throw error;
        }
    }

    function escapeHtml(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/\"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    async function copyText(value) {
        var text = String(value == null ? "" : value);
        if (navigator.clipboard && navigator.clipboard.writeText) {
            try {
                await navigator.clipboard.writeText(text);
                return;
            } catch (error) {
                if (!document.queryCommandSupported || !document.queryCommandSupported("copy")) {
                    throw error;
                }
            }
        }
        var textarea = document.createElement("textarea");
        textarea.value = text;
        textarea.setAttribute("readonly", "");
        textarea.style.position = "fixed";
        textarea.style.left = "-9999px";
        textarea.style.top = "0";
        document.body.appendChild(textarea);
        textarea.focus();
        textarea.select();
        try {
            if (!document.execCommand || !document.execCommand("copy")) {
                throw new Error("Clipboard access is unavailable in this browser.");
            }
        } finally {
            document.body.removeChild(textarea);
        }
    }

    function generateMcpSecret(prefix) {
        if (!window.crypto || typeof window.crypto.getRandomValues !== "function" || typeof window.btoa !== "function") {
            throw new Error("Secure token generation is unavailable. Open the admin page on localhost or HTTPS and try again.");
        }
        var browserHost = String(window.location && window.location.hostname || "").toLowerCase();
        var localAdmin = browserHost === "localhost" || browserHost === "127.0.0.1" || browserHost === "::1" || browserHost === "[::1]";
        if (!window.isSecureContext && !localAdmin) {
            throw new Error("Open the admin page on localhost or HTTPS before generating a token. This protects the token while it is saved.");
        }
        var bytes = new Uint8Array(32);
        window.crypto.getRandomValues(bytes);
        var binary = "";
        for (var index = 0; index < bytes.length; index += 1) {
            binary += String.fromCharCode(bytes[index]);
        }
        var encoded = window.btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
        return String(prefix || "") + encoded;
    }

    function mcpAdapterEnvText() {
        var token = String(getByPath(state.mcpSetup, "generatedToken", "") || "");
        if (!token) {
            throw new Error("Generate and save a server token before downloading the adapter config.");
        }

        var mcpStatus = getByPath(state.bootstrap, "status.mcp", {});
        var serverEndpoint = new URL(String(getByPath(mcpStatus, "server_endpoint", defaultMcpEndpoint())));
        var adapterUrl = new URL(String(getByPath(mcpStatus, "adapter_url", "http://127.0.0.1:8071")));
        var isLoopback = function (hostname) {
            var host = String(hostname || "").toLowerCase();
            return host === "127.0.0.1" || host === "localhost" || host === "::1" || host === "[::1]";
        };
        if (!isLoopback(serverEndpoint.hostname) || !isLoopback(adapterUrl.hostname)) {
            throw new Error("The private adapter config requires the AutoYou server and MCP adapter to use loopback addresses.");
        }
        if (!/^https?:$/.test(serverEndpoint.protocol) || !/^https?:$/.test(adapterUrl.protocol)) {
            throw new Error("The server and adapter addresses must use HTTP or HTTPS.");
        }

        var port = adapterUrl.port || (adapterUrl.protocol === "https:" ? "443" : "80");
        return [
            "# AutoYou MCP private adapter settings. Keep this file private.",
            "AUTOYOU_MCP_AUTH_MODE=none",
            "AUTOYOU_MCP_ENV=private",
            "AUTOYOU_MCP_HOST=127.0.0.1",
            "AUTOYOU_MCP_PORT=" + port,
            "AUTOYOU_MCP_BACKEND_MODE=full",
            "AUTOYOU_MCP_FULL_BASE_URL=" + serverEndpoint.origin,
            "AUTOYOU_MCP_FULL_API_TOKEN=" + token,
            ""
        ].join("\r\n");
    }

    function downloadMcpAdapterConfig() {
        var contents = mcpAdapterEnvText();
        var blob = new Blob([contents], { type: "text/plain;charset=utf-8" });
        var objectUrl = URL.createObjectURL(blob);
        var anchor = document.createElement("a");
        anchor.href = objectUrl;
        anchor.download = "autoyou-mcp.env";
        anchor.style.display = "none";
        document.body.appendChild(anchor);
        anchor.click();
        document.body.removeChild(anchor);
        window.setTimeout(function () { URL.revokeObjectURL(objectUrl); }, 1000);
        state.mcpSetup.configDownloaded = true;
    }

    function applyTheme(theme) {
        document.documentElement.setAttribute('data-theme', theme || 'light');
    }

    function icon(name) {
        var path = ICONS[name] || "";
        return "<svg class=\"ayu-nav-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"" + path + "\"></path></svg>";
    }

    function badge(label, tone) {
        return "<span class=\"ayu-badge ayu-badge-" + escapeHtml(tone || "gray") + "\">" + escapeHtml(label) + "</span>";
    }

    function yesNo(value) {
        return value ? "Yes" : "No";
    }

    function formatByteSize(bytes) {
        var value = Math.max(0, Number(bytes) || 0);
        var units = ["B", "KB", "MB", "GB", "TB"];
        var unitIndex = 0;
        while (value >= 1024 && unitIndex < units.length - 1) {
            value = value / 1024;
            unitIndex += 1;
        }
        var rounded = unitIndex === 0 ? String(Math.round(value)) : String(Math.round(value * 10) / 10);
        return rounded + " " + units[unitIndex];
    }

    function isActionPending(action) {
        return Boolean(action && state.pendingActions && state.pendingActions[action]);
    }

    function isImmediateAction(action) {
        if (action && (/^(setup-guided-step:|setup-permission:|setup-mode:|settings-section:|agent-category:)/.test(action))) return true;
        return !action || action.indexOf("nav:") === 0 || action.indexOf("interact-video") === 0 || action === "toggle-nav" || action === "close-nav" || action === "modal-copy" || action === "profile-image-select" || action === "cropper-choose-other" || action === "video-file-select" || action === "chat-file-select" || action.indexOf("setup-step:") === 0 || action.indexOf("setup-profile:") === 0 || action.indexOf("setup-answer:") === 0 || action === "setup-prev" || action === "setup-next" || action.indexOf("setup-open-screen:") === 0 || action === "setup-return" || action === "security-generate-password" || action === "security-toggle-password" || action === "security-copy-password" || action.indexOf("instructions-section:") === 0 || action.indexOf("instructions-mode:") === 0 || action.indexOf("agent-workbench-tab:") === 0 || action.indexOf("live-target-client:") === 0 || action.indexOf("live-target-session:") === 0 || action.indexOf("select-tts-provider:") === 0 || action === "telegram-approve-selected" || action === "boot-sweep-start" || action === "boot-sweep-stop" || action.indexOf("guide-open:") === 0 || action === "close-modal";
    }

    async function withPendingAction(action, callback) {
        if (!action) {
            return callback();
        }
        state.pendingActions[action] = Number(state.pendingActions[action] || 0) + 1;
        renderApp();
        try {
            return await callback();
        } finally {
            var current = Math.max(0, Number(state.pendingActions[action] || 0) - 1);
            state.pendingActions[action] = current;
            if (!current) {
                delete state.pendingActions[action];
            }
            renderApp();
        }
    }

    function button(label, action, variant, iconName, size, extraAttrs) {
        var pending = isActionPending(action);
        var iconMarkup = pending
            ? "<span class=\"ayu-btn-spinner\" aria-hidden=\"true\"></span>"
            : (iconName ? icon(iconName) : "");
        return "<button class=\"ayu-btn ayu-btn-" + escapeHtml(variant || "secondary") + (size ? " ayu-btn-" + escapeHtml(size) : "") + (pending ? " is-loading" : "") + "\" type=\"button\" data-action=\"" + escapeHtml(action) + "\"" + (pending ? " disabled aria-busy=\"true\"" : "") + (extraAttrs ? " " + extraAttrs : "") + ">" + iconMarkup + "<span>" + escapeHtml(label) + "</span></button>";
    }

    function iconButton(action, label, iconName, extraClass, extraAttrs) {
        return "<button class=\"ayu-icon-btn" + (extraClass ? " " + escapeHtml(extraClass) : "") + "\" type=\"button\" data-action=\"" + escapeHtml(action) + "\" aria-label=\"" + escapeHtml(label) + "\" title=\"" + escapeHtml(label) + "\"" + (extraAttrs ? " " + extraAttrs : "") + ">" + icon(iconName) + "</button>";
    }

    function panel(title, subtitle, body, actions) {
        return "<section class=\"ayu-panel\" data-panel-title=\"" + escapeHtml(title) + "\"><div class=\"ayu-panel-head\"><div><h2>" + escapeHtml(title) + "</h2>" + (subtitle ? "<p>" + escapeHtml(subtitle) + "</p>" : "") + "</div>" + (actions ? "<div class=\"ayu-inline-actions\">" + actions + "</div>" : "") + "</div><div class=\"ayu-panel-body\">" + body + "</div></section>";
    }

    function disclosure(id, title, copy, body) {
        return "<details class=\"ayu-disclosure\" data-disclosure=\"" + escapeHtml(id) + "\"" + (state.disclosure[id] ? " open" : "") + "><summary><span><strong>" + escapeHtml(title) + "</strong>" + (copy ? "<small>" + escapeHtml(copy) + "</small>" : "") + "</span>" + icon("arrowDown") + "</summary><div class=\"ayu-disclosure-body\">" + body + "</div></details>";
    }

    // Each menu owns its settings. Section navigation keeps specialist controls
    // available without forcing users through the entire page on every visit.
    var SETTINGS_SECTIONS = {
        ai: [["responses", "Responses", /provider|runtime/i], ["models", "Models", /model|download/i], ["behavior", "Behavior & memory", /behavior|memory/i]],
        agents: [["library", "Agent library", /installed|available/i], ["studio", "Agent Studio", /studio/i], ["build", "Build & instructions", /prompt|create|draft|builder/i], ["desktop", "Desktop apps", /desktop/i]],
        page: [["websites", "Websites", /website|apps|bookmark|page/i], ["browser", "Browser", /browser|forward/i], ["access", "Access", /security|access|proxy/i]],
        messaging: [["contacts", "Contacts & access", /contact/i], ["telegram", "Telegram Bot", /telegram(?! user)/i], ["partners", "Linked accounts", /telegram user|signal|whatsapp|cloud/i], ["tools", "Operator tools", /mcp|webhook|send|queue/i]],
        permissions: [["capture", "Audio & video", /audio|video|capture/i], ["desktop", "Remote Desktop", /remote desktop/i], ["data", "Data & memory", /chat|memory|developer|storage/i], ["access", "Browser access", /browser|website/i], ["assistant", "Assistant mode", /assistant|wake word/i]],
        video: [["calls", "Calls & playback", /call|playback|background/i], ["sources", "Sharing sources", /source|camera|desktop|layout|device/i], ["recording", "Recording", /record|storage/i], ["connection", "Connection", /webrtc|ice|connection/i]],
        speech: [["voice", "Voice", /provider|tts|speech|voice/i], ["models", "Models", /model|download|recognition|stt/i]],
        connectivity: [["local", "This computer & LAN", /local|home|access|unlock|webrtc|network/i], ["remote", "Remote access", /cloud|public|tunnel|remote/i], ["routes", "Routes & delivery", /route|queue|task|website|bluetooth/i]],
        security: [["baseline", "Password & security", /password|security|credential|unlock/i], ["pairing", "Pairing & 2FA", /pair|authenticator|totp|qr/i], ["advanced", "Advanced", /agent|override|prompt|encrypt/i]],
        guides: [["guides", "Guides", /guide|help/i], ["utilities", "Utilities", /sweep|game|score/i]]
    };

    var SETTINGS_PANEL_AREAS = {
        "AutoYou AI": "responses", "Memory & history": "behavior",
        "Websites & Browser settings": "access", "Browser forwarding": "browser", "Browser routes": "routes",
        "Connected client control": "tools", "Send through Telegram Bot": "tools", "Send to Saved Messages": "tools", "Send through Signal": "tools", "Send through WhatsApp": "tools",
        "Computer audio and video devices": "sources", "Playback and input sources": "calls", "Display and capture quality": "sources", "Recording folders & format": "recording", "Current audio mix": "calls",
        "Where recordings and chat history are saved": "data", "Current permission status": "capture",
        "Automatic Configuration Setup": "pairing", "Documentation": "guides", "Runtime snapshot": "utilities"
    };

    function settingsSectionFor(title, groups) {
        var exact = SETTINGS_PANEL_AREAS[title];
        if (exact && groups.some(function (group) { return group[0] === exact; })) return exact;
        // Specific ownership wins over broad words such as "model" or "call".
        for (var index = groups.length - 1; index >= 0; index -= 1) {
            if (groups[index][2].test(title)) return groups[index][0];
        }
        return groups[0][0];
    }

    function organizeSettingsSections() {
        var groups = SETTINGS_SECTIONS[state.screen];
        if (!groups) return;
        var screen = root.querySelector(".ayu-screen");
        if (!screen) return;
        var panels = Array.from(screen.querySelectorAll(".ayu-panel[data-panel-title]")).filter(function (element) {
            return !element.parentElement.closest(".ayu-panel, .ayu-disclosure");
        });
        var available = groups.filter(function (group) {
            return panels.some(function (element) { return settingsSectionFor(element.getAttribute("data-panel-title"), groups) === group[0]; });
        });
        if (available.length < 2) return;
        var selected = state.sections[state.screen] || available[0][0];
        if (!available.some(function (group) { return group[0] === selected; })) selected = available[0][0];
        state.sections[state.screen] = selected;
        var nav = document.createElement("nav");
        nav.className = "ayu-section-nav";
        nav.setAttribute("aria-label", currentTitle() + " sections");
        nav.innerHTML = available.map(function (group) {
            return "<button type=\"button\" class=\"ayu-tab" + (selected === group[0] ? " active" : "") + "\" data-action=\"settings-section:" + group[0] + "\" aria-current=\"" + (selected === group[0] ? "page" : "false") + "\">" + escapeHtml(group[1]) + "</button>";
        }).join("");
        var hero = screen.querySelector(".ayu-hero");
        if (hero) hero.insertAdjacentElement("afterend", nav);
        panels.forEach(function (element) { element.hidden = settingsSectionFor(element.getAttribute("data-panel-title"), groups) !== selected; });
        if (state.screen === "connectivity" && selected === "routes") {
            var routesPanel = panels.find(function (element) { return element.getAttribute("data-panel-title") === "Browser routes"; });
            if (routesPanel) {
                var routesBlock = routesPanel.parentElement === screen ? routesPanel : routesPanel.parentElement;
                screen.insertBefore(routesBlock, nav.nextSibling);
            }
        }
        screen.querySelectorAll(".ayu-grid-2, .ayu-grid-3, .ayu-grid-4, .ayu-scroll-target").forEach(function (element) {
            if (element.closest(".ayu-panel")) return;
            var children = Array.from(element.children);
            element.classList.toggle("ayu-grid-single", children.filter(function (child) {
                return !child.hidden && child.textContent.trim();
            }).length === 1);
            element.hidden = children.length > 0 && children.every(function (child) {
                return child.hidden || !child.textContent.trim();
            });
        });
    }

    function findOption(options, optionId, fallbackId) {
        var normalizedId = String(optionId || "").trim().toLowerCase();
        var fallback = String(fallbackId || "").trim().toLowerCase();
        return (options || []).find(function (option) {
            return option.id === normalizedId;
        }) || (options || []).find(function (option) {
            return option.id === fallback;
        }) || null;
    }

    function renderChoiceCards(options, activeId, actionPrefix) {
        return "<div class=\"ayu-choice-grid\">" + (options || []).map(function (option) {
            var isActive = option.id === activeId;
            return "<button type=\"button\" class=\"ayu-choice-card" + (isActive ? " active" : "") + "\" data-action=\"" + escapeHtml(actionPrefix + ":" + option.id) + "\"><div class=\"ayu-choice-card-top\"><div><div class=\"ayu-choice-card-eyebrow\">" + escapeHtml(option.eyebrow || "") + "</div><div class=\"ayu-choice-card-title\">" + escapeHtml(option.label) + "</div></div>" + badge(option.badgeLabel || "Available", option.badgeTone || "gray") + "</div><p class=\"ayu-choice-card-copy\">" + escapeHtml(option.description || "") + "</p></button>";
        }).join("") + "</div>";
    }

    function aiCatalogItems() {
        return getByPath(state.aiLibrary, "catalog.items", getByPath(state.aiLibrary, "catalog.models", getByPath(state.aiLibrary, "catalog.results", [])));
    }

    function aiCatalogItemIdentifier(item) {
        return item.reference || item.name || item.model || item.id || item.slug || item.repo_id || "model";
    }

    function aiCatalogItemTitle(item) {
        var ref = aiCatalogItemIdentifier(item);
        return item.title || item.name || item.model || item.id || item.slug || item.repo_id || ref;
    }

    function renderCatalogInlineDetail(source, detail) {
        if (!detail) {
            return "";
        }
        if (source === "ollama") {
            var variants = Array.isArray(detail.variants) ? detail.variants : [];
            var variantMarkup = variants.length ? variants.map(function (variant) {
                var variantReference = String(variant.name || variant.reference || "");
                var variantAttrs = "data-source=\"ollama\" data-reference=\"" + escapeHtml(variantReference) + "\" data-model=\"" + escapeHtml(variantReference) + "\" data-title=\"" + escapeHtml(variant.display_name || variantReference) + "\" data-installed=\"" + (variant.installed ? "1" : "0") + "\"";
                var badges = [
                    badge(variant.is_cloud ? "Cloud" : "Local", variant.is_cloud ? "amber" : "blue"),
                    variant.installed ? badge("Installed", "green") : ""
                ].join(" ");
                var meta = [variant.size, variant.context, variant.input_type].filter(Boolean).join(" | ");
                return "<div class=\"ayu-variant-card\"><div class=\"ayu-variant-head\"><div><strong>" + escapeHtml(variant.display_name || variantReference) + "</strong>" + (meta ? "<small>" + escapeHtml(meta) + "</small>" : "") + "</div><div class=\"ayu-inline-actions\">" + badges + "</div></div>" + (variant.is_cloud ? "<div class=\"ayu-note ayu-note-amber\">Runs remotely through Ollama Cloud after <code>ollama signin</code>.</div>" : "") + "<div class=\"ayu-inline-actions\">" + button(variant.installed ? "Use model" : "Download and use", "ai-detail-select:" + modelKey(variantReference), variant.installed ? "primary" : "secondary", variant.installed ? "save" : "plus", "sm", variantAttrs) + button(variant.is_cloud ? "Pull cloud reference" : "Download", "ai-detail-download:" + modelKey(variantReference), "ghost", "plus", "sm", variantAttrs) + "</div></div>";
            }).join("") : "<div class=\"ayu-empty\">No tags were reported for this model.</div>";
            return (detail.url ? "<div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(detail.url) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open on Ollama</span></a></div>" : "") + "<div class=\"ayu-variant-list\">" + variantMarkup + "</div>";
        }
        var files = Array.isArray(detail.gguf_files) ? detail.gguf_files : [];
        var fileMarkup = files.length ? files.map(function (file) {
            var ollamaReference = String(file.ollama_reference || "");
            var fileAttrs = "data-source=\"huggingface\" data-reference=\"" + escapeHtml(ollamaReference) + "\" data-model=\"" + escapeHtml(ollamaReference) + "\" data-title=\"" + escapeHtml(ollamaReference || file.filename || file.quantization || detail.id) + "\" data-repo-id=\"" + escapeHtml(detail.id || "") + "\" data-quantization=\"" + escapeHtml(file.quantization || "") + "\" data-installed=\"" + (file.installed ? "1" : "0") + "\"";
            var meta = [file.size_human, file.filename].filter(Boolean).join(" | ");
            return "<div class=\"ayu-variant-card\"><div class=\"ayu-variant-head\"><div><strong>" + escapeHtml(file.quantization || file.filename || ollamaReference) + "</strong>" + (meta ? "<small>" + escapeHtml(meta) + "</small>" : "") + "</div><div class=\"ayu-inline-actions\">" + badge("GGUF", "blue") + (file.installed ? badge("Installed", "green") : "") + "</div></div><div class=\"ayu-inline-actions\">" + button(file.installed ? "Use reference" : "Download and use", "ai-detail-select:" + modelKey(ollamaReference), file.installed ? "primary" : "secondary", file.installed ? "save" : "plus", "sm", fileAttrs) + button("Download via Ollama", "ai-detail-download:" + modelKey(ollamaReference), "ghost", "plus", "sm", fileAttrs) + "</div></div>";
        }).join("") : "<div class=\"ayu-empty\">No GGUF files were found in this repository.</div>";
        return (detail.url ? "<div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(detail.url) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open on Hugging Face</span></a></div>" : "") + "<div class=\"ayu-variant-list\">" + fileMarkup + "</div>";
    }

    function renderAiCatalogMarkup() {
        var catalogItems = aiCatalogItems();
        var listMarkup = "";
        if (state.aiLibrary.catalogLoading && (!Array.isArray(catalogItems) || !catalogItems.length)) {
            listMarkup = "<div class=\"ayu-empty\">Loading model catalog...</div>";
        } else if (Array.isArray(catalogItems) && catalogItems.length) {
            listMarkup = "<div class=\"ayu-list\">" + catalogItems.map(function (item) {
                var ref = aiCatalogItemIdentifier(item);
                var title = aiCatalogItemTitle(item);
                var detailKey = catalogDetailKey(state.aiLibrary.source, ref);
                var isExpanded = state.aiLibrary.selectedCatalogKey === detailKey;
                var detailLoading = state.aiLibrary.detailLoadingKey === detailKey;
                var detailPayload = getByPath(state.aiLibrary, "details." + detailKey, null);
                var details = [
                    item.summary || item.description || "",
                    Array.isArray(item.capabilities) && item.capabilities.length ? ("Capabilities: " + item.capabilities.join(", ")) : "",
                    Array.isArray(item.sizes) && item.sizes.length ? ("Sizes: " + item.sizes.join(", ")) : "",
                    item.pull_count ? ("Pulls: " + item.pull_count) : "",
                    item.updated ? ("Updated: " + item.updated) : ""
                ].filter(Boolean);
                return "<div class=\"ayu-catalog-entry\"><div class=\"ayu-list-row\"><button type=\"button\" class=\"ayu-card-trigger\" data-action=\"ai-catalog-detail:" + escapeHtml(modelKey(ref)) + "\" data-source=\"" + escapeHtml(state.aiLibrary.source) + "\" data-reference=\"" + escapeHtml(ref) + "\" data-title=\"" + escapeHtml(title) + "\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(title) + "</strong><p>" + escapeHtml(shortText(details.join(" | "), 240)) + "</p><small class=\"ayu-code\">" + escapeHtml(ref) + "</small></div></button><div class=\"ayu-inline-actions\">" + button(isExpanded ? "Hide variants" : "View variants", "ai-catalog-detail:" + modelKey(ref), isExpanded ? "ghost" : "secondary", isExpanded ? "close" : "search", "sm", "data-source=\"" + escapeHtml(state.aiLibrary.source) + "\" data-reference=\"" + escapeHtml(ref) + "\" data-title=\"" + escapeHtml(title) + "\"") + (item.url ? ("<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(item.url) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Details</span></a>") : "") + "</div></div>" + (isExpanded ? "<div class=\"ayu-catalog-detail\">" + (detailLoading ? "<div class=\"ayu-empty\">Loading variants for " + escapeHtml(title) + "...</div>" : renderCatalogInlineDetail(state.aiLibrary.source, detailPayload)) + "</div>" : "") + "</div>";
            }).join("") + "</div>";
        } else {
            listMarkup = "<div class=\"ayu-empty\">No catalog results yet. Search the Ollama or Hugging Face catalog to browse models.</div>";
        }
        if (state.aiLibrary.catalogError) {
            listMarkup = "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(state.aiLibrary.catalogError) + "</div>" + listMarkup;
        }
        if (state.aiLibrary.catalogHasMore) {
            listMarkup += "<div class=\"ayu-inline-actions\">" + button(state.aiLibrary.catalogLoading ? "Loading more..." : "Load more", "ai-load-more", "secondary", "refresh", "sm", state.aiLibrary.catalogLoading ? "disabled" : "") + "</div>";
        }
        return listMarkup;
    }

    function renderAiProviderSettingsBody() {
        var provider = activeAiProvider();
        var providerOption = findOption(AI_PROVIDER_OPTIONS, provider, "ollama") || AI_PROVIDER_OPTIONS[0];
        var providerFields = [];
        var availableProviders = AI_PROVIDER_OPTIONS.filter(function (option) {
            return option.id !== "apple_intelligence" || provider === option.id || getByPath(state.bootstrap, "status.apple_intelligence.supported", false);
        });
        if (provider === "apple_intelligence") {
            providerFields.push("<div class=\"ayu-note\">" + escapeHtml(getByPath(state.bootstrap, "status.apple_intelligence.detail", "Apple Intelligence is unavailable on this computer.")) + " Text generation runs on your Mac. Tools you request may connect to their own services.</div>");
        }
        if (isOllamaProvider(provider)) {
            var nativeOllama = provider === "ollama_gateway";
            providerFields.push(checkbox("aiProvider.ollama_enabled", "Enable local Ollama runtime", "Disable only if you intentionally do not want the local Ollama process available."));
            providerFields.push(field("Ollama API base", input("aiProvider.ollama_api_base", { placeholder: "http://localhost:11434" }), "Point this at the local Ollama server that hosts your downloaded models."));
            providerFields.push(field("Primary Ollama model", input("aiProvider.ollama_model", { placeholder: "llama3.2:3b" }), nativeOllama ? "This model is sent directly to Ollama's native chat API." : "This becomes the default local model for the AutoYou runtime."));
        } else if (provider === "google") {
            providerFields.push(field("Gemini model", input("aiProvider.google_model", { placeholder: "gemini-2.5-flash" }), "AutoYou uses the official Google API path while keeping its own agents active."));
            providerFields.push(field("Google API key", input("aiProvider.google_api_key", { placeholder: "Leave blank to keep saved key", type: "password" }), "Only enter a value when rotating or adding the saved key."));
        } else if (provider === "openrouter") {
            var openrouterKeyConfigured = getByPath(state.bootstrap, "status.openrouter.api_key_configured", false);
            providerFields.push(field("OpenRouter model ID", input("aiProvider.openrouter_model", { placeholder: "provider/model" }), "Enter a model ID from OpenRouter that supports tool calling. AutoYou uses this model for its root agent and installed specialists."));
            providerFields.push(field("OpenRouter API key", input("aiProvider.openrouter_api_key", { placeholder: openrouterKeyConfigured ? "Leave blank to keep saved key" : "Enter your OpenRouter API key", type: "password" }), openrouterKeyConfigured ? "A key is configured. Leave blank to keep it, or enter a replacement." : "Required to use OpenRouter. The key is saved on this server and is never returned to the browser."));
            providerFields.push("<div class=\"ayu-note\">AutoYou manages agent routing, tools, and conversation state. Model requests go to OpenRouter. <a href=\"https://openrouter.ai/models?supported_parameters=tools\" target=\"_blank\" rel=\"noopener noreferrer\">Find models with tool support</a> or <a href=\"https://openrouter.ai/settings/keys\" target=\"_blank\" rel=\"noopener noreferrer\">manage OpenRouter API keys</a>.</div>");
        } else if (provider === "litellm") {
            providerFields.push(field("Provider/model string", input("aiProvider.litellm_model", { placeholder: "anthropic/claude-sonnet-4-5" }), "Examples: anthropic/..., openai/..., mistral/..."));
            providerFields.push(field("API base override", input("aiProvider.litellm_api_base", { placeholder: "Optional custom LiteLLM endpoint" }), "Leave empty for the provider's standard API base."));
            providerFields.push(field("API key", input("aiProvider.litellm_api_key", { placeholder: "Leave blank to keep saved key", type: "password" }), "Stored locally; leave empty to preserve the current secret."));
        } else if (provider === "openclaw") {
            providerFields.push(field("Gateway port", input("aiProvider.openclaw_port", { type: "number" }), "Local port for the OpenClaw gateway."));
            providerFields.push(field("Gateway token", input("aiProvider.openclaw_token", { placeholder: "Leave blank to keep saved token", type: "password" }), "Bearer token used for the OpenClaw gateway when required."));
            providerFields.push(field("OpenClaw model", input("aiProvider.openclaw_model", { placeholder: "openclaw/default" }), "Active model or route selected inside the OpenClaw gateway."));
        } else if (provider === "hermes") {
            providerFields.push(field("Gateway port", input("aiProvider.hermes_port", { type: "number" }), "Local port for the Hermes Agent gateway."));
            providerFields.push(field("Gateway token", input("aiProvider.hermes_token", { placeholder: "Leave blank to keep saved token", type: "password" }), "Bearer token used for the Hermes gateway when required."));
            providerFields.push(field("Hermes model", input("aiProvider.hermes_model", { placeholder: "hermes-agent" }), "Active model or route selected inside the Hermes gateway."));
        } else if (provider === "odysseus") {
            providerFields.push(field("Odysseus API base", input("aiProvider.odysseus_api_base", { placeholder: "http://127.0.0.1:7000" }), "The external Odysseus companion service endpoint."));
            providerFields.push(field("Odysseus model", input("aiProvider.odysseus_model", { placeholder: "Leave blank for Odysseus default" }), "Choose a registered Odysseus endpoint model, or leave blank for its first enabled model."));
            providerFields.push(field("Odysseus chat token", input("aiProvider.odysseus_token", { placeholder: "Leave blank to keep saved token", type: "password" }), "Use an Odysseus chat-scoped token. It stays in protected AutoYou configuration."));
        } else if (provider === "pi") {
            providerFields.push(field("Pi port", input("aiProvider.pi_port", { type: "number" }), "Port for the Pi gateway service (default: 8650). Official Pi agent: https://pi.dev"));
            providerFields.push(field("Pi installation directory", input("aiProvider.pi_path", { placeholder: "~/Projects/Pi (auto-detected if blank)" }), "Path to the local Pi coding agent installation (CLI fallback). Auto-detected if left empty."));
            providerFields.push(field("Pi model", input("aiProvider.pi_model", { placeholder: "Use Pi profile default" }), "Use default or pi-agent to keep Pi's profile model. A concrete model name or provider/model overrides it."));
            providerFields.push(field("Pi gateway token", input("aiProvider.pi_token", { placeholder: "Leave blank if unauthenticated", type: "password" }), "Bearer token for Pi gateway when enabled."));
        } else if (provider === "custom") {
            providerFields.push(field("Custom API Base URL", input("aiProvider.custom_api_base", { placeholder: "http://127.0.0.1:8000" }), "External application or model endpoint. AutoYou routes audio, video, chat, and control commands here."));
            providerFields.push(field("Custom model / agent name", input("aiProvider.custom_model", { placeholder: "custom" }), "Model identifier or routing alias sent in multi-channel payloads."));
            providerFields.push(field("Custom API token / key", input("aiProvider.custom_token", { placeholder: "Bearer token or API key", type: "password" }), "Authorization token sent to your custom endpoint."));
            providerFields.push(field("Payload format", select("aiProvider.custom_format", [
                { value: "openai", label: "OpenAI-compatible (/v1/chat/completions)" },
                { value: "generic", label: "Generic JSON multi-channel" }
            ], getByPath(state.forms, "aiProvider.custom_format", "openai")), "Format of payloads dispatched to the Custom API endpoint."));
        }

        var codingMarkup = "<div class=\"ayu-soft-divider\"></div><h3>Coding Agent and Pi</h3><div class=\"ayu-grid-2\">" +
            field("Coding backend", select("aiProvider.coding_backend", [{ value: "auto", label: "Auto - prefer installed Pi" }, { value: "pi", label: "Pi required" }, { value: "builtin", label: "Built-in AutoYou" }]), "Auto selects Pi when its local CLI and Node.js are available. Failed Pi turns are never replayed automatically.") +
            field("Pi turn timeout (seconds)", input("aiProvider.pi_timeout_seconds", { type: "number", min: 0 }), "0 allows the task to run until completion or Stop. A positive value sets a deadline.") +
            (provider === "pi" ? "" : field("Pi installation directory", input("aiProvider.pi_path", { placeholder: "Auto-detect installed Pi" })) + field("Pi model", input("aiProvider.pi_model", { placeholder: "Inherit current Ollama model" }), "Leave blank, default or pi-agent to share AutoYou's current Ollama model. A concrete model name or provider/model overrides it.")) +
            "</div><div class=\"ayu-note\">Coding Agent and the optional Pi sub-agent share these settings and AutoYou workspace tools. Install Coding Agent from Agents to use automatic routing. Pi keeps the conversation in AutoYou and runs without a separate Pi session file.</div>";
        var bridgeInstalled = getByPath(state.bootstrap, "agents.agent_overview", []).some(function (agent) { return agent.agent_name === "openclaw_agent" && agent.installed; });
        var bridgeMarkup = provider === "openclaw" || bridgeInstalled
            ? "<div class=\"ayu-soft-divider\"></div><div><h3 style=\"margin:0 0 10px;font-size:15px;\">Optional OpenClaw sub-agent bridge</h3><div class=\"ayu-grid-2\">" + field("Bridge port", input("aiProvider.openclaw_agent_port", { type: "number" }), "The local OpenClaw instance used by the installed bridge, independently of your main AI provider.") + field("Bridge model", input("aiProvider.openclaw_agent_model", { placeholder: "openclaw/default" }), "Use openclaw:main for the main agent and its workspace, or openclaw/default for the gateway's default agent.") + field("Bridge token", input("aiProvider.openclaw_agent_token", { placeholder: "Leave blank to keep saved token", type: "password" })) + "</div></div>"
            : "";

        var compatibilityNote = aiProviderUsesGateway(provider)
            ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(provider === "ollama_gateway"
                ? "Native Ollama gateway mode sends chat directly to the saved Ollama endpoint. AutoYou AI and Agent Studio do not run for these replies."
                : (provider === "odysseus"
                    ? "Odysseus gateway mode uses Odysseus's authenticated companion sessions directly. AutoYou AI and Agent Studio do not run for these replies."
                    : (provider === "hermes"
                        ? "Hermes provider mode is gateway-first. Hermes-backed sessions follow the Hermes runtime, so use Ollama, Gemini, or Other AI Providers when you want installed AutoYou agents to remain the primary runtime surface."
                        : (provider === "pi"
                            ? "Pi Coding Agent (pi.dev) operates as the primary autonomous coding and agent runtime. AutoYou provides full communication channels (voice, video, chat, and control datachannels)."
                            : (provider === "custom"
                                ? "Custom API mode turns AutoYou into the communication bridge. Audio, video snapshots, chat, and datachannel control commands are relayed to and from your external application."
                                : "OpenClaw provider mode is gateway-first. OpenClaw-backed sessions follow the OpenClaw conversation flow, so use Ollama, Gemini, or Other AI Providers when you want installed AutoYou agents to remain the primary runtime surface."))))) + "</div>"
            : "<div class=\"ayu-note ayu-note-green\">This provider keeps AutoYou's own agent runtime and installed agents active as the main orchestration layer.</div>";

        var gatewayStatus = provider === "pi"
            ? state.aiLibrary.piStatus
            : (provider === "custom"
                ? state.aiLibrary.customStatus
                : (provider === "hermes"
                    ? state.aiLibrary.hermesStatus
                    : (provider === "odysseus"
                        ? state.aiLibrary.odysseusStatus
                        : (provider === "ollama_gateway"
                            ? state.aiLibrary.ollamaStatus
                            : state.aiLibrary.openclawStatus))));
        var gatewayLoading = provider === "pi"
            ? state.aiLibrary.piLoading
            : (provider === "custom"
                ? state.aiLibrary.customLoading
                : (provider === "hermes"
                    ? state.aiLibrary.hermesLoading
                    : (provider === "odysseus"
                        ? state.aiLibrary.odysseusLoading
                        : (provider === "ollama_gateway"
                            ? state.aiLibrary.ollamaLoading
                            : state.aiLibrary.openclawLoading))));
        var gatewayName = provider === "pi"
            ? "Pi Coding Agent (pi.dev)"
            : (provider === "custom"
                ? "Custom API"
                : (provider === "hermes"
                    ? "Hermes"
                    : (provider === "odysseus"
                        ? "Odysseus"
                        : (provider === "ollama_gateway"
                            ? "Ollama"
                            : "OpenClaw"))));
        var gatewayEndpoint = provider === "pi"
            ? String(getByPath(state.forms, "aiProvider.pi_port", 8650))
            : (provider === "custom"
                ? String(getByPath(state.forms, "aiProvider.custom_api_base", "http://127.0.0.1:8000"))
                : (provider === "hermes"
                    ? String(getByPath(state.forms, "aiProvider.hermes_port", 8642))
                    : (provider === "odysseus"
                        ? String(getByPath(gatewayStatus, "api_base", getByPath(state.forms, "aiProvider.odysseus_api_base", "http://127.0.0.1:7000")))
                        : (provider === "ollama_gateway"
                            ? String(getByPath(gatewayStatus, "api_base", getByPath(state.forms, "aiProvider.ollama_api_base", "http://127.0.0.1:11434")))
                            : String(getByPath(state.forms, "aiProvider.openclaw_port", 18789))))));
        var gatewayStatusMarkup = aiProviderUsesGateway(provider)
            ? (gatewayLoading
                ? "<div class=\"ayu-empty\">Checking " + escapeHtml(gatewayName) + " gateway status...</div>"
                : renderStatusRows([
                    { label: "Gateway ready", value: (getByPath(gatewayStatus, "running", getByPath(gatewayStatus, "available", false))) ? "Yes" : "No" },
                    { label: provider === "ollama_gateway" || provider === "odysseus" || provider === "custom" ? "Gateway endpoint" : "Gateway port", value: gatewayEndpoint },
                    { label: "Reported models", value: Array.isArray(getByPath(gatewayStatus, "models", [])) && getByPath(gatewayStatus, "models", []).length ? getByPath(gatewayStatus, "models", []).join(", ") : getByPath(gatewayStatus, "error", "No model list reported") }
                ]))
            : "";

        return renderChoiceCards(availableProviders, provider, "select-ai-provider") + compatibilityNote + "<div class=\"ayu-note\"><strong>Selected path:</strong> " + escapeHtml(providerOption.label) + ". " + escapeHtml(providerOption.description) + "</div><div class=\"ayu-grid-2\">" + providerFields.join("") + "</div>" + gatewayStatusMarkup + codingMarkup + bridgeMarkup + "<div class=\"ayu-inline-actions\">" + button("Save provider settings", "save-ai-provider", "primary", "save") + button("Refresh runtime data", "ai-refresh", "secondary", "refresh") + "</div>";
    }

    function renderModelBehaviorBody() {
        var provider = activeAiProvider();
        if (provider === "odysseus") {
            return "<div class=\"ayu-note ayu-note-amber\">Odysseus owns model behavior for this gateway mode. Configure its endpoint, model, and token in the selected provider settings.</div>";
        }
        var behaviorModes = getByPath(state.aiLibrary, "behavior.modes", {});
        var behaviorOptions = Object.keys(behaviorModes).map(function (mode) {
            return { value: mode, label: getByPath(behaviorModes, mode + ".label", prettyLabel(mode)) };
        });
        var currentMode = getByPath(state.forms, "modelBehavior.mode", getByPath(state.aiLibrary, "behavior.mode", "accurate"));
        var presetParams = getByPath(state.aiLibrary, "behavior.modes." + currentMode + ".params", getByPath(state.aiLibrary, "behavior.preset_params", {}));
        var resolvedParams = getByPath(state.aiLibrary, "behavior.resolved_params", {});
        var overrideRows = ["temperature", "top_p", "top_k", "repeat_penalty", "num_ctx"].map(function (fieldName) {
            var customValue = getByPath(state.forms, "modelBehavior." + fieldName, "");
            var presetValue = getByPath(presetParams, fieldName, "");
            var resolvedValue = getByPath(resolvedParams, fieldName, "");
            return {
                label: prettyLabel(fieldName),
                value: hasValue(customValue) ? String(customValue) : "Preset",
                help: "Preset: " + (hasValue(presetValue) ? String(presetValue) : "none") + " | Resolved: " + (hasValue(resolvedValue) ? String(resolvedValue) : "automatic")
            };
        });
        var thinkingCapability = getByPath(state.aiLibrary, "behavior.thinking_capability", {});
        var thinkingSupported = getByPath(thinkingCapability, "supports_thinking", null) === true;
        var thinkingCapabilityAvailable = getByPath(thinkingCapability, "available", false) === true;
        var thinkingLevels = getByPath(thinkingCapability, "thinking_levels", []);
        var thinkingFamily = String(getByPath(thinkingCapability, "family", "") || "").toLowerCase();
        var thinkingIsGptOss = thinkingFamily.indexOf("gptoss") !== -1 || String(getByPath(thinkingCapability, "name", "")).toLowerCase().indexOf("gpt-oss") === 0;
        var thinkingMarkup = "";
        if (isOllamaProvider(provider)) {
            if (thinkingSupported) {
                var thinkingOptions = [{ value: "", label: "Auto" }].concat((Array.isArray(thinkingLevels) ? thinkingLevels : []).map(function (level) {
                    return { value: String(level), label: String(level).toUpperCase() };
                }));
                var thinkingHint = thinkingIsGptOss
                    ? "GPT-OSS always reasons; the level controls its effort. The Show model thinking toggle controls whether reasoning is exposed in chat."
                    : "The level is passed to Ollama only when this model reports thinking support.";
                thinkingMarkup = field("Thinking level", select("modelBehavior.thinking_level", thinkingOptions), thinkingHint);
            } else if (thinkingCapabilityAvailable) {
                thinkingMarkup = "<div class=\"ayu-note ayu-note-gray ayu-model-thinking-note\">Ollama reports that the selected model does not support thinking. AutoYou will omit the thinking option.</div>";
            } else {
                thinkingMarkup = "<div class=\"ayu-note ayu-note-amber ayu-model-thinking-note\">Ollama capability data is unavailable for the selected model. AutoYou will use compatibility defaults until the model can be inspected.</div>";
            }
        }
        var providerNote = isOllamaProvider(provider)
            ? "Ollama uses these presets and can auto-resolve context size unless you override num_ctx manually."
            : (aiProviderUsesGateway(provider)
                ? (provider === "hermes"
                    ? "Hermes manages its own runtime behavior. AutoYou's sampling presets are not the main control surface in this mode."
                    : (provider === "odysseus"
                        ? "Odysseus owns its own model/session behavior. Configure its selected endpoint in the gateway settings above."
                        : (provider === "pi"
                            ? "Pi Coding Agent manages its own runtime behavior. AutoYou serves as the communication software."
                            : (provider === "custom"
                                ? "Custom API manages its own model responses and behavior. AutoYou acts as the communication bridge."
                                : "OpenClaw manages its own runtime behavior. AutoYou's sampling presets are not the main control surface in this mode."))))
                : "These presets apply through the AutoYou runtime for Gemini and other LiteLLM-backed providers.");
        return "<div class=\"ayu-note\">" + escapeHtml(providerNote) + "</div>" + field("Preset", select("modelBehavior.mode", behaviorOptions.length ? behaviorOptions : ["accurate", "human", "creative", "none"])) + "<div class=\"ayu-note ayu-note-green\">Leave a field blank to keep the preset value. Matching the preset no longer saves a fake custom override.</div><div class=\"ayu-grid-2\">" + field("Temperature", input("modelBehavior.temperature", { placeholder: hasValue(getByPath(presetParams, "temperature", "")) ? String(getByPath(presetParams, "temperature", "")) : "preset" })) + field("Top P", input("modelBehavior.top_p", { placeholder: hasValue(getByPath(presetParams, "top_p", "")) ? String(getByPath(presetParams, "top_p", "")) : "preset" })) + field("Top K", input("modelBehavior.top_k", { placeholder: hasValue(getByPath(presetParams, "top_k", "")) ? String(getByPath(presetParams, "top_k", "")) : "preset" })) + field("Repeat penalty", input("modelBehavior.repeat_penalty", { placeholder: hasValue(getByPath(presetParams, "repeat_penalty", "")) ? String(getByPath(presetParams, "repeat_penalty", "")) : "preset" })) + field("Context override", input("modelBehavior.num_ctx", { placeholder: isOllamaProvider(provider) ? "Leave blank for automatic" : "Optional" }), isOllamaProvider(provider) ? "Leave empty to keep Ollama's automatic context recommendation." : "Only used when the runtime honors context overrides.") + "</div>" + thinkingMarkup + checkbox("modelBehavior.show_thinking", "Show model thinking", "Off by default. Reveals the model's internal reasoning in chat replies instead of hiding it.") + "<div class=\"ayu-inline-actions\">" + button("Save model behavior", "save-model-behavior", "primary", "save") + "</div>" + (state.aiLibrary.behaviorLoading ? "<div class=\"ayu-empty\">Loading model behavior details...</div>" : renderStatusRows(overrideRows) + renderJsonNote({
            preset: getByPath(state.aiLibrary, "behavior.label", currentMode),
            description: getByPath(state.aiLibrary, "behavior.description", ""),
            advanced_overrides: getByPath(state.aiLibrary, "behavior.advanced_overrides", {}),
            show_thinking: getByPath(state.aiLibrary, "behavior.show_thinking", false),
            thinking_capability: thinkingCapability,
            thinking_level: getByPath(state.aiLibrary, "behavior.thinking_level", null)
        }, aiProviderUsesGateway(provider) ? "amber" : "green"));
    }

    // ── Local AI: the model in use, and setup after one consent ─────────────
    // The server answers which installed model AutoYou uses (another one when
    // the chosen model is not installed, without asking) and what local AI
    // still needs: Ollama, a running Ollama, or a model.
    function localAiStatus() {
        return state.localAi.status || {};
    }

    function localAiJob() {
        return getByPath(state.localAi.status, "job", null);
    }

    function localAiJobRunning() {
        return getByPath(localAiJob(), "status", "") === "running";
    }

    async function refreshLocalAi() {
        var wasRunning = localAiJobRunning();
        try {
            state.localAi.status = await requestJson("/api/local-ai/status");
            state.localAi.error = "";
        } catch (error) {
            state.localAi.error = error.message || String(error);
        }
        if (wasRunning && !localAiJobRunning() && getByPath(localAiJob(), "status", "") === "completed") {
            state.aiLibrary.local = null;
            if (state.screen === "ai") ensureAiData(true);
            refreshBootstrap().catch(function () {});
        }
        scheduleLocalAiPoll();
        renderApp();
    }

    function scheduleLocalAiPoll() {
        if (state.localAi.timer) {
            clearTimeout(state.localAi.timer);
            state.localAi.timer = null;
        }
        if (!localAiJobRunning()) return;
        state.localAi.timer = setTimeout(function () {
            state.localAi.timer = null;
            refreshLocalAi();
        }, 1500);
    }

    function renderLocalAiSteps(job) {
        var marks = { done: "✓", active: "•", failed: "!", pending: "" };
        return "<ol class=\"ayu-local-ai-steps\">" + (getByPath(job, "steps", []) || []).map(function (step) {
            var stepState = String(step.state || "pending");
            return "<li class=\"is-" + escapeHtml(stepState) + "\"><span aria-hidden=\"true\">" + escapeHtml(marks[stepState] || "") + "</span>" + escapeHtml(step.title || step.id) + "</li>";
        }).join("") + "</ol>";
    }

    // context: "overview" shows only an offer, progress or a failure; "ai" also
    // shows the steady states.
    function renderLocalAiCard(context) {
        var status = localAiStatus();
        var job = localAiJob();
        var jobStatus = getByPath(job, "status", "");
        var stateName = getByPath(status, "state", "");
        var download = getByPath(status, "download", {});
        var modelName = getByPath(download, "model", "") || "an AI model";
        var sizeText = getByPath(download, "model_size", "") ? " (about " + getByPath(download, "model_size", "") + ")" : "";
        var wrap = function (tone, title, copy, extra) {
            return "<div class=\"ayu-local-ai ayu-note ayu-note-" + tone + "\" role=\"status\" aria-live=\"polite\" data-local-ai-card><strong>" + escapeHtml(title) + "</strong>" + (copy ? "<p>" + escapeHtml(copy) + "</p>" : "") + (extra || "") + "</div>";
        };
        if (!stateName || stateName === "not_used") return "";
        if (jobStatus === "running") {
            var bytes = getByPath(job, "total_bytes", 0) ? " · " + getByPath(job, "completed_bytes_human", "") + " of " + getByPath(job, "total_bytes_human", "") : "";
            return wrap("green", "Setting up local AI", getByPath(job, "message", "Working…"),
                renderLocalAiSteps(job) + renderProgressTrack(Number(getByPath(job, "progress_percent", 0)) || 0)
                + "<div class=\"ayu-local-ai-foot\"><span class=\"ayu-hint ayu-mono\">" + escapeHtml(String(getByPath(job, "progress_percent", 0)) + "%" + bytes) + "</span>"
                + button("Cancel", "local-ai-cancel", "ghost", "", "sm") + "</div>");
        }
        if (jobStatus === "failed" && stateName !== "ready") {
            return wrap("amber", "Local AI setup stopped", getByPath(job, "error", "") || getByPath(job, "message", ""),
                renderLocalAiSteps(job) + "<div class=\"ayu-inline-actions\">" + button("Try again", "local-ai-setup", "primary", "refresh", "sm") + (context === "overview" ? button("Not now", "local-ai-dismiss", "ghost", "", "sm") : "") + "</div>");
        }
        if (stateName === "ready") {
            if (context === "ai" && jobStatus === "completed") {
                return wrap("green", "Local AI is ready", getByPath(job, "message", ""), "");
            }
            return "";
        }
        if (context === "overview" && !getByPath(status, "prompt", false)) return "";
        if (stateName === "needs_ollama" || stateName === "needs_model") {
            var manual = Boolean(getByPath(download, "manual_ollama", false));
            var copy;
            if (stateName === "needs_ollama" && manual) {
                copy = "AutoYou's assistant runs on this computer with Ollama, a free local AI runtime. Install Ollama from its download page, then continue: AutoYou downloads " + modelName + sizeText + " and finishes the setup.";
            } else if (stateName === "needs_ollama") {
                copy = "AutoYou's assistant runs on this computer with Ollama, a free local AI runtime. AutoYou will download and install Ollama, then download " + modelName + sizeText + ". Your conversations stay on this computer.";
            } else {
                copy = "Ollama is ready but has no AI model yet. AutoYou will download " + modelName + sizeText + ". Your conversations stay on this computer.";
            }
            var actions = stateName === "needs_ollama" && manual
                ? "<a class=\"ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"" + escapeHtml(getByPath(status, "ollama.plan.download_page", "https://ollama.com/download")) + "\" target=\"_blank\" rel=\"noreferrer\">Get Ollama</a>" + button("Continue", "local-ai-setup", "primary", "arrowRight", "sm")
                : button("Download and set up", "local-ai-setup", "primary", "download", "sm");
            if (getByPath(status, "prompt", false)) actions += button("Not now", "local-ai-dismiss", "ghost", "", "sm");
            return wrap("amber", "Set up local AI", copy, "<div class=\"ayu-inline-actions\">" + actions + "</div>");
        }
        if (context !== "ai") return "";
        if (stateName === "stopped") {
            return wrap("amber", "Ollama is not running", "Ollama is installed on this computer. Start it to use local AI; nothing needs to be downloaded.", "<div class=\"ayu-inline-actions\">" + button("Start local AI", "local-ai-setup", "primary", "play", "sm") + "</div>");
        }
        if (stateName === "unreachable") {
            return wrap("amber", "Ollama is not answering", "Ollama at " + getByPath(status, "api_base", "") + " does not answer. Start it on that computer, then refresh.", "<div class=\"ayu-inline-actions\">" + button("Refresh", "local-ai-refresh", "secondary", "refresh", "sm") + "</div>");
        }
        return "";
    }

    function renderManageModelsBody() {
        var cfg = bootstrapConfig();
        var provider = activeAiProvider();
        var localModels = getByPath(state.aiLibrary, "local.models", []);
        var localRuntime = getByPath(state.aiLibrary, "local.runtime", {});
        var selectedModel = getByPath(state.aiLibrary, "local.selected_model", getByPath(cfg, "ollama.model", ""));
        var downloads = getByPath(state.aiLibrary, "downloads.jobs", []);
        var sourceOptions = [
            { value: "ollama", label: "Ollama catalog" },
            { value: "huggingface", label: "Hugging Face GGUF" }
        ];

        var modelInUse = getByPath(state.aiLibrary, "local.model_in_use", "") || "";
        var runtimeMarkup = renderLocalAiCard("ai") + renderStatusRows([
            { label: "Model in use", value: modelInUse || selectedModel || "No model installed yet" },
            { label: "API base", value: getByPath(localRuntime, "api_base", getByPath(cfg, "ollama.api_base", "http://localhost:11434")), mono: true },
            { label: "Reachable", value: getByPath(localRuntime, "api_reachable", false) ? "Yes" : "No" },
            { label: "Local models", value: String(Array.isArray(localModels) ? localModels.length : 0) }
        ]);

        var localMarkup = state.aiLibrary.localLoading
            ? "<div class=\"ayu-empty\">Loading local model inventory...</div>"
            : (Array.isArray(localModels) && localModels.length
                ? "<div class=\"ayu-list\">" + localModels.map(function (model) {
                    var name = model.name || model.model || model.digest || "model";
                    var capabilityLabels = [];
                    if (getByPath(model, "supports_thinking", false) === true) {
                        capabilityLabels.push("Thinking");
                    }
                    if (getByPath(model, "supports_tools", false) === true) {
                        capabilityLabels.push("Tools");
                    }
                    if (getByPath(model, "supports_vision", false) === true) {
                        capabilityLabels.push("Vision");
                    }
                    var details = [
                        getByPath(model, "size_human", ""),
                        getByPath(model, "modified_at", ""),
                        capabilityLabels.length ? capabilityLabels.join(", ") : "Capabilities not reported"
                    ].filter(Boolean).join(" | ");
                    var capabilityMarkup = capabilityLabels.length
                        ? "<div class=\"ayu-model-capability-list\">" + capabilityLabels.map(function (label) { return "<span class=\"ayu-model-capability\">" + escapeHtml(label) + "</span>"; }).join("") + "</div>"
                        : "";
                    var inUse = modelInUse ? name === modelInUse : name === selectedModel;
                    return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(name) + "</strong>" + capabilityMarkup + "<small>" + escapeHtml(details || "Available locally") + "</small></div><div class=\"ayu-inline-actions\">" + (inUse ? badge("In use", "green") : "") + button("Use this model", "ai-select-local:" + modelKey(name), "secondary", "save", "sm", "data-model=\"" + escapeHtml(name) + "\"") + button("Delete", "ai-delete-local:" + modelKey(name), "danger", "trash", "sm", "data-model=\"" + escapeHtml(name) + "\"") + "</div></div>";
                }).join("") + "</div>"
                : "<div class=\"ayu-empty\">No local Ollama models were reported yet.</div>");

        var providerNote = isOllamaProvider(provider)
            ? "<div class=\"ayu-note ayu-note-green\">Local model management is active because Ollama is the current provider.</div>"
            : "<div class=\"ayu-note\">Manage Models always reflects the local Ollama library. This stays separate from cloud providers so you can switch back to local models without reconfiguring them.</div>";

        var downloadsMarkup = Array.isArray(downloads) && downloads.length
            ? "<div class=\"ayu-list\">" + downloads.map(function (job) {
                var progress = Number(getByPath(job, "progress_percent", 0)) || 0;
                var status = getByPath(job, "status", "queued");
                var detailText = [
                    getByPath(job, "message", ""),
                    getByPath(job, "completed_bytes_human", "") && getByPath(job, "total_bytes_human", "") ? (getByPath(job, "completed_bytes_human", "") + " / " + getByPath(job, "total_bytes_human", "")) : ""
                ].filter(Boolean).join(" | ");
                return "<div class=\"ayu-list-row ayu-list-row-stack\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(getByPath(job, "title", getByPath(job, "reference", getByPath(job, "model", getByPath(job, "job_id", "Download"))))) + "</strong><small>" + escapeHtml(detailText || status) + "</small></div><div class=\"ayu-inline-actions\">" + badge(status, statusTone(status)) + "<span class=\"ayu-hint ayu-mono\">" + escapeHtml(progress.toFixed(1)) + "%</span></div>" + renderProgressTrack(progress, String(status).toLowerCase() === "failed" ? "failed" : "") + (getByPath(job, "error", "") ? "<div class=\"ayu-note ayu-note-red\">" + escapeHtml(getByPath(job, "error", "")) + "</div>" : "") + "</div>";
            }).join("") + "</div>"
            : "<div class=\"ayu-empty\">No active model downloads.</div>";

        if (state.aiLibrary.pendingSelection && getByPath(state.aiLibrary.pendingSelection, "model", "")) {
            downloadsMarkup = "<div class=\"ayu-note ayu-note-green\">AutoYou will switch to <strong>" + escapeHtml(getByPath(state.aiLibrary.pendingSelection, "model", "")) + "</strong> as soon as its download finishes.</div>" + downloadsMarkup;
        }

        var substitutedNote = getByPath(state.aiLibrary, "local.model_substituted", false)
            ? "<p class=\"ayu-hint\">Chosen automatically from the models on this computer.</p>"
            : "";
        return providerNote + runtimeMarkup + substitutedNote + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0;font-size:15px;\">Local model library</h3>" + localMarkup + "<div class=\"ayu-inline-actions\">" + button("Refresh local library", "ai-refresh-local", "secondary", "refresh") + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0;font-size:15px;\">Model catalog</h3><div class=\"ayu-grid-2\">" + field("Search query", input("agentWorkbench.catalog_query", { placeholder: "llama, qwen, mistral...", extraAttrs: "data-virtual-bind=\"aiLibrary.query\" value=\"" + valueAttr(state.aiLibrary.query) + "\"" })) + field("Source", "<select class=\"ayu-select\" data-action=\"ai-source\">" + sourceOptions.map(function (option) {
            return "<option value=\"" + escapeHtml(option.value) + "\"" + (state.aiLibrary.source === option.value ? " selected" : "") + ">" + escapeHtml(option.label) + "</option>";
        }).join("") + "</select>") + "</div><div class=\"ayu-inline-actions\">" + button("Search catalog", "ai-search-catalog", "primary", "search") + "</div>" + renderAiCatalogMarkup() + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0;font-size:15px;\">Download jobs</h3>" + downloadsMarkup;
    }

    // The admin page is served by the same app that hosts /api/v1/mcp, so its own
    // origin is the right default; 8001 is only the standalone-server fallback.
    function defaultMcpEndpoint() {
        return typeof window !== "undefined" && window.location && window.location.origin
            ? window.location.origin + "/api/v1/mcp"
            : "http://127.0.0.1:8001/api/v1/mcp";
    }

    function getByPath(source, path, fallbackValue) {
        if (!path) {
            return source;
        }
        var node = source;
        var parts = String(path).split(".");
        for (var index = 0; index < parts.length; index += 1) {
            var segment = parts[index];
            if (node == null) {
                return fallbackValue;
            }
            if (Array.isArray(node)) {
                node = node[Number(segment)];
            } else {
                node = node[segment];
            }
        }
        return node == null ? fallbackValue : node;
    }

    function firstNonBlank(values, fallbackValue) {
        for (var index = 0; index < values.length; index += 1) {
            var text = String(values[index] == null ? "" : values[index]).trim();
            if (text) {
                return text;
            }
        }
        return fallbackValue;
    }

    function asBoolean(value, fallbackValue) {
        if (value === undefined || value === null) {
            return Boolean(fallbackValue);
        }
        if (typeof value === "boolean") {
            return value;
        }
        if (typeof value === "number") {
            return value !== 0;
        }
        if (typeof value === "string") {
            var normalized = value.trim().toLowerCase();
            if (["1", "true", "yes", "on"].indexOf(normalized) !== -1) {
                return true;
            }
            if (["0", "false", "no", "off", ""].indexOf(normalized) !== -1) {
                return false;
            }
        }
        return Boolean(fallbackValue);
    }

    function sourceList(value) {
        if (Array.isArray(value)) {
            return value.map(function (item) { return String(item || "").trim(); }).filter(Boolean);
        }
        return String(value || "").split(/[;,]/).map(function (item) { return item.trim(); }).filter(Boolean);
    }

    function initialVideoSources(cfg) {
        var videoCfg = getByPath(cfg, "video_call", {});
        var hasSourceList = Object.prototype.hasOwnProperty.call(videoCfg || {}, "outbound_sources");
        var selected = sourceList(getByPath(cfg, "video_call.outbound_sources", []));
        var legacy = String(getByPath(cfg, "video_call.outbound_source", "remote_desktop") || "remote_desktop");
        if (!selected.length && !hasSourceList) {
            selected = ["camera", "remote_desktop", "api", "video_file"].indexOf(legacy) !== -1 ? [legacy] : [];
        }
        return selected;
    }

    function initialAudioSources(cfg) {
        var videoCfg = getByPath(cfg, "video_call", {});
        var hasSourceList = Object.prototype.hasOwnProperty.call(videoCfg || {}, "audio_sources");
        var selected = sourceList(getByPath(cfg, "video_call.audio_sources", []));
        if (!selected.length && !hasSourceList && asBoolean(getByPath(cfg, "video_call.capture_audio", true), true)) {
            var inputSource = String(getByPath(cfg, "video_call.input_audio_source", "default") || "default");
            var outboundSource = String(getByPath(cfg, "video_call.outbound_source", "remote_desktop") || "remote_desktop");
            selected = (inputSource === "desktop_loopback" || (outboundSource === "remote_desktop" && inputSource === "default"))
                ? ["speaker_loopback"]
                : ["microphone"];
        }
        return selected;
    }

    function setByPath(target, path, value) {
        var parts = String(path).split(".");
        var node = target;
        for (var index = 0; index < parts.length - 1; index += 1) {
            var segment = parts[index];
            var nextSegment = parts[index + 1];
            var isNextIndex = /^\d+$/.test(nextSegment);
            if (Array.isArray(node)) {
                if (node[Number(segment)] == null) {
                    node[Number(segment)] = isNextIndex ? [] : {};
                }
                node = node[Number(segment)];
            } else {
                if (node[segment] == null) {
                    node[segment] = isNextIndex ? [] : {};
                }
                node = node[segment];
            }
        }
        var last = parts[parts.length - 1];
        if (Array.isArray(node)) {
            node[Number(last)] = value;
        } else {
            node[last] = value;
        }
    }

    function clone(value) {
        return value == null ? value : JSON.parse(JSON.stringify(value));
    }

    function shortText(value, maxLength) {
        var text = String(value == null ? "" : value);
        if (!maxLength || maxLength < 1) {
            return "";
        }
        if (text.length <= maxLength) {
            return text;
        }
        if (maxLength <= 3) {
            return text.slice(0, maxLength);
        }
        return text.slice(0, maxLength - 3) + "...";
    }

    function avatarText(value) {
        var text = String(value == null ? "" : value).trim();
        var match = text.match(/[A-Za-z0-9]/);
        return ((match ? match[0] : text.charAt(0)) || "A").toUpperCase();
    }

    function statusTone(value) {
        var text = String(value || "").toLowerCase();
        if (!text || text === "unknown") {
            return "gray";
        }
        if (text.indexOf("error") !== -1 || text.indexOf("failed") !== -1 || text.indexOf("stopped") !== -1) {
            return "red";
        }
        if (text.indexOf("pending") !== -1 || text.indexOf("warning") !== -1 || text.indexOf("disabled") !== -1 || text.indexOf("not paired") !== -1 || text.indexOf("stalled") !== -1) {
            return "amber";
        }
        if (text.indexOf("connected") !== -1 || text.indexOf("running") !== -1 || text.indexOf("active") !== -1 || text.indexOf("enabled") !== -1 || text.indexOf("healthy") !== -1 || text.indexOf("paired") !== -1) {
            return "green";
        }
        return "blue";
    }

    function prettyLabel(value) {
        var text = String(value || "").replace(/_/g, " ").trim();
        if (!text) {
            return "Unknown";
        }
        return text.replace(/\b\w/g, function (letter) {
            return letter.toUpperCase();
        });
    }

    function isConnectedStatus(value) {
        var token = normalizeStatusToken(value).replace(/_/g, " ");
        if (!token || token.indexOf("disconnected") !== -1 || token.indexOf("not connected") !== -1) {
            return false;
        }
        return token === "connected" ||
            token === "paired" ||
            token === "paired and connected" ||
            token.indexOf(" connected") !== -1 ||
            token.indexOf("connected ") !== -1;
    }

    function setupPartnerStatusLabel(value, fallback) {
        var token = normalizeStatusToken(value);
        if (!token || token === "unknown") {
            return fallback || "Unknown";
        }
        if (token === "paired_and_connected") {
            return "Connected";
        }
        return prettyLabel(token);
    }

    function firstMeaningfulText() {
        for (var index = 0; index < arguments.length; index += 1) {
            var value = String(arguments[index] || "").trim();
            if (value && value !== "-") {
                return value;
            }
        }
        return "";
    }

    function clearTotpCodeTimer() {
        if (liveTimers.totpCode) {
            window.clearInterval(liveTimers.totpCode);
            liveTimers.totpCode = null;
        }
    }

    function normalizeStatusToken(value) {
        return String(value || "").trim().toLowerCase();
    }

    function buildSignalStatusSummary() {
        var bootstrapSignal = getByPath(state.bootstrap, "status.signal", {});
        var signalStatus = state.operations.signalStatus || bootstrapSignal;
        var signalDetail = getByPath(state.operations, "signalDetail.status", state.operations.signalDetail || {});
        var rawStatus = normalizeStatusToken(getByPath(signalStatus, "status", getByPath(bootstrapSignal, "status", "")));
        var integrationState = normalizeStatusToken(getByPath(signalDetail, "integration_state", getByPath(signalStatus, "integration_state", "")));
        var paired = Boolean(getByPath(signalDetail, "paired", getByPath(signalStatus, "paired", false)));
        var phoneNumber = String(getByPath(signalDetail, "paired_phone_number", getByPath(signalStatus, "phone_number", "")) || "").trim();
        var containerRunning = getByPath(signalDetail, "container_running", null);
        if (containerRunning == null) {
            containerRunning = rawStatus === "running";
        } else {
            containerRunning = Boolean(containerRunning);
        }
        var displayStatus = rawStatus || normalizeStatusToken(getByPath(bootstrapSignal, "status", ""));
        if (paired && containerRunning) {
            displayStatus = "paired_and_connected";
        } else if (paired) {
            displayStatus = "paired";
        } else if (integrationState && integrationState !== "disconnected") {
            displayStatus = integrationState;
        }
        return {
            status: signalStatus,
            detail: signalDetail,
            rawStatus: rawStatus,
            displayStatus: displayStatus || "unknown",
            integrationState: integrationState || "",
            paired: paired,
            phoneNumber: phoneNumber,
            containerRunning: containerRunning,
            registeredNumbers: getByPath(signalStatus, "registered_numbers", []),
            accounts: getByPath(signalStatus, "accounts", [])
        };
    }

    function buildWhatsAppStatusSummary() {
        var bootstrapWhatsapp = getByPath(state.bootstrap, "status.whatsapp", {});
        var whatsappStatus = state.operations.whatsappStatus || bootstrapWhatsapp;
        var nodeStatusSnapshot = getByPath(whatsappStatus, "node_status_snapshot", {});
        var enabled = asBoolean(getByPath(state.forms, "messaging.whatsapp.enabled", getByPath(bootstrapConfig(), "whatsapp.enabled", getByPath(whatsappStatus, "enabled", getByPath(bootstrapWhatsapp, "enabled", false)))), false);
        var status = normalizeStatusToken(getByPath(whatsappStatus, "status", getByPath(bootstrapWhatsapp, "status", "")));
        return {
            status: status,
            displayStatus: enabled ? (status || "unknown") : "disabled",
            enabled: enabled,
            paired: Boolean(getByPath(whatsappStatus, "paired", false)),
            ready: Boolean(getByPath(whatsappStatus, "ready", false)),
            phoneNumber: String(getByPath(whatsappStatus, "phone_number", "") || "").trim(),
            clientState: String(getByPath(whatsappStatus, "client_state", "") || "").trim().toUpperCase(),
            nodeProcessRunning: Boolean(getByPath(whatsappStatus, "node_process_running", false)),
            websocketConnected: Boolean(getByPath(whatsappStatus, "websocket_connected", false)),
            snapshotReady: Boolean(getByPath(nodeStatusSnapshot, "ready", false)),
            snapshotStatus: normalizeStatusToken(getByPath(nodeStatusSnapshot, "current_service_status", "")),
            snapshotPhoneNumber: String(getByPath(nodeStatusSnapshot, "phone_number", "") || "").trim()
        };
    }

    function buildTelegramUserStatusSummary() {
        var bootstrapTelegramUser = getByPath(state.bootstrap, "status.telegram_user", {});
        var telegramUserStatus = state.operations.telegramUserStatus || bootstrapTelegramUser;
        var enabled = asBoolean(
            getByPath(
                state.forms,
                "messaging.telegramUser.enabled",
                getByPath(bootstrapConfig(), "telegram_user.enabled", getByPath(telegramUserStatus, "enabled", false))
            ),
            false
        );
        var rawStatus = normalizeStatusToken(getByPath(telegramUserStatus, "status", getByPath(bootstrapTelegramUser, "status", "")));
        var connected = Boolean(
            getByPath(telegramUserStatus, "connected", false) ||
            getByPath(telegramUserStatus, "authorized", false) ||
            getByPath(telegramUserStatus, "ready", false) ||
            ["connected", "ready", "authorized"].indexOf(rawStatus) !== -1
        );
        var needsPassword = Boolean(getByPath(telegramUserStatus, "needs_password", false) || rawStatus === "needs_password");
        var displayStatus = connected ? "connected" : (needsPassword ? "needs_password" : (rawStatus || (enabled ? "waiting" : "disabled")));
        if (displayStatus === "awaiting_qr") {
            // The QR code only appears inside the Connect dialog, so the idle
            // status reads as an instruction instead of "Awaiting Qr".
            displayStatus = "ready_to_sign_in";
        }
        return {
            status: telegramUserStatus,
            enabled: enabled,
            connected: connected,
            needsPassword: needsPassword,
            displayStatus: displayStatus
        };
    }

    function messagingDeviceNameLockHint() {
        return "Device name cannot be edited once connected. Reset session, update device name, save, and then re-pair to get a different name.";
    }

    function isSignalDeviceNameLocked(signalSummary) {
        var summary = signalSummary || buildSignalStatusSummary();
        return Boolean(
            summary.paired ||
            summary.phoneNumber ||
            summary.displayStatus === "paired" ||
            summary.displayStatus === "paired_and_connected" ||
            summary.displayStatus === "connected" ||
            (Array.isArray(summary.registeredNumbers) && summary.registeredNumbers.length) ||
            (Array.isArray(summary.accounts) && summary.accounts.length)
        );
    }

    function isWhatsAppDeviceNameLocked(whatsappSummary) {
        var summary = whatsappSummary || buildWhatsAppStatusSummary();
        return Boolean(
            summary.paired ||
            summary.ready ||
            summary.phoneNumber ||
            summary.snapshotReady ||
            summary.snapshotPhoneNumber ||
            summary.status === "connected" ||
            summary.snapshotStatus === "connected" ||
            summary.clientState === "READY"
        );
    }

    function isPairingQrModal(modalObj) {
        return Boolean(
            modalObj &&
            modalObj.kind === "pairing-qr" &&
            (modalObj.platform === "signal" || modalObj.platform === "whatsapp" || modalObj.platform === "telegram_user")
        );
    }

    function pairingQrCompleted(modalObj) {
        if (!isPairingQrModal(modalObj)) {
            return false;
        }
        if (modalObj.platform === "signal") {
            var signalSummary = buildSignalStatusSummary();
            return Boolean(
                signalSummary.paired ||
                signalSummary.phoneNumber ||
                signalSummary.displayStatus === "paired" ||
                signalSummary.displayStatus === "paired_and_connected" ||
                signalSummary.displayStatus === "connected" ||
                signalSummary.displayStatus === "registered_no_client" ||
                (Array.isArray(signalSummary.registeredNumbers) && signalSummary.registeredNumbers.length) ||
                (Array.isArray(signalSummary.accounts) && signalSummary.accounts.length)
            );
        }
        if (modalObj.platform === "telegram_user") {
            return buildTelegramUserStatusSummary().connected;
        }
        var whatsappSummary = buildWhatsAppStatusSummary();
        return Boolean(
            whatsappSummary.paired ||
            whatsappSummary.ready ||
            whatsappSummary.phoneNumber ||
            whatsappSummary.snapshotReady ||
            whatsappSummary.snapshotPhoneNumber ||
            whatsappSummary.status === "connected" ||
            whatsappSummary.snapshotStatus === "connected" ||
            ["READY", "CONNECTED"].indexOf(whatsappSummary.clientState) !== -1
        );
    }

    async function refreshPairingQrModal(force) {
        if (!isPairingQrModal(state.modal)) {
            return;
        }
        var modalObj = state.modal;
        var now = Date.now();
        var isSignal = modalObj.platform === "signal";
        if (!force && isSignal && modalObj.imageUrl) {
            // Signal linking URIs are valid for ~60 seconds. Calling /api/signal/qr
            // spawns a fresh signal-cli link session, replacing the current session and
            // changing the QR code. Keep the active QR stable until it approaches expiration (45s).
            var fetchedAt = modalObj.fetchedAt || 0;
            if (now - fetchedAt < 45000) {
                return;
            }
        }
        if (!force && isSignal && !modalObj.imageUrl) {
            var lastAttempt = modalObj.lastAttempt || 0;
            if (now - lastAttempt < 3000) {
                return;
            }
            modalObj.lastAttempt = now;
        }
        var endpoint = isSignal
            ? (force ? "/api/signal/qr?refresh=true" : "/api/signal/qr")
            : (modalObj.platform === "telegram_user" ? "/api/telegram-user/qr" : "/api/whatsapp/qr");
        var response = await safeRequestJson(endpoint);
        if (!isPairingQrModal(state.modal) || state.modal.platform !== modalObj.platform) {
            return;
        }
        var payload = response.ok ? (response.payload || {}) : {};
        var completionText = String(response.error || getByPath(payload, "error", "") || "").toLowerCase();
        if (modalObj.platform === "telegram_user" && Boolean(getByPath(payload, "needs_password", false))) {
            setModal(telegramUserPasswordModal());
            return;
        }
        if (
            Boolean(getByPath(payload, "connected", false)) ||
            Boolean(getByPath(payload, "paired", false)) ||
            Boolean(getByPath(payload, "ready", false)) ||
            normalizeStatusToken(getByPath(payload, "status", "")) === "connected" ||
            completionText.indexOf("already paired") !== -1
        ) {
            await ensureOperationsData(true, { passive: true }).catch(function () {});
            setModal(null);
            return;
        }
        var nextImageUrl = String(getByPath(payload, "qr_url", "") || "").trim();
        var nextHelper = String(
            getByPath(payload, "error", "") ||
            getByPath(payload, "device_name", "") ||
            state.modal.helper ||
            ""
        ).trim();
        var changed = false;
        if (nextImageUrl && state.modal.imageUrl !== nextImageUrl) {
            state.modal.imageUrl = nextImageUrl;
            state.modal.fetchedAt = Date.now();
            changed = true;
        }
        if (response.ok && !nextImageUrl && state.modal.imageUrl) {
            state.modal.imageUrl = "";
            changed = true;
        }
        if (nextHelper && state.modal.helper !== nextHelper) {
            state.modal.helper = nextHelper;
            changed = true;
        }
        if (!response.ok && nextHelper && state.modal.description !== nextHelper) {
            state.modal.description = nextHelper;
            changed = true;
        }
        if (changed) {
            renderApp();
        }
    }

    function stopPairingModalMonitor() {
        if (!liveIntervals.pairingModal) {
            return;
        }
        window.clearInterval(liveIntervals.pairingModal);
        liveIntervals.pairingModal = null;
    }

    function startPairingModalMonitor() {
        if (liveIntervals.pairingModal) {
            return;
        }
        var tick = function () {
            if (document.hidden) {
                return;
            }
            Promise.all([
                ensureOperationsData(true, { passive: true }).catch(function () {}),
                refreshPairingQrModal().catch(function () {})
            ]).catch(function () {}).then(function () {
                if (pairingQrCompleted(state.modal)) {
                    setModal(null);
                }
            });
        };
        liveIntervals.pairingModal = window.setInterval(tick, 1500);
        tick();
    }

    function syncPairingModalMonitor() {
        if (isPairingQrModal(state.modal) && pairingQrCompleted(state.modal)) {
            setModal(null);
            return;
        }
        if (isPairingQrModal(state.modal)) {
            startPairingModalMonitor();
            return;
        }
        stopPairingModalMonitor();
    }

    function telegramUserPasswordModal() {
        return {
            kind: "telegram-user-password",
            title: "Finish Telegram User connection",
            description: "Enter the password that protects your Telegram account to finish connecting it.",
            html: field("Telegram password", input("messaging.telegramUser.password", { type: "password", placeholder: "Telegram password" }), "This is sent only to finish this connection.") + "<div class=\"ayu-inline-actions\">" + button("Finish connecting", "telegram-user-2fa", "primary", "key") + "</div>"
        };
    }

    function openTelegramUserQrModal(payload) {
        var result = payload || {};
        if (Boolean(getByPath(result, "needs_password", false))) {
            setModal(telegramUserPasswordModal());
            return;
        }
        setModal({
            kind: "pairing-qr",
            platform: "telegram_user",
            title: "Connect Telegram User",
            description: "Scan this QR with a Telegram account you own. Its owner chat is in Saved Messages.",
            imageUrl: getByPath(result, "qr_url", ""),
            fetchedAt: Date.now(),
            helper: getByPath(result, "error", "") || "Waiting for Telegram to finish connecting."
        });
    }

    function ensureCurrentOption(options, value, label) {
        var normalized = String(value == null ? "" : value);
        var list = Array.isArray(options) ? options.slice() : [];
        if (!normalized) {
            return list;
        }
        var exists = list.some(function (option) {
            return String(option.value) === normalized;
        });
        if (!exists) {
            list.push({ value: normalized, label: label || normalized });
        }
        return list;
    }

    function buildSimpleOptions(values, currentValue, formatter) {
        var seen = {};
        var options = [];
        (values || []).forEach(function (value) {
            var normalized = String(value == null ? "" : value).trim();
            if (!normalized || seen[normalized]) {
                return;
            }
            seen[normalized] = true;
            options.push({ value: normalized, label: formatter ? formatter(normalized) : normalized });
        });
        return ensureCurrentOption(options, currentValue, currentValue ? (formatter ? formatter(currentValue) : currentValue) : "");
    }

    function buildSystemVoiceOptions() {
        var currentVoice = getByPath(state.forms, "speech.system_voice", "");
        var voices = Array.isArray(getByPath(state.speechLibrary, "status.system_voices", [])) ? getByPath(state.speechLibrary, "status.system_voices", []) : [];
        var seen = {};
        var options = [{ value: "", label: "Default system voice" }];
        voices.forEach(function (voice) {
            var voiceId = String(getByPath(voice, "id", "")).trim();
            if (!voiceId || seen[voiceId]) {
                return;
            }
            seen[voiceId] = true;
            var parts = [];
            if (getByPath(voice, "languages", "")) {
                parts.push(getByPath(voice, "languages", ""));
            }
            if (getByPath(voice, "gender", "")) {
                parts.push(getByPath(voice, "gender", ""));
            }
            var label = String(getByPath(voice, "name", voiceId) || voiceId);
            if (parts.length) {
                label += " (" + parts.join(" | ") + ")";
            }
            options.push({ value: voiceId, label: label });
        });
        return ensureCurrentOption(options, currentVoice, currentVoice ? ("Current custom voice: " + currentVoice) : "");
    }

    function buildSpeechModelOptions() {
        var currentModel = getByPath(state.forms, "speech.stt_model", "base");
        var statusModels = Array.isArray(getByPath(state.speechLibrary, "status.models", [])) ? getByPath(state.speechLibrary, "status.models", []) : [];
        var suggestions = Array.isArray(getByPath(state.speechLibrary, "status.stt_model_suggestions", [])) ? getByPath(state.speechLibrary, "status.stt_model_suggestions", []) : [];
        var options = [];
        var seen = {};
        statusModels.forEach(function (entry) {
            var modelName = String(getByPath(entry, "model", entry) || "").trim();
            if (!modelName || seen[modelName]) {
                return;
            }
            seen[modelName] = true;
            var label = String(getByPath(entry, "label", modelName) || modelName);
            if (getByPath(entry, "installed", false)) {
                label += " (installed)";
            }
            options.push({ value: modelName, label: label });
        });
        suggestions.forEach(function (entry) {
            var modelName = String(entry || "").trim();
            if (!modelName || seen[modelName]) {
                return;
            }
            seen[modelName] = true;
            options.push({ value: modelName, label: modelName });
        });
        return ensureCurrentOption(options, currentModel, currentModel || "base");
    }

    function catalogDetailKey(source, identifier) {
        return String(source || "ollama") + "::" + String(identifier || "");
    }

    function activeJobList(payload) {
        return Array.isArray(getByPath(payload, "jobs", [])) ? getByPath(payload, "jobs", []) : [];
    }

    function hasActiveJobs(payload) {
        return activeJobList(payload).some(function (job) {
            var status = String(getByPath(job, "status", "")).toLowerCase();
            return status === "queued" || status === "running";
        });
    }

    function localModelNames() {
        var models = getByPath(state.aiLibrary, "local.models", getByPath(state.setup.payload, "ollama.local_models", []));
        models = Array.isArray(models) ? models : [];
        return models.map(function (model) {
            return normalizeLocalModelName(typeof model === "string" ? model : (model && (model.name || model.model) || ""));
        }).filter(function (name, index, names) { return name && names.indexOf(name) === index; });
    }

    function normalizeLocalModelName(reference) {
        return String(reference || "").trim().replace(/^(ollama_chat|ollama|ollama_local|ollama-local)\//i, "").trim();
    }

    function matchingLocalModels(reference) {
        var requested = normalizeLocalModelName(reference).toLowerCase();
        if (!requested) return [];
        var exact = localModelNames().filter(function (candidate) { return candidate.toLowerCase() === requested; });
        if (exact.length) return exact;
        return requested.indexOf(":") !== -1 ? [] : localModelNames().filter(function (candidate) {
            return candidate.toLowerCase().split(":")[0] === requested;
        });
    }

    function modelAvailableLocally(reference) {
        return matchingLocalModels(reference).length === 1;
    }

    function normalizeBehaviorValue(value, fieldName) {
        if (!hasValue(value)) {
            return "";
        }
        if (fieldName === "num_ctx") {
            return String(parseInt(value, 10));
        }
        return String(Number(value));
    }

    function syncModelBehaviorFormFromResponse(payload) {
        if (!payload) {
            return;
        }
        var mode = String(getByPath(payload, "mode", getByPath(state.forms, "modelBehavior.mode", "accurate")) || "accurate");
        setByPath(state.forms, "modelBehavior.mode", mode);
        ["temperature", "top_p", "top_k", "repeat_penalty"].forEach(function (fieldName) {
            var overrideValue = getByPath(payload, "advanced_overrides." + fieldName, null);
            var presetValue = getByPath(payload, "modes." + mode + ".params." + fieldName, getByPath(payload, "preset_params." + fieldName, ""));
            var effectiveValue = hasValue(overrideValue) ? overrideValue : presetValue;
            setByPath(state.forms, "modelBehavior." + fieldName, hasValue(effectiveValue) ? String(effectiveValue) : "");
        });
        var numCtxOverride = getByPath(payload, "advanced_overrides.num_ctx", null);
        setByPath(state.forms, "modelBehavior.num_ctx", hasValue(numCtxOverride) ? String(numCtxOverride) : "");
        setByPath(state.forms, "modelBehavior.show_thinking", Boolean(getByPath(payload, "show_thinking", false)));
        setByPath(state.forms, "modelBehavior.thinking_level", getByPath(payload, "thinking_level", "") || "");
    }

    function applySelectedOllamaModel(payload, fallbackModel) {
        var selectedModel = String(getByPath(payload, "selected_model", getByPath(payload, "model", fallbackModel || "")) || "").trim();
        if (!selectedModel) {
            return;
        }
        if (state.forms) {
            setByPath(state.forms, "aiProvider.ollama_model", selectedModel);
        }
        if (state.bootstrap) {
            setByPath(state.bootstrap, "config.ollama.model", selectedModel);
        }
        if (state.aiLibrary) {
            setByPath(state.aiLibrary, "local.selected_model", selectedModel);
        }
    }

    function buildModelBehaviorPayload() {
        var source = getByPath(state.forms, "modelBehavior", {});
        var mode = String(source.mode || getByPath(state.aiLibrary, "behavior.mode", "accurate") || "accurate");
        var presetParams = getByPath(state.aiLibrary, "behavior.modes." + mode + ".params", {});
        var payload = { mode: mode };
        ["temperature", "top_p", "top_k", "repeat_penalty"].forEach(function (fieldName) {
            var rawValue = getByPath(source, fieldName, "");
            if (!hasValue(rawValue)) {
                payload[fieldName] = "";
                return;
            }
            var normalizedCurrent = normalizeBehaviorValue(rawValue, fieldName);
            var normalizedPreset = normalizeBehaviorValue(getByPath(presetParams, fieldName, ""), fieldName);
            payload[fieldName] = normalizedCurrent === normalizedPreset ? "" : rawValue;
        });
        payload.num_ctx = hasValue(getByPath(source, "num_ctx", "")) ? getByPath(source, "num_ctx", "") : "";
        payload.show_thinking = Boolean(getByPath(source, "show_thinking", false));
        payload.thinking_level = getByPath(source, "thinking_level", "") || "";
        return payload;
    }

    function renderProgressTrack(percent, tone) {
        var safePercent = Math.max(0, Math.min(100, Number(percent) || 0));
        return "<div class=\"ayu-progress\"><div class=\"ayu-progress-fill" + (tone ? " " + escapeHtml(tone) : "") + "\" style=\"width:" + escapeHtml(String(safePercent)) + "%\"></div></div>";
    }

    function joinList(values) {
        if (!Array.isArray(values) || values.length === 0) {
            return "";
        }
        return values.join(", ");
    }

    function splitListValue(value) {
        if (Array.isArray(value)) {
            return value.map(function (item) {
                return String(item == null ? "" : item).trim();
            }).filter(Boolean);
        }
        return String(value == null ? "" : value).split(/[,\s]+/).map(function (item) {
            return item.trim();
        }).filter(Boolean);
    }

    function hasValue(value) {
        if (Array.isArray(value)) {
            return value.length > 0;
        }
        return value != null && String(value).trim() !== "";
    }

    function valueAttr(value) {
        return escapeHtml(value == null ? "" : value);
    }

    var PASSWORD_GENERATOR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%*-_=+?";

    function generateRandomPassword(length) {
        var size = Math.max(16, Math.min(128, Number(length) || 24));
        var values = new Uint32Array(size);
        if (!window.crypto || typeof window.crypto.getRandomValues !== "function") {
            throw new Error("Secure password generation is unavailable in this browser.");
        }
        window.crypto.getRandomValues(values);
        var password = "";
        for (var index = 0; index < size; index += 1) {
            password += PASSWORD_GENERATOR_ALPHABET[values[index] % PASSWORD_GENERATOR_ALPHABET.length];
        }
        return password;
    }

    function setSecurityPasswordDraft(password) {
        setByPath(state.forms, "security.new_password", password || "");
        setByPath(state.forms, "security.confirm_password", password || "");
    }

    function hasSecurityPasswordDraft() {
        return hasValue(getByPath(state.forms, "security.new_password", "")) || hasValue(getByPath(state.forms, "security.confirm_password", ""));
    }

    function input(path, options) {
        var type = options && options.type ? options.type : "text";
        var placeholder = options && options.placeholder ? options.placeholder : "";
        var extraAttrs = options && options.extraAttrs ? options.extraAttrs : "";
        var value = getByPath(state.forms, path, "");
        var secretAttrs = type === "password" ? " autocomplete=\"new-password\"" : "";
        return "<input class=\"ayu-input\" data-bind=\"" + escapeHtml(path) + "\" type=\"" + escapeHtml(type) + "\" value=\"" + valueAttr(value) + "\" placeholder=\"" + escapeHtml(placeholder) + "\"" + secretAttrs + " " + extraAttrs + ">";
    }

    function passwordInput(path, placeholder) {
        var value = getByPath(state.forms, path, "");
        var visible = state.securityPasswordVisible && hasSecurityPasswordDraft();
        return "<input class=\"ayu-input\" data-bind=\"" + escapeHtml(path) + "\" type=\"" + (visible ? "text" : "password") + "\" value=\"" + valueAttr(value) + "\" placeholder=\"" + escapeHtml(placeholder || "") + "\" autocomplete=\"new-password\">";
    }

    function selectSecurityPasswordDraft() {
        var passwordField = root ? root.querySelector('[data-bind="security.new_password"]') : null;
        if (!passwordField || typeof passwordField.focus !== "function" || typeof passwordField.select !== "function") {
            return false;
        }
        passwordField.focus();
        passwordField.select();
        return true;
    }

    function renderPasswordDraftFields() {
        return "<div class=\"ayu-grid-2\">" + field("New password", passwordInput("security.new_password", "New password")) + field("Confirm password", passwordInput("security.confirm_password", "Repeat the new password")) + "</div>";
    }

    function renderPasswordGeneratorTools() {
        var visible = state.securityPasswordVisible && hasSecurityPasswordDraft();
        return "<div class=\"ayu-inline-actions ayu-password-actions\">" + button("Generate password", "security-generate-password", "secondary", "key", "sm") + button(visible ? "Hide password" : "Show password", "security-toggle-password", "ghost", visible ? "eyeOff" : "eye", "sm") + button("Copy password", "security-copy-password", "ghost", "copy", "sm") + "</div>";
    }

    function textarea(path, options) {
        var rows = options && options.rows ? options.rows : 6;
        var placeholder = options && options.placeholder ? options.placeholder : "";
        var extraClass = options && options.extraClass ? options.extraClass : "";
        var extraAttrs = options && options.extraAttrs ? options.extraAttrs : "";
        return "<textarea class=\"ayu-textarea " + escapeHtml(extraClass) + "\" data-bind=\"" + escapeHtml(path) + "\" rows=\"" + escapeHtml(rows) + "\" placeholder=\"" + escapeHtml(placeholder) + "\" " + extraAttrs + ">" + escapeHtml(getByPath(state.forms, path, "")) + "</textarea>";
    }

    function select(path, options, extraAttrs) {
        var current = String(getByPath(state.forms, path, ""));
        var markup = (options || []).map(function (item) {
            var value = typeof item === "string" ? item : item.value;
            var label = typeof item === "string" ? item : item.label;
            var disabled = typeof item === "string" ? false : Boolean(item.disabled);
            return "<option value=\"" + escapeHtml(value) + "\"" + (String(value) === current ? " selected" : "") + (disabled ? " disabled" : "") + ">" + escapeHtml(label) + "</option>";
        }).join("");
        return "<select class=\"ayu-select\" data-bind=\"" + escapeHtml(path) + "\"" + (extraAttrs ? " " + extraAttrs : "") + ">" + markup + "</select>";
    }

    function checkbox(path, label, hint, extraAttrs) {
        var riskNotes = {
            "connectivity.tunnelmole.enabled": "<div class=\"ayu-note ayu-note-red\"><strong>Public exposure risk</strong><p>The public link makes Websites & Browser and pairing reachable from the internet. Use Secure Professional, authenticator pair-code mode, URL-only sharing, and a timed lifetime. Never expose the admin page publicly.</p></div>"
        };
        var riskNote = riskNotes[path] || "";
        return "<label class=\"ayu-checkbox\"><input type=\"checkbox\" data-bind=\"" + escapeHtml(path) + "\"" + (getByPath(state.forms, path, false) ? " checked" : "") + (extraAttrs ? " " + extraAttrs : "") + "><div><span>" + escapeHtml(label) + "</span>" + (hint ? "<small>" + escapeHtml(hint) + "</small>" : "") + "</div></label>" + riskNote;
    }

    function modelKey(name) {
        return String(name || "").replace(/[^a-zA-Z0-9_.-]/g, "_");
    }

    function setNotice(kind, message) {
        state.notice = { kind: kind || "info", message: String(message || "") };
        if (noticeTimer) {
            window.clearTimeout(noticeTimer);
        }
        noticeTimer = window.setTimeout(function () {
            "use strict";
            if (typeof document !== "undefined" && document.documentElement) {
                document.documentElement.dataset.autoyouScrollManaged = "1";
            }
            state.notice = null;
            noticeTimer = null;
            renderApp({ passive: true });
        }, 4200);
        renderApp();
    }

    function bootstrapConfig() {
        return getByPath(state.bootstrap, "config", {});
    }

    function displayServerId(cloud) {
        var admin = getByPath(state.bootstrap, "admin", {});
        var cfg = bootstrapConfig();
        return firstNonBlank([
            getByPath(cloud, "server_id", ""),
            getByPath(admin, "server_id", ""),
            getByPath(cfg, "server.installation_id", ""),
            getByPath(admin, "server_name", ""),
            getByPath(cfg, "server.name", "")
        ], "not linked");
    }

    function displayCloudEmail(cloud) {
        return firstNonBlank([getByPath(cloud, "email", "")], "Local-only admin session");
    }

    function onboardingCompleted() {
        var cfg = bootstrapConfig();
        var setupPayload = state.setup.payload || {};
        return Boolean(
            getByPath(setupPayload, "wizard_completed", false) ||
            getByPath(cfg, "onboarding.wizard_completed", false)
        );
    }

    function setModal(modalObj) {
        clearTotpCodeTimer();
        state.modal = modalObj || null;
        syncPairingModalMonitor();
        renderApp();
    }

    function field(label, control, hint) {
        if (!/aria-label=/.test(control)) control = control.replace(/<(input|select|textarea)(?=\s|>)/, "<$1 aria-label=\"" + escapeHtml(label) + "\"");
        return "<div class=\"ayu-field\"><div class=\"ayu-field-label\">" + escapeHtml(label) + "</div>" + control + (hint ? "<div class=\"ayu-field-hint\">" + escapeHtml(hint) + "</div>" : "") + "</div>";
    }

    var AI_PROVIDER_OPTIONS = [
        { id: "apple_intelligence", eyebrow: "On this Mac", label: "Apple Intelligence + Agents",
          description: "Use Apple Intelligence on this Mac with AutoYou agents and tools.", badgeLabel: "Local", badgeTone: "green" },
        {
            id: "ollama",
            eyebrow: "Local default",
            label: "Ollama + Agents",
            description: "Run AutoYou's own agent runtime against a local Ollama server. No API key and no cloud dependency.",
            badgeLabel: "Local",
            badgeTone: "green"
        },
        {
            id: "ollama_gateway",
            eyebrow: "Gateway-first mode",
            label: "Ollama (Native Gateway)",
            description: "Send chat directly to the saved Ollama server while keeping its model and behavior settings. AutoYou agents are not used for replies.",
            badgeLabel: "Gateway",
            badgeTone: "amber"
        },
        {
            id: "odysseus",
            eyebrow: "Gateway-first mode",
            label: "Odysseus",
            description: "Use the external Odysseus companion API and its own authenticated sessions and model endpoints.",
            badgeLabel: "Gateway",
            badgeTone: "amber"
        },
        {
            id: "google",
            eyebrow: "Gemini path",
            label: "Gemini + Agents",
            description: "Keep AutoYou agents active while the runtime calls Google's Gemini API for model responses.",
            badgeLabel: "Cloud",
            badgeTone: "blue"
        },
        {
            id: "litellm",
            eyebrow: "Provider routing",
            label: "Other AI Providers + Agents",
            description: "Use Anthropic, OpenAI, Mistral, DeepSeek, xAI, and other compatible providers while keeping Agent Studio and installed AutoYou agents active.",
            badgeLabel: "Cloud",
            badgeTone: "blue"
        },
        {
            id: "openrouter",
            eyebrow: "One API key",
            label: "OpenRouter + Agents",
            description: "Use OpenRouter models with AutoYou agent routing, installed specialists, and tools.",
            badgeLabel: "Cloud",
            badgeTone: "blue"
        },
        {
            id: "openclaw",
            eyebrow: "Gateway-first mode",
            label: "OpenClaw",
            description: "Use the local OpenClaw gateway and browser flow when you want OpenClaw's own session model to be primary.",
            badgeLabel: "Gateway",
            badgeTone: "amber"
        },
        {
            id: "hermes",
            eyebrow: "Gateway-first mode",
            label: "Hermes Agent",
            description: "Use the local Hermes Agent gateway when you want Hermes to own the primary session runtime and tool loop.",
            badgeLabel: "Gateway",
            badgeTone: "amber"
        },
        {
            id: "pi",
            eyebrow: "Autonomous Agent (pi.dev)",
            label: "Pi Coding Agent (pi.dev)",
            description: "Official autonomous coding agent from pi.dev with full tool execution, multi-channel communication (voice, video, datachannel), and CLI fallback.",
            badgeLabel: "Agent",
            badgeTone: "purple"
        },
        {
            id: "custom",
            eyebrow: "Communication Bridge",
            label: "Custom API Integration",
            description: "Turn AutoYou into communication software for your custom AI/application backend across audio, video, chat, and control datachannels.",
            badgeLabel: "Custom",
            badgeTone: "green"
        }
    ];

    var TTS_PROVIDER_OPTIONS = [
        {
            id: "auto",
            eyebrow: "Automatic local speech",
            label: "Auto TTS",
            description: "Match the reply language to a system voice, or download a local multilingual model when needed.",
            badgeLabel: "Local",
            badgeTone: "green"
        },
        {
            id: "native",
            eyebrow: "Downloadable local speech",
            label: "Native multilingual TTS",
            description: "Use a downloaded ONNX model for speech across its supported languages.",
            badgeLabel: "Local",
            badgeTone: "green"
        },
        {
            id: "system",
            eyebrow: "Built-in voices",
            label: "System speech",
            description: "Use the operating system voice already installed on this machine.",
            badgeLabel: "Local",
            badgeTone: "green"
        },
        {
            id: "custom",
            eyebrow: "Local clone",
            label: "Custom cloned voice",
            description: "Use the local voice prepared by the Voice Training app.",
            badgeLabel: "Local",
            badgeTone: "purple"
        },
        {
            id: "emotivoice",
            eyebrow: "Local expressive voice",
            label: "EmotiVoice",
            description: "Chinese and English local synthesis with emotion steered by this conversation.",
            badgeLabel: "Local",
            badgeTone: "green"
        },
        {
            id: "openai",
            eyebrow: "Cloud TTS",
            label: "OpenAI speech",
            description: "Higher quality hosted TTS with model and voice selection.",
            badgeLabel: "Cloud",
            badgeTone: "blue"
        },
        {
            id: "azure",
            eyebrow: "Cloud TTS",
            label: "Azure speech",
            description: "Azure Speech voice synthesis with region, voice, and optional custom endpoint support.",
            badgeLabel: "Cloud",
            badgeTone: "blue"
        },
        {
            id: "off",
            eyebrow: "Disabled",
            label: "Speech off",
            description: "Disable text-to-speech while keeping speech-to-text controls available.",
            badgeLabel: "Muted",
            badgeTone: "gray"
        }
    ];

    var SETUP_WIZARD_STEPS = [
        { id: "name-theme", label: "Name & Theme", subtitle: "Name this server and pick the admin shell theme - the first thing clients, logs, and setup screens see." },
        { id: "security-basics", label: "Security & 2FA", subtitle: "Confirm the default password, Secure Mode, and the shared authenticator before the rest of setup." },
        { id: "ai-provider", label: "AI Provider", subtitle: "Pick the AI path that powers this machine." },
        { id: "manage-models", label: "Manage Models", subtitle: "Select or download the local model inventory used by Ollama." },
        { id: "messaging-partner", label: "Messaging Partner", subtitle: "Choose how phones and desktop clients reach the server when Cloud Pair is not in use." },
        { id: "connectivity", label: "Connectivity", subtitle: "Configure public links and connection helpers." },
        { id: "speech", label: "Speech", subtitle: "Choose TTS and STT settings for calls and voice notes." },
        { id: "account", label: "AutoYou Account", subtitle: "Sign in free to keep this server updated and to collect rewards. Separate from the server password." },
        { id: "finish", label: "Finish", subtitle: "Review readiness and mark bootstrap complete." }
    ];

    var SECURITY_MODE_HELP = {
        normal: {
            label: "Normal Mode (No Encryption)",
            description: "Pairing messages remain plaintext. Use this only for legacy local-first clients."
        },
        secure: {
            label: "Secure Mode (Password Only)",
            description: "Encrypts pairing messages with the server password while keeping setup simple."
        },
        secure_professional: {
            label: "Secure Professional (Password + 2FA)",
            description: "Encrypts pairing with password plus the one shared 2FA setup key used by Secure Professional pairing, authenticator-based public URL pairing, and admin-agent elevation."
        },
        secure_professional_maximus: {
            label: "Secure Professional Maximus",
            description: "Adds Argon2id + AES-256-GCM at-rest encryption to saved sessions, agent data, websites, notes, and settings on this computer while keeping keys strictly in memory. Secure pairing and your existing remote viewer/editor/admin controls continue to work."
        }
    };

    var SECURITY_TIER_OPTIONS = [
        { value: "B", label: "Quick Pairing" },
        { value: "A", label: "Enhanced Pairing" }
    ];
    var SECURITY_TIER_HELP = {
        B: "Single-message pairing: clients can pair with one chat message. Best compatibility.",
        A: "Requires the enhanced pairing handshake (an extra chat round trip) for every client, making password guessing harder."
    };

    function activeAiProvider() {
        var configured = getByPath(state.forms, "aiProvider.provider", getByPath(bootstrapConfig(), "ai_provider.provider", "ollama"));
        var match = findOption(AI_PROVIDER_OPTIONS, configured, "ollama");
        return match ? match.id : "ollama";
    }

    function activeTtsProvider() {
        var configured = getByPath(state.forms, "speech.tts_provider", getByPath(bootstrapConfig(), "speech.tts.provider", "auto"));
        var match = findOption(TTS_PROVIDER_OPTIONS, configured, "auto");
        return match ? match.id : "auto";
    }

    function aiProviderUsesGateway(provider) {
        return provider === "ollama_gateway" || provider === "odysseus" || provider === "openclaw" || provider === "hermes" || provider === "pi" || provider === "custom";
    }

    function isOllamaProvider(provider) {
        return provider === "ollama" || provider === "ollama_gateway";
    }

    function statusBadgeLabel(tone) {
        if (tone === "green") {
            return "Ready";
        }
        if (tone === "amber") {
            return "Needs review";
        }
        if (tone === "red") {
            return "Attention";
        }
        if (tone === "blue") {
            return "Configured";
        }
        if (tone === "purple") {
            return "Custom";
        }
        return "Info";
    }

    function syncSetupCompletion(completed) {
        var timestamp = completed ? new Date().toISOString() : "";
        state.setup.payload = state.setup.payload || {};
        setByPath(state.setup.payload, "wizard_completed", completed);
        setByPath(state.setup.payload, "wizard_completed_at", timestamp);
        if (state.bootstrap) {
            setByPath(state.bootstrap, "config.onboarding.wizard_completed", completed);
            setByPath(state.bootstrap, "config.onboarding.wizard_completed_at", timestamp);
        }
        state.setup.stale = false;
    }

    function ensureSetupStepData(stepId) {
        if (stepId === "ai-provider" || stepId === "manage-models") {
            ensureAiData(false);
            if (stepId === "manage-models" && !state.aiLibrary.catalog && !state.aiLibrary.catalogLoading) {
                loadModelCatalog(false);
            }
            return;
        }
        if (stepId === "messaging-partner" || stepId === "connectivity") {
            ensureOperationsData(false, { passive: true });
            return;
        }
        if (stepId === "speech") {
            ensureSpeechData(false);
        }
    }

    function scrollIntoViewIfPresent(selector, options) {
        window.requestAnimationFrame(function () {
            var element = document.querySelector(selector);
            if (!element || typeof element.scrollIntoView !== "function") {
                return;
            }
            element.scrollIntoView(options || { behavior: "smooth", block: "start" });
        });
    }

    function scrollShellToTop() {
        window.requestAnimationFrame(function () {
            var scrollRoot = document.scrollingElement || document.documentElement || document.body;
            var main = document.querySelector(".ayu-main");
            var mainWrap = document.querySelector(".ayu-main-wrap");
            if (scrollRoot) {
                scrollRoot.scrollTop = 0;
            }
            if (document.documentElement) {
                document.documentElement.scrollTop = 0;
            }
            if (document.body) {
                document.body.scrollTop = 0;
            }
            if (main) {
                main.scrollTop = 0;
            }
            if (mainWrap) {
                mainWrap.scrollTop = 0;
            }
            window.scrollTo(0, 0);
        });
    }

    function clearSetupLinkedScreen() {
        state.setup.linkedScreen = "";
        state.setup.linkedStep = 0;
    }

    function openSetupLinkedScreen(screen, section) {
        if (section) state.sections[screen] = section;
        state.setup.linkedScreen = screen || "";
        state.setup.linkedMode = state.setup.mode;
        var guided = state.setup.mode === "guided";
        state.setup.linkedStep = Math.max(0, Math.min(Number(guided ? state.setup.guidedStep : state.setup.activeStep) || 0, (guided ? GUIDED_SETUP_STEPS : SETUP_WIZARD_STEPS).length - 1));
        setScreen(screen, { keepSetupLink: true });
    }

    function returnToSetupLinkedStep() {
        var guided = state.setup.linkedMode === "guided";
        var linkedStep = Math.max(0, Math.min(Number(state.setup.linkedStep) || 0, (guided ? GUIDED_SETUP_STEPS : SETUP_WIZARD_STEPS).length - 1));
        state.setup.mode = state.setup.linkedMode;
        clearSetupLinkedScreen();
        if (guided) state.setup.guidedStep = linkedStep;
        else state.setup.activeStep = linkedStep;
        setScreen("setup", { keepSetupLink: true });
        scrollIntoViewIfPresent("#ayu-setup-current", { behavior: "smooth", block: "start" });
    }

    function setSetupStep(index) {
        var maxIndex = Math.max(0, SETUP_WIZARD_STEPS.length - 1);
        var nextIndex = Math.min(maxIndex, Math.max(0, Number(index) || 0));
        state.setup.activeStep = nextIndex;
        renderApp();
        scrollIntoViewIfPresent("#ayu-setup-current", { behavior: "smooth", block: "start" });
        ensureSetupStepData(getByPath(SETUP_WIZARD_STEPS[nextIndex], "id", "security-basics"));
    }

    function setupProfilesPayload() {
        return getByPath(state.bootstrap, "metadata.setup_profiles", {});
    }

    function setupProfileTemplates() {
        var templates = getByPath(setupProfilesPayload(), "profile_templates", []);
        return Array.isArray(templates) ? templates : [];
    }

    function setupDecisionTree() {
        var tree = getByPath(setupProfilesPayload(), "decision_tree", []);
        return Array.isArray(tree) ? tree : [];
    }

    function setupProfileById(profileId) {
        var normalized = String(profileId || "").trim() || "easy_private";
        var templates = setupProfileTemplates();
        return templates.find(function (profile) { return profile.id === normalized; }) || templates[0] || null;
    }

    function setupDefaultsForProfile(profile) {
        var defaults = clone(getByPath(profile, "defaults", {}));
        defaults.profile_id = getByPath(profile, "id", "private_starter");
        defaults.intents = Array.isArray(defaults.intents) ? defaults.intents.slice() : [];
        defaults.network_scope = defaults.network_scope || "loopback";
        defaults.ai_path = defaults.ai_path || "local_ollama";
        defaults.agent_visibility = defaults.agent_visibility || "release_ready";
        return defaults;
    }

    function currentSetupAnswers() {
        if (!state.setup.answers || !state.setup.answers.profile_id) {
            state.setup.answers = setupDefaultsForProfile(setupProfileById("easy_private"));
        }
        if (!Array.isArray(state.setup.answers.intents)) {
            state.setup.answers.intents = [];
        }
        return state.setup.answers;
    }

    function selectSetupProfile(profileId) {
        var profile = setupProfileById(profileId);
        state.setup.answers = setupDefaultsForProfile(profile);
        state.setup.recipe = null;
        state.setup.applied = false;
        renderApp();
        scrollIntoViewIfPresent("#ayu-setup-decision-tree", { behavior: "smooth", block: "start" });
    }

    function updateSetupAnswer(questionId, optionId) {
        if (questionId === "profile_id") {
            selectSetupProfile(optionId);
            return;
        }
        var branch = setupDecisionTree().find(function (item) { return item.id === questionId; }) || {};
        var answers = currentSetupAnswers();
        if (branch.type === "multi") {
            var current = Array.isArray(answers[questionId]) ? answers[questionId].slice() : [];
            var index = current.indexOf(optionId);
            if (index === -1) {
                current.push(optionId);
            } else {
                current.splice(index, 1);
            }
            answers[questionId] = current;
        } else {
            answers[questionId] = optionId;
        }
        if (questionId === "ai_path") {
            setByPath(state.forms, "aiProvider.provider", { local_ollama: "ollama", native_ollama_gateway: "ollama_gateway", cloud_provider: "litellm", google_gemini: "google", hermes: "hermes", openclaw: "openclaw", odysseus: "odysseus", pi: "pi", custom: "custom", model_picker: "ollama" }[optionId] || "ollama");
        }
        if (questionId === "intents" && answers.permissions) {
            Object.keys(GUIDED_PERMISSION_INTENTS).forEach(function (key) {
                if (guidedPermissionBlocked(key, answers)) answers.permissions[key] = false;
            });
            if (answers.intents.indexOf("incognito") !== -1) {
                ["save_conversations", "local_memory", "record_audio_calls", "record_video_calls"].forEach(function (key) { answers.permissions[key] = false; });
            }
        }
        state.setup.recipe = null;
        state.setup.applied = false;
        renderApp();
    }

    function setupRiskTone(riskLevel) {
        if (riskLevel === "critical") {
            return "red";
        }
        if (riskLevel === "high") {
            return "amber";
        }
        if (riskLevel === "medium") {
            return "blue";
        }
        return "green";
    }

    async function previewSetupRecipe() {
        var recipe = await postJson("/api/setup/recipe/preview", {
            answers: currentSetupAnswers()
        });
        state.setup.recipe = recipe;
        renderApp();
        setNotice("success", "Setup plan preview updated.");
        scrollIntoViewIfPresent("#ayu-setup-recipe", { behavior: "smooth", block: "start" });
        return recipe;
    }

    async function applySetupRecipe(includeGuarded) {
        var recipe = state.setup.recipe || await previewSetupRecipe();
        if (includeGuarded) {
            var warningText = (getByPath(recipe, "warnings", []) || []).map(function (warning) {
                return "- " + (warning.title || warning.body || "Network exposure warning");
            }).join("\n");
            if (!window.confirm("Apply guarded network settings for this setup plan?\n\n" + warningText + "\n\nLAN binding still requires a restart when 0.0.0.0 is selected.")) {
                return null;
            }
        }
        var response = await postJson("/api/setup/recipe/apply", {
            answers: currentSetupAnswers(),
            include_guarded: Boolean(includeGuarded),
            include_security: Boolean(includeGuarded)
        });
        applyBootstrap(getByPath(response, "bootstrap", state.bootstrap));
        state.setup.recipe = getByPath(response, "recipe", recipe);
        await ensureSetupData(true);
        renderApp();
        setNotice("success", includeGuarded ? "Setup plan and guarded network settings applied." : "Safe setup settings applied.");
        return response;
    }

    function initializeForms(bootstrap) {
        var cfg = getByPath(bootstrap, "config", {});
        var selectedVideoSources = initialVideoSources(cfg);
        var gameButtons = getByPath(cfg, "video_call.remote_desktop.game_buttons", [{ label: "A", name: "action_a" }, { label: "B", name: "action_b" }]);
        var selectedAudioSources = initialAudioSources(cfg);
        var agentDetails = getByPath(bootstrap, "agents.agent_details", {});
        var adminDetail = agentDetails.admin_agent || {};
        var adminFrontendEnabled = asBoolean(
            getByPath(
                adminDetail,
                "frontend_control.enabled",
                getByPath(cfg, "admin.frontend_proxy_enabled", getByPath(cfg, "agent_frontends.admin_agent", false))
            ),
            false
        );
        state.forms = {
            contactPolicy: state.operations.messagingContacts ? {
                enabled: state.operations.messagingContacts.enabled,
                trigger: state.operations.messagingContacts.trigger
            } : null,
            overview: {
                serverName: getByPath(cfg, "server.name", "AutoYou-Server"),
                adminTheme: getByPath(bootstrap, "admin.theme", "light"),
                bindHost: getByPath(cfg, "server.bind_host", "127.0.0.1"),
                nativeUnlockEnabled: asBoolean(getByPath(cfg, "security.native_unlock_enabled", true), true),
                softwareUpdatesEnabled: asBoolean(getByPath(cfg, "software_update.enabled", true), true)
            },
            aiProvider: {
                provider: getByPath(cfg, "ai_provider.provider", "ollama"),
                openclaw_port: getByPath(cfg, "ai_provider.openclaw_port", 18789),
                openclaw_token: "",
                openclaw_model: getByPath(cfg, "ai_provider.openclaw_model", "openclaw/default"),
                openclaw_agent_port: getByPath(cfg, "ai_provider.openclaw_agent_port", 18789),
                openclaw_agent_token: "",
                openclaw_agent_model: getByPath(cfg, "ai_provider.openclaw_agent_model", "openclaw/default"),
                hermes_port: getByPath(cfg, "ai_provider.hermes_port", 8642),
                hermes_token: "",
                hermes_model: getByPath(cfg, "ai_provider.hermes_model", "hermes-agent"),
                pi_port: getByPath(cfg, "ai_provider.pi_port", 8650),
                pi_token: "",
                pi_model: getByPath(cfg, "ai_provider.pi_model", "pi-agent"),
                pi_path: getByPath(cfg, "ai_provider.pi_path", ""),
                coding_backend: getByPath(cfg, "ai_provider.coding_backend", "auto"),
                pi_timeout_seconds: getByPath(cfg, "ai_provider.pi_timeout_seconds", 0),
                custom_api_base: getByPath(cfg, "ai_provider.custom_api_base", "http://127.0.0.1:8000"),
                custom_model: getByPath(cfg, "ai_provider.custom_model", "custom"),
                custom_token: "",
                custom_format: getByPath(cfg, "ai_provider.custom_format", "openai"),
                litellm_model: getByPath(cfg, "ai_provider.litellm_model", ""),
                litellm_api_key: "",
                litellm_api_base: getByPath(cfg, "ai_provider.litellm_api_base", ""),
                openrouter_model: getByPath(cfg, "ai_provider.openrouter_model", ""),
                openrouter_api_key: "",
                odysseus_api_base: getByPath(cfg, "ai_provider.odysseus_api_base", "http://127.0.0.1:7000"),
                odysseus_model: getByPath(cfg, "ai_provider.odysseus_model", ""),
                odysseus_token: "",
                ollama_enabled: Boolean(getByPath(cfg, "ollama.enabled", true)),
                ollama_api_base: getByPath(cfg, "ollama.api_base", "http://localhost:11434"),
                ollama_model: getByPath(cfg, "ollama.model", ""),
                use_google_api: Boolean(getByPath(cfg, "ollama.use_google_api", false)),
                google_model: getByPath(cfg, "ollama.google_model", "gemini-2.5-flash"),
                google_api_key: ""
            },
            aiAgent: {
                enabled: Boolean(getByPath(cfg, "ai_agent.enabled", true)),
                auto_start: Boolean(getByPath(cfg, "ai_agent.auto_start", true)),
                memory_backend: getByPath(cfg, "ai_agent.memory_backend", "legacy"),
                port: getByPath(cfg, "ai_agent.port", 8081),
                internet_search_enabled: Boolean(getByPath(cfg, "ai_agent.internet_search_enabled", true)),
                lan_access_enabled: Boolean(getByPath(cfg, "ai_agent.lan_access_enabled", false)),
                record_messages_in_database: Boolean(getByPath(cfg, "ai_agent.record_messages_in_database", true))
            },
            audioPlayback: {
                enabled: asBoolean(getByPath(cfg, "audio_playback.enabled", true), true)
            },
            clientIdentity: {
                store_client_names_in_history: Boolean(getByPath(cfg, "client_identity.store_client_names_in_history", false))
            },
            modelBehavior: {
                mode: getByPath(cfg, "model_behavior.mode", "accurate"),
                temperature: getByPath(cfg, "model_behavior.temperature", ""),
                top_p: getByPath(cfg, "model_behavior.top_p", ""),
                top_k: getByPath(cfg, "model_behavior.top_k", ""),
                repeat_penalty: getByPath(cfg, "model_behavior.repeat_penalty", ""),
                num_ctx: getByPath(cfg, "model_behavior.num_ctx", ""),
                show_thinking: Boolean(getByPath(cfg, "model_behavior.show_thinking", false)),
                thinking_level: getByPath(cfg, "model_behavior.thinking_level", "") || ""
            },
            page: {
                port: getByPath(cfg, "autoyou_page.port", 8067),
                auto_start: Boolean(getByPath(cfg, "autoyou_page.auto_start", true)),
                feed_window_days: getByPath(cfg, "autoyou_page.feed_window_days", 0),
                theme: getByPath(cfg, "autoyou_page.theme", "light"),
                remote_access_role: normalizeRemoteAccessRole(getByPath(cfg, "autoyou_page.remote_access_role", "editor")),
                custom_forward_enabled: Boolean(getByPath(cfg, "autoyou_page.custom_forward_enabled", false)),
                custom_forward_port: getByPath(cfg, "autoyou_page.custom_forward_port", 8067),
                advertisedWebsites: clone(getByPath(cfg, "autoyou_page.advertised_websites", [])),
                newWebsite: { port: "", label: "", description: "", target_url: "", websocket_enabled: false, enabled: true },
                bookmarks: clone(getByPath(cfg, "autoyou_page.bookmarks", [])),
                newBookmark: { title: "", url: "", description: "", enabled: true },
                admin_frontend_enabled: adminFrontendEnabled,
                websiteHosting: {
                    enabled: Boolean(getByPath(cfg, "tunnelmole.website_hosting.enabled", false)),
                    agent_name: getByPath(cfg, "tunnelmole.website_hosting.agent_name", getByPath(bootstrap, "status.browser.default_website.agent_name", "page_agent")),
                    auto_start_on_boot: Boolean(getByPath(cfg, "tunnelmole.auto_start_on_boot", false))
                },
                agentWebsitesSecurity: {
                    require_otp: Boolean(getByPath(cfg, "agent_websites.require_otp", false)),
                    disable_otp: Boolean(getByPath(cfg, "agent_websites.disable_otp", false)),
                    shared_session_enabled: Boolean(getByPath(cfg, "agent_websites.shared_session_enabled", false)),
                    shared_session_ttl_days: getByPath(cfg, "agent_websites.shared_session_ttl_days", 30)
                }
            },
            messaging: {
                telegram: {
                    bot_token: getByPath(cfg, "telegram.bot_token", ""),
                    acl_usernames: joinList(getByPath(cfg, "telegram.acl_usernames", [])),
                    acl_sender_ids: joinList(getByPath(cfg, "telegram.acl_sender_ids", [])),
                    access_gate_enabled: Boolean(getByPath(cfg, "telegram.access_gate_enabled", false)),
                    silent_unapproved_messages: Boolean(getByPath(cfg, "telegram.silent_unapproved_messages", false))
                },
                telegramUser: {
                    enabled: asBoolean(getByPath(cfg, "telegram_user.enabled", getByPath(state.operations, "telegramUserStatus.enabled", false)), false),
                    api_id: getByPath(cfg, "telegram_user.api_id", ""),
                    api_hash: "",
                    training_export_consent: asBoolean(getByPath(cfg, "telegram_user.training_export_consent", false), false),
                    prompt_builder_enabled: asBoolean(getByPath(cfg, "telegram_user.prompt_builder.enabled", false), false),
                    prompt_builder_agent: getByPath(cfg, "telegram_user.prompt_builder.application_agent", "codex_desktop_agent"),
                    password: ""
                },
                signal: {
                    enabled: asBoolean(getByPath(cfg, "signal.enabled", getByPath(state.operations, "signalStatus.enabled", false)), false),
                    port: getByPath(cfg, "signal.port", 8082),
                    device_name: getByPath(cfg, "signal.device_name", "AutoYou-Signal"),
                    shutdown_docker_on_exit: asBoolean(getByPath(cfg, "signal.shutdown_docker_on_exit", true), true)
                },
                whatsapp: {
                    enabled: asBoolean(getByPath(cfg, "whatsapp.enabled", getByPath(state.operations, "whatsappStatus.enabled", false)), false),
                    port: getByPath(cfg, "whatsapp.websocket_port", getByPath(cfg, "whatsapp.port", 8083)),
                    device_name: getByPath(cfg, "whatsapp.device_name", "AutoYou-WhatsApp"),
                    shutdown_on_exit: asBoolean(getByPath(cfg, "whatsapp.shutdown_on_exit", true), true)
                },
                mcp: {
                    enabled: asBoolean(getByPath(cfg, "mcp.enabled", true), true),
                    api_token: "",
                    clear_api_token: false,
                    adapter_url: getByPath(cfg, "mcp.adapter_url", "http://127.0.0.1:8071")
                }
            },
            videoCall: {
                enabled: asBoolean(getByPath(cfg, "video_call.enabled", true), true),
                audio_enabled: asBoolean(getByPath(cfg, "video_call.audio_enabled", true), true),
                disable_autoyou_agents: asBoolean(getByPath(cfg, "video_call.disable_autoyou_agents", false), false),
                ai_audio_replies_enabled: asBoolean(getByPath(cfg, "video_call.ai_audio_replies_enabled", true), true),
                background_mode_enabled: asBoolean(getByPath(cfg, "video_call.background_mode_enabled", false), false),
                silent_recording_enabled: asBoolean(getByPath(cfg, "video_call.silent_recording_enabled", false), false),
                record_audio_only_calls: asBoolean(getByPath(cfg, "video_call.record_audio_only_calls", false), false),
                location_recording_enabled: asBoolean(getByPath(cfg, "video_call.location_recording_enabled", false), false),
                wuift_enabled: asBoolean(getByPath(cfg, "video_call.wuift_enabled", true), true),
                silent_recording_dir: getByPath(cfg, "video_call.silent_recording_dir", ""),
                silent_recording_batch_seconds: getByPath(cfg, "video_call.silent_recording_batch_seconds", 3599),
                record_my_video: asBoolean(getByPath(cfg, "video_call.record_my_video", false), false),
                recording_dir: getByPath(cfg, "video_call.recording_dir", ""),
                recording_mode: getByPath(cfg, "video_call.recording_mode", "video"),
                image_interval_seconds: getByPath(cfg, "video_call.image_interval_seconds", 5),
                outbound_source: getByPath(cfg, "video_call.outbound_source", "remote_desktop"),
                outbound_sources: selectedVideoSources,
                outbound_remote_desktop: selectedVideoSources.indexOf("remote_desktop") !== -1,
                outbound_api: selectedVideoSources.indexOf("api") !== -1,
                outbound_video_file: selectedVideoSources.indexOf("video_file") !== -1,
                outbound_camera: selectedVideoSources.indexOf("camera") !== -1,
                api_video_source_id: getByPath(cfg, "video_call.api_video_source_id", "default"),
                capture_audio: asBoolean(getByPath(cfg, "video_call.capture_audio", true), true),
                audio_sources: selectedAudioSources,
                audio_microphone: selectedAudioSources.indexOf("microphone") !== -1,
                audio_speaker_loopback: selectedAudioSources.indexOf("speaker_loopback") !== -1,
                input_audio_source: getByPath(cfg, "video_call.input_audio_source", "default"),
                camera_device_id: String(getByPath(cfg, "video_call.camera_device_id", 0)),
                composite: {
                    layout: getByPath(cfg, "video_call.composite.layout", "grid"),
                    secondary_size_percent: getByPath(cfg, "video_call.composite.secondary_size_percent", 25)
                },
                video_file: {
                    path: getByPath(cfg, "video_call.video_file.path", ""),
                    loop: asBoolean(getByPath(cfg, "video_call.video_file.loop", true), true)
                },
                remote_desktop: {
                    enabled: asBoolean(getByPath(cfg, "video_call.remote_desktop.enabled", true), true),
                    send_screen: asBoolean(getByPath(cfg, "video_call.remote_desktop.send_screen", true), true),
                    monitor_id: getByPath(cfg, "video_call.remote_desktop.monitor_id", 0),
                    quality: getByPath(cfg, "video_call.remote_desktop.quality", "high"),
                    bitrate_kbps: getByPath(cfg, "video_call.remote_desktop.bitrate_kbps", 1500),
                    control_enabled: asBoolean(getByPath(cfg, "video_call.remote_desktop.control_enabled", false), false),
                    meet_auto_approve: asBoolean(getByPath(cfg, "video_call.remote_desktop.meet_auto_approve", false), false),
                    game_enabled: asBoolean(getByPath(cfg, "video_call.remote_desktop.game_enabled", false), false),
                    keep_awake: String(getByPath(cfg, "video_call.remote_desktop.keep_awake", "off") || "off"),
                    game_buttons: Array.isArray(gameButtons) ? gameButtons.map(function (button) { return button.label + ":" + button.name; }).join(", ") : "A:action_a, B:action_b"
                }
            },
            speech: {
                tts_provider: getByPath(cfg, "speech.tts.provider", "auto"),
                tts_rate: getByPath(cfg, "speech.tts.rate", 1.0),
                system_voice: getByPath(cfg, "speech.tts.system_voice", ""),
                tts_language: getByPath(cfg, "speech.tts.language", ""),
                native_model: getByPath(cfg, "speech.tts.native.model", "supertonic-3"),
                native_voice: getByPath(cfg, "speech.tts.native.voice", "F1"),
                native_auto_download: asBoolean(getByPath(cfg, "speech.tts.native.auto_download", true), true),
                openai_api_key: "",
                openai_base_url: getByPath(cfg, "speech.tts.openai.base_url", "https://api.openai.com/v1"),
                openai_model: getByPath(cfg, "speech.tts.openai.model", "gpt-4o-mini-tts"),
                openai_voice: getByPath(cfg, "speech.tts.openai.voice", "alloy"),
                openai_instructions: getByPath(cfg, "speech.tts.openai.instructions", ""),
                azure_speech_key: "",
                azure_speech_region: getByPath(cfg, "speech.tts.azure.speech_region", ""),
                azure_voice: getByPath(cfg, "speech.tts.azure.voice", ""),
                azure_endpoint_id: getByPath(cfg, "speech.tts.azure.endpoint_id", ""),
                emotivoice_speaker: getByPath(cfg, "speech.tts.emotivoice.speaker", "8051"),
                emotivoice_conversation_emotion: asBoolean(getByPath(cfg, "speech.tts.emotivoice.conversation_emotion", true), true),
                stt_model: getByPath(cfg, "speech.stt.model", "base"),
                stt_language: getByPath(cfg, "speech.stt.language", ""),
                stt_device: getByPath(cfg, "speech.stt.device", "cpu"),
                stt_compute_type: getByPath(cfg, "speech.stt.compute_type", "float32"),
                stt_silero_sensitivity: getByPath(cfg, "speech.stt.silero_sensitivity", 0.4),
                stt_post_speech_silence_duration: getByPath(cfg, "speech.stt.post_speech_silence_duration", 0.6),
                voice_training_capture_enabled: asBoolean(getByPath(cfg, "speech.voice_training.capture_enabled", false), false),
                download_model: ""
            },
            connectivity: {
                iceImportText: "",
                iceServersText: JSON.stringify(getByPath(cfg, "rtc.iceServers", []), null, 2),
                tunnelmole: {
                    enabled: Boolean(getByPath(cfg, "tunnelmole.enabled", false)),
                    timeout_minutes: getByPath(cfg, "tunnelmole.timeout_minutes", 5),
                    otp_timeout_minutes: getByPath(cfg, "tunnelmole.otp_timeout_minutes", 5),
                    otp_multiuse: Boolean(getByPath(cfg, "tunnelmole.otp_multiuse", false)),
                    pair_code_mode: getByPath(cfg, "tunnelmole.pair_code_mode", getByPath(bootstrap, "metadata.tunnelmole.pair_code_mode", "random_otp")),
                    connection_mode: getByPath(cfg, "tunnelmole.connection_mode", getByPath(bootstrap, "metadata.tunnelmole.connection_mode", "timed")),
                    url_only_pair: Boolean(getByPath(cfg, "tunnelmole.url_only_pair", false)),
                    auto_start_on_boot: Boolean(getByPath(cfg, "tunnelmole.auto_start_on_boot", false))
                },
                bluetoothPairing: {
                    enabled: Boolean(getByPath(cfg, "bluetooth_pairing.enabled", false))
                }
            },
            security: {
                mode: getByPath(cfg, "security.mode", "secure"),
                tier: normalizeSecurityTier(getByPath(cfg, "security.tier", "B")),
                new_password: "",
                confirm_password: "",
                import_totp: ""
            },
            agentWorkbench: {
                name: "website_agent_clone",
                description: "A browser-facing website builder agent.",
                tool_name: "handle_request",
                tool_description: "Handle the agent-specific request.",
                raw_instructions: "",
                draft_description: "",
                draft_instructions: "",
                frontend_ui_purpose: "",
                frontend_app_title: "",
                frontend_local_port: 8094,
                frontend_title: "",
                frontend_description: "",
                frontend_entry_path: "/",
                frontend_recommended_port: "",
                frontend_requires_proxy: true,
                frontend_route_mode: "path_proxy",
                frontend_stack: "fastapi_static",
                backend_stack: "python_fastapi",
                install_after_publish: false,
                jailbreak_prompt: ""
            },
            liveOps: {
                telegram_chat_id: "",
                telegram_reply_to_message_id: "",
                telegram_message: "",
                telegram_user_message: "",
                signal_to: "",
                signal_message: "",
                whatsapp_to: "",
                whatsapp_message: "",
                session_id: "",
                owner_key: "",
                webrtc_message: "",
                playback_file_path: "",
                cloud_notify_title: "AutoYou",
                cloud_notify_body: "Notification from your AutoYou server.",
                cloud_notify_category: "admin"
            }
        };

        if (!state.selectedAgentName) {
            var overview = getByPath(bootstrap, "agents.agent_overview", []);
            state.selectedAgentName = defaultStudioAgentName(overview);
        }
    }

    function applyBootstrap(bootstrap) {
        state.bootstrap = bootstrap;
        if (!state.profileImage.dataUrl && !state.profileImage.loading) state.profileImage.checked = false;
        var updateLocal = getByPath(bootstrap, "status.software_update", {});
        state.softwareUpdate.payload = Object.assign({}, state.softwareUpdate.payload || {}, updateLocal);
        if (!getByPath(updateLocal, "enabled", true) || !getByPath(updateLocal, "signed_in", false)) {
            state.softwareUpdate.payload = updateLocal;
            state.softwareUpdate.checked = true;
        }
        state.setup.stale = true;
        state.agentWorkbench.stale = true;
        state.agentWorkbench.payload = null;
        state.operations.stale = true;
        state.profileMenuOpen = false;
        if (state.selectedAgentName && !getByPath(bootstrap, "agents.agent_details." + state.selectedAgentName, null)) {
            state.selectedAgentName = "";
            state.agentWorkbench.detail = null;
        }
        initializeForms(bootstrap);
        applyTheme(getByPath(bootstrap, "admin.theme", "dark"));
    }

    async function refreshBootstrap(successMessage) {
        var payload = await requestJson("/api/admin/bootstrap");
        applyBootstrap(payload);
        if (state.screen === "live" || state.screen === "messaging" || state.screen === "video" || state.screen === "connectivity") {
            ensureOperationsData(false, { passive: true });
        }
        if (state.screen === "video") {
            ensureMediaDeviceData(false, { passive: true });
        }
        if (state.screen === "overview" || state.screen === "live") {
            ensureLocalPairInfo(true).catch(function () {});
        }
        if (successMessage) {
            setNotice("success", successMessage);
        } else {
            renderApp();
        }
        checkSoftwareUpdate(false).catch(function () {});
        return payload;
    }

    async function checkSoftwareUpdate(force) {
        var local = getByPath(state.bootstrap, "status.software_update", {});
        if (getByPath(local, "store_managed", false) || !getByPath(local, "enabled", true) || !getByPath(local, "signed_in", false)) {
            state.softwareUpdate.payload = local;
            state.softwareUpdate.checked = true;
            renderApp();
            return local;
        }
        if (state.softwareUpdate.loading || (state.softwareUpdate.checked && !force)) {
            return state.softwareUpdate.payload;
        }
        state.softwareUpdate.loading = true;
        renderApp();
        try {
            var payload = await requestJson("/api/software-update/status");
            state.softwareUpdate.payload = Object.assign({}, local, payload || {});
            state.softwareUpdate.checked = true;
            if (force) {
                setNotice(payload && payload.success === false ? "warning" : "success", getByPath(payload, "message", getByPath(payload, "update_available", false) ? "An AutoYou update is ready." : "AutoYou is up to date."));
            }
            return payload;
        } finally {
            state.softwareUpdate.loading = false;
            renderApp();
        }
    }

    async function patchConfig(payload, successMessage) {
        var response = await postJson("/api/admin/config", payload);
        if (response.bootstrap) {
            applyBootstrap(response.bootstrap);
        } else {
            applyBootstrap(response);
        }
        if (state.screen === "setup" || !onboardingCompleted()) {
            ensureSetupData(false);
        }
        if (state.screen === "live" || state.screen === "messaging" || state.screen === "connectivity") {
            ensureOperationsData(false, { passive: true });
        }
        setNotice("success", successMessage || "Settings updated.");
        return response;
    }

    function snapshotPageForm() {
        return clone(getByPath(state.forms, "page", {}));
    }

    function restorePageDraft(pageDraft) {
        if (!pageDraft || typeof pageDraft !== "object") {
            return;
        }
        [
            "port",
            "auto_start",
            "feed_window_days",
            "theme",
            "remote_access_role",
            "custom_forward_enabled",
            "custom_forward_port",
            "admin_frontend_enabled",
            "websiteHosting",
            "newWebsite",
            "newBookmark"
        ].forEach(function (key) {
            if (Object.prototype.hasOwnProperty.call(pageDraft, key)) {
                setByPath(state.forms, "page." + key, pageDraft[key]);
            }
        });
    }

    async function persistAdvertisedWebsites(successMessage, pageDraft) {
        await patchConfig({
            autoyou_page: {
                advertised_websites: getByPath(state.forms, "page.advertisedWebsites", [])
            }
        }, successMessage || "Advertised websites updated.");
        restorePageDraft(pageDraft);
        renderApp();
    }

    async function persistBookmarks(successMessage, pageDraft) {
        await patchConfig({
            autoyou_page: {
                bookmarks: getByPath(state.forms, "page.bookmarks", [])
            }
        }, successMessage || "Bookmarks updated.");
        restorePageDraft(pageDraft);
        renderApp();
    }

    async function refreshSetupSecurityStep() {
        if (state.screen !== "setup" && onboardingCompleted()) {
            return;
        }
        await ensureSetupData(true);
        ensureSetupStepData("security-basics");
        scrollIntoViewIfPresent("#ayu-setup-current", { behavior: "smooth", block: "start" });
    }

    function savedSecurityMode() {
        return getByPath(bootstrapConfig(), "security.mode", "secure");
    }

    async function saveSecurityModeSelection(modeOverride) {
        var selectedMode = modeOverride || getByPath(state.forms, "security.mode", "secure");
        var securityMode = await postJson("/api/admin/security/mode", { mode: selectedMode });
        applyBootstrap(getByPath(securityMode, "bootstrap", state.bootstrap));
        await refreshSetupSecurityStep();
        return securityMode;
    }

    function normalizeSecurityTier(value) {
        var tier = String(value || "B").trim().toUpperCase();
        return tier === "A" ? "A" : "B";
    }

    function savedSecurityTier() {
        return normalizeSecurityTier(getByPath(bootstrapConfig(), "security.tier", "B"));
    }

    async function saveSecurityTierSelection(tierOverride) {
        var selectedTier = normalizeSecurityTier(tierOverride || getByPath(state.forms, "security.tier", "B"));
        var securityTier = await postJson("/api/admin/security/tier", { tier: selectedTier });
        applyBootstrap(getByPath(securityTier, "bootstrap", state.bootstrap));
        await refreshSetupSecurityStep();
        return securityTier;
    }

    async function saveSecurityPasswordSelection() {
        var passwordResponse = await postJson("/api/admin/password", {
            new_password: getByPath(state.forms, "security.new_password", ""),
            confirm_password: getByPath(state.forms, "security.confirm_password", "")
        });
        applyBootstrap(getByPath(passwordResponse, "bootstrap", state.bootstrap));
        setByPath(state.forms, "security.new_password", "");
        setByPath(state.forms, "security.confirm_password", "");
        state.securityPasswordVisible = false;
        await refreshSetupSecurityStep();
        return passwordResponse;
    }

    async function rotateSecureStorageKey() {
        var rotationResponse = await postJson("/api/admin/security/storage/rotate", {});
        applyBootstrap(getByPath(rotationResponse, "bootstrap", state.bootstrap));
        await refreshSetupSecurityStep();
        return rotationResponse;
    }

    async function safeRequestJson(url, options) {
        try {
            return { ok: true, payload: await requestJson(url, options) };
        } catch (error) {
            return { ok: false, error: error.message || String(error) };
        }
    }

    async function ensureSetupData(force) {
        if (!force && state.setup.payload && !state.setup.stale) {
            return;
        }
        state.setup.loading = true;
        renderApp();
        try {
            state.setup.payload = await requestJson("/api/wizard/status");
            state.setup.stale = false;
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.setup.loading = false;
            renderApp();
        }
    }

    async function ensureAiData(force) {
        if (!force && state.aiLibrary.behavior && state.aiLibrary.local && state.aiLibrary.downloads) {
            return;
        }
        state.aiLibrary.behaviorLoading = true;
        state.aiLibrary.localLoading = true;
        state.aiLibrary.downloadsLoading = true;
        state.aiLibrary.openclawLoading = true;
        state.aiLibrary.hermesLoading = true;
        state.aiLibrary.piLoading = true;
        state.aiLibrary.customLoading = true;
        state.aiLibrary.ollamaLoading = activeAiProvider() === "ollama_gateway";
        state.aiLibrary.odysseusLoading = activeAiProvider() === "odysseus";
        renderApp();
        try {
            var results = await Promise.all([
                requestJson("/api/model-behavior"),
                requestJson("/api/model-library/local"),
                requestJson("/api/model-library/downloads"),
                safeRequestJson("/api/ai/openclaw/status"),
                safeRequestJson("/api/ai/hermes/status"),
                activeAiProvider() === "ollama_gateway" ? safeRequestJson("/api/ai/ollama/status") : Promise.resolve({ ok: true, payload: null }),
                activeAiProvider() === "odysseus" ? safeRequestJson("/api/ai/odysseus/status") : Promise.resolve({ ok: true, payload: null }),
                safeRequestJson("/api/ai/pi/status"),
                safeRequestJson("/api/ai/custom/status")
            ]);
            refreshLocalAi();
            state.aiLibrary.behavior = results[0];
            syncModelBehaviorFormFromResponse(results[0]);
            state.aiLibrary.local = results[1];
            if (state.screen !== "setup") applySelectedOllamaModel(results[1], "");
            state.aiLibrary.downloads = results[2];
            state.aiLibrary.openclawStatus = results[3].ok ? results[3].payload : { running: false, error: results[3].error || "OpenClaw gateway not reachable." };
            state.aiLibrary.hermesStatus = results[4].ok ? results[4].payload : { running: false, error: results[4].error || "Hermes gateway not reachable." };
            state.aiLibrary.ollamaStatus = results[5].ok ? results[5].payload : { available: false, error: results[5].error || "Ollama gateway not reachable." };
            state.aiLibrary.odysseusStatus = results[6].ok ? results[6].payload : { available: false, error: results[6].error || "Odysseus gateway not reachable." };
            state.aiLibrary.piStatus = results[7].ok ? results[7].payload : { running: false, error: results[7].error || "Pi gateway not reachable." };
            state.aiLibrary.customStatus = results[8].ok ? results[8].payload : { available: false, error: results[8].error || "Custom API not reachable." };
            if (hasActiveJobs(results[2])) {
                startModelDownloadPolling();
            } else {
                stopModelDownloadPolling();
            }
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.aiLibrary.behaviorLoading = false;
            state.aiLibrary.localLoading = false;
            state.aiLibrary.downloadsLoading = false;
            state.aiLibrary.openclawLoading = false;
            state.aiLibrary.hermesLoading = false;
            state.aiLibrary.piLoading = false;
            state.aiLibrary.customLoading = false;
            state.aiLibrary.ollamaLoading = false;
            state.aiLibrary.odysseusLoading = false;
            renderApp();
        }
    }

    async function loadModelCatalog(nextPage) {
        state.aiLibrary.catalogLoading = true;
        if (!nextPage) {
            state.aiLibrary.catalogError = "";
            state.aiLibrary.selectedCatalogKey = "";
            state.aiLibrary.detailLoadingKey = "";
        }
        renderApp();
        try {
            var query = encodeURIComponent(state.aiLibrary.query || "");
            var source = encodeURIComponent(state.aiLibrary.source || "ollama");
            var page = nextPage ? (Number(state.aiLibrary.catalogPage || 1) + 1) : 1;
            var payload = await requestJson("/api/model-library/catalog?source=" + source + "&q=" + query + "&page=" + page);
            var existingItems = getByPath(state.aiLibrary, "catalog.items", getByPath(state.aiLibrary, "catalog.models", getByPath(state.aiLibrary, "catalog.results", [])));
            var incomingItems = getByPath(payload, "items", getByPath(payload, "models", getByPath(payload, "results", [])));
            if (nextPage && Array.isArray(existingItems) && Array.isArray(incomingItems)) {
                if (Array.isArray(payload.items)) {
                    payload.items = existingItems.concat(incomingItems);
                } else if (Array.isArray(payload.models)) {
                    payload.models = existingItems.concat(incomingItems);
                } else if (Array.isArray(payload.results)) {
                    payload.results = existingItems.concat(incomingItems);
                }
            }
            state.aiLibrary.catalog = payload;
            state.aiLibrary.catalogPage = Number(payload.page || page || 1);
            state.aiLibrary.catalogHasMore = Boolean(payload.has_more);
        } catch (error) {
            state.aiLibrary.catalogError = error.message || String(error);
            setNotice("error", state.aiLibrary.catalogError);
        } finally {
            state.aiLibrary.catalogLoading = false;
            renderApp();
        }
    }

    async function ensureCatalogDetail(source, identifier) {
        var detailKey = catalogDetailKey(source, identifier);
        if (getByPath(state.aiLibrary, "details." + detailKey, null)) {
            return getByPath(state.aiLibrary, "details." + detailKey, null);
        }
        state.aiLibrary.detailLoadingKey = detailKey;
        renderApp();
        try {
            var payload = await requestJson("/api/model-library/details?source=" + encodeURIComponent(source || "ollama") + "&id=" + encodeURIComponent(identifier || ""));
            setByPath(state.aiLibrary, "details." + detailKey, payload);
            return payload;
        } finally {
            if (state.aiLibrary.detailLoadingKey === detailKey) {
                state.aiLibrary.detailLoadingKey = "";
                renderApp();
            }
        }
    }

    function stopModelDownloadPolling() {
        if (liveIntervals.modelJobs) {
            window.clearInterval(liveIntervals.modelJobs);
            liveIntervals.modelJobs = null;
        }
    }

    function startModelDownloadPolling() {
        if (liveIntervals.modelJobs) {
            return;
        }
        liveIntervals.modelJobs = window.setInterval(function () {
            if (document.hidden) return;
            refreshModelDownloads(true).catch(function () {});
        }, 2000);
    }

    async function maybeCompletePendingModelSelection() {
        var pending = state.aiLibrary.pendingSelection;
        if (!pending || pending.selecting) {
            return;
        }
        pending.selecting = true;
        try {
            state.aiLibrary.local = await requestJson("/api/model-library/local");
            if (modelAvailableLocally(pending.model)) {
                state.aiLibrary.pendingSelection = null;
                if (pending.setupPath) {
                    if (currentSetupAnswers().ai_path !== pending.setupPath || guidedLocalModelName() !== normalizeLocalModelName(pending.model)) {
                        setNotice("success", "Model downloaded. Your newer response choice has been kept.");
                        return;
                    }
                    if (!await saveGuidedLocalModel()) {
                        setNotice("error", "Model downloaded, but AutoYou could not verify the selection. Retry the model check on Responses.");
                        return;
                    }
                } else {
                    var selectionResult = await postJson("/api/model-library/select", { model: pending.model });
                    applySelectedOllamaModel(selectionResult, pending.model);
                }
                await refreshBootstrap();
                await ensureAiData(true);
                setNotice("success", "Model downloaded and selected.");
                return;
            }
            var jobs = activeJobList(state.aiLibrary.downloads);
            var matchingJob = jobs.find(function (job) {
                return getByPath(job, "job_id", "") === pending.jobId || getByPath(job, "reference", getByPath(job, "title", "")) === pending.reference;
            });
            state.aiLibrary.pendingSelection = null;
            if (matchingJob && String(getByPath(matchingJob, "status", "")).toLowerCase() === "failed") {
                setNotice("error", getByPath(matchingJob, "error", getByPath(matchingJob, "message", "Model download failed.")));
            } else {
                setNotice("error", "Model download finished but the model was not detected locally.");
            }
            renderApp();
        } finally {
            if (state.aiLibrary.pendingSelection) {
                state.aiLibrary.pendingSelection.selecting = false;
            }
        }
    }

    async function refreshModelDownloads(silent) {
        state.aiLibrary.downloads = await requestJson("/api/model-library/downloads");
        if (hasActiveJobs(state.aiLibrary.downloads)) {
            startModelDownloadPolling();
        } else {
            stopModelDownloadPolling();
            if (state.aiLibrary.pendingSelection) {
                await maybeCompletePendingModelSelection();
            }
        }
        if (silent) {
            renderApp({ passive: true });
        } else {
            renderApp();
        }
        return state.aiLibrary.downloads;
    }

    async function startModelDownload(payload, pendingSelection) {
        var response = await postJson("/api/model-library/download", payload);
        state.aiLibrary.downloads = {
            success: true,
            jobs: activeJobList(state.aiLibrary.downloads).concat([getByPath(response, "job", {})]).filter(function (job) {
                return job && Object.keys(job).length;
            })
        };
        if (pendingSelection) {
            state.aiLibrary.pendingSelection = {
                model: pendingSelection.model,
                reference: pendingSelection.reference,
                jobId: getByPath(response, "job.job_id", ""),
                setupPath: pendingSelection.setupPath || "",
                selecting: false
            };
        }
        startModelDownloadPolling();
        renderApp();
        return response;
    }

    function stopSpeechDownloadPolling() {
        if (liveIntervals.speechJobs) {
            window.clearInterval(liveIntervals.speechJobs);
            liveIntervals.speechJobs = null;
        }
    }

    function startSpeechDownloadPolling() {
        if (liveIntervals.speechJobs) {
            return;
        }
        liveIntervals.speechJobs = window.setInterval(function () {
            if (document.hidden) return;
            refreshSpeechDownloads(true).catch(function () {});
        }, 2000);
    }

    async function refreshSpeechDownloads(silent) {
        var wasDownloading = hasActiveJobs(state.speechLibrary.downloads);
        state.speechLibrary.downloads = await requestJson("/api/speech-models/downloads");
        if (hasActiveJobs(state.speechLibrary.downloads)) {
            startSpeechDownloadPolling();
        } else {
            stopSpeechDownloadPolling();
            if (wasDownloading) {
                state.speechLibrary.status = await requestJson("/api/speech-models/status");
            }
        }
        renderApp(silent ? { passive: true } : undefined);
        return state.speechLibrary.downloads;
    }

    function buildModelDownloadRequest(element) {
        var source = element ? (element.getAttribute("data-source") || state.aiLibrary.source || "ollama") : (state.aiLibrary.source || "ollama");
        var reference = element ? (element.getAttribute("data-reference") || "") : "";
        var title = element ? (element.getAttribute("data-title") || reference) : reference;
        if (source === "huggingface") {
            return {
                source: "huggingface",
                repo_id: element ? (element.getAttribute("data-repo-id") || reference) : reference,
                quantization: element ? (element.getAttribute("data-quantization") || "") : "",
                reference: reference,
                title: title
            };
        }
        return {
            source: "ollama",
            reference: reference,
            title: title
        };
    }

    async function ensureInstructions(force) {
        if (!force && state.instructions.payload) {
            return;
        }
        state.instructions.loading = true;
        renderApp();
        try {
            var payload = await requestJson("/api/agent-instructions");
            state.instructions.payload = payload;
            var sections = Array.isArray(payload.sections) ? payload.sections : [];
            var selected = sections.length ? sections[0].variable : "";
            state.instructions.selectedVariable = state.instructions.selectedVariable || selected;
            setByPath(state.forms, "agentWorkbench.raw_instructions", payload.instructions || "");
            sections.forEach(function (section) {
                setByPath(state.forms, "agentWorkbench.section_" + section.variable, section.value || "");
            });
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.instructions.loading = false;
            renderApp();
        }
    }

    async function ensureSpeechData(force) {
        if (!force && state.speechLibrary.status && state.speechLibrary.downloads) {
            return;
        }
        state.speechLibrary.loading = true;
        renderApp();
        try {
            var results = await Promise.all([
                requestJson("/api/speech-models/status"),
                requestJson("/api/speech-models/downloads")
            ]);
            state.speechLibrary.status = results[0];
            state.speechLibrary.downloads = results[1];
            if (hasActiveJobs(results[1])) {
                startSpeechDownloadPolling();
            } else {
                stopSpeechDownloadPolling();
            }
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.speechLibrary.loading = false;
            renderApp();
        }
    }

    async function ensureSecurityData(force) {
        if (!force && state.jailbreak.status && state.jailbreak.prompt) {
            return;
        }
        state.jailbreak.loading = true;
        renderApp();
        try {
            var results = await Promise.all([
                requestJson("/api/jailbreak/status"),
                requestJson("/api/jailbreak/prompt")
            ]);
            state.jailbreak.status = results[0];
            state.jailbreak.prompt = results[1];
            setByPath(state.forms, "agentWorkbench.jailbreak_prompt", getByPath(results[1], "prompt", ""));
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.jailbreak.loading = false;
            renderApp();
        }
        await loadAgentSecurityProfiles();
    }

    function clearAgentSecurityEnrolment() {
        // Scrub the one-time secret's fields before dropping the reference so
        // nothing keeps the derived TOTP secret reachable in this session beyond
        // this call - it was never persisted server-side either.
        var enrol = state.agentSecurity.lastEnrolment;
        if (enrol && typeof enrol === "object") {
            Object.keys(enrol).forEach(function (key) {
                enrol[key] = "";
            });
        }
        state.agentSecurity.lastEnrolment = null;
        state.agentSecurity.verifyError = null;
        state.agentSecurity.enrolmentVerified = false;
    }

    async function loadAgentSecurityProfiles() {
        try {
            var payload = await requestJson("/api/agent-security/profiles");
            state.agentSecurity.profiles = getByPath(payload, "profiles", []) || [];
            state.agentSecurity.available = true;
            state.agentSecurity.error = null;
        } catch (error) {
            // 409 when the server is locked, or endpoint unavailable - degrade quietly.
            state.agentSecurity.profiles = [];
            state.agentSecurity.available = false;
            state.agentSecurity.error = error.message || String(error);
        }
        renderApp();
    }

    async function ensureLocalPairInfo(force) {
        if (state.localPair.loading) {
            return;
        }
        if (!force && state.localPair.payload) {
            return;
        }
        state.localPair.loading = true;
        try {
            var result = await safeRequestJson("/api/local-pair-info");
            if (result.ok) {
                state.localPair.payload = result.payload;
                state.localPair.error = "";
            } else {
                state.localPair.error = result.error || "Unavailable";
            }
        } finally {
            state.localPair.loading = false;
            renderApp({ passive: true });
        }
    }

    async function ensureOperationsData(force, options) {
        options = options || {};
        var renderOptions = options.passive ? { passive: true } : undefined;
        if (!force && !state.operations.stale && (state.operations.cloudStatus || state.operations.datachannel || state.operations.playback || state.operations.queue || state.operations.taskSummary)) {
            return;
        }
        state.operations.loading = true;
        renderApp(renderOptions);
        try {
            var requests = [
                { key: "signalStatus", url: "/api/signal/status" },
                { key: "signalMessages", url: "/api/signal/messages?limit=12" },
                { key: "signalDetail", url: "/api/signal/detailed-status" },
                { key: "signalDeviceName", url: "/api/signal/device-name" },
                { key: "telegramSenders", url: "/api/telegram/senders" },
                { key: "telegramLink", url: "/api/telegram/link" },
                { key: "messagingContacts", url: "/api/admin/messaging-contacts" },
                { key: "telegramUserStatus", url: "/api/telegram-user/status" },
                { key: "telegramUserMessages", url: "/api/telegram-user/messages?limit=12" },
                { key: "whatsappStatus", url: "/api/whatsapp/status" },
                { key: "cloudStatus", url: "/api/cloud/status" },
                { key: "cloudDevices", url: "/api/cloud/devices" },
                { key: "datachannel", url: "/api/datachannel-status" },
                { key: "playback", url: "/api/webrtc/playback/enabled" },
                { key: "webrtcCapabilities", url: "/api/webrtc/capabilities" },
                { key: "videoFiles", url: "/api/webrtc/video-files" },
                { key: "queue", url: "/api/scheduler/notification-queue" },
                { key: "taskSummary", url: "/api/scheduler/live-summary" }
            ];
            var results = await Promise.all(requests.map(function (entry) {
                return safeRequestJson(entry.url);
            }));
            state.operations.errors = {};
            requests.forEach(function (entry, index) {
                var result = results[index];
                if (result.ok) {
                    state.operations[entry.key] = result.payload;
                    if (entry.key === "messagingContacts" && !state.forms.contactPolicy) {
                        state.forms.contactPolicy = { enabled: result.payload.enabled, trigger: result.payload.trigger };
                    }
                    if (entry.key === "signalDeviceName" && getByPath(result.payload, "device_name", "")) {
                        setByPath(state.forms, "messaging.signal.device_name", getByPath(result.payload, "device_name", ""));
                    }
                } else {
                    if (!state.operations[entry.key]) {
                        state.operations[entry.key] = null;
                    }
                    state.operations.errors[entry.key] = result.error;
                }
            });
            state.operations.stale = false;
            syncPairingModalMonitor();
        } finally {
            state.operations.loading = false;
            renderApp(renderOptions);
        }
    }

    async function ensureMediaDeviceData(force, options) {
        options = options || {};
        var renderOptions = options.passive ? { passive: true } : undefined;
        if (state.operations.mediaDevicesLoading) {
            return;
        }
        if (!force && state.operations.audioDevices && state.operations.cameraDevices && state.operations.monitors) {
            return;
        }
        state.operations.mediaDevicesLoading = true;
        renderApp(renderOptions);
        var suffix = force ? "?refresh=1" : "";
        var requests = [
            { key: "audioDevices", url: "/api/webrtc/audio-devices" + suffix },
            { key: "cameraDevices", url: "/api/webrtc/camera-devices" + suffix },
            { key: "monitors", url: "/api/webrtc/monitors" + suffix }
        ];
        try {
            var results = await Promise.all(requests.map(function (entry) {
                return safeRequestJson(entry.url);
            }));
            requests.forEach(function (entry, index) {
                var result = results[index];
                if (result.ok) {
                    state.operations[entry.key] = result.payload;
                    delete state.operations.errors[entry.key];
                } else {
                    if (!state.operations[entry.key]) {
                        state.operations[entry.key] = null;
                    }
                    state.operations.errors[entry.key] = result.error;
                }
            });
        } finally {
            state.operations.mediaDevicesLoading = false;
            renderApp(renderOptions);
        }
    }

    function chatUuid(prefix) {
        // randomUUID needs a secure context; plain-HTTP LAN pages still have getRandomValues.
        var id;
        if (window.crypto && typeof window.crypto.randomUUID === "function") {
            id = window.crypto.randomUUID();
        } else {
            var bytes = new Uint8Array(16);
            window.crypto.getRandomValues(bytes);
            id = Array.prototype.map.call(bytes, function (value) {
                return ("0" + value.toString(16)).slice(-2);
            }).join("");
        }
        return (prefix || "chat") + "-" + id;
    }

    function chatDefaultUserId() {
        var key = "autoyou.admin.chat.user";
        var value = "";
        try { value = localStorage.getItem(key) || ""; } catch (error) {}
        if (!value) {
            value = "admin-web-user";
            try { localStorage.setItem(key, value); } catch (error) {}
        }
        return value;
    }

    // The owner, as the admin page presents them everywhere: the sidebar's
    // profile name and photo. The chat user id above is only a history key.
    function chatSelfProfile() {
        var admin = getByPath(state.bootstrap, "admin", {});
        var viewer = state.chat.viewer || {};
        return {
            name: firstNonBlank([getByPath(admin, "server_name", ""), viewer.name], "AutoYou-Server"),
            avatarUrl: String(getByPath(admin, "avatar_url", "") || ""),
            avatarUserId: String(admin.avatar_user_id || admin.server_id || ""),
            surfaceLabel: String(viewer.surface_label || "This computer"),
            deviceName: String(viewer.device_name || ""),
            userId: state.chat.userId || chatDefaultUserId()
        };
    }

    function chatInitials(value) {
        var words = String(value || "").replace(/['’]/g, "").replace(/[^A-Za-z0-9]+/g, " ").trim().split(" ").filter(Boolean);
        if (!words.length) return "?";
        return (words.length === 1 ? words[0].slice(0, 2) : words[0].charAt(0) + words[1].charAt(0)).toUpperCase();
    }

    // Who a conversation is with. The server decides it from the owner id it
    // assigned; the fallback only covers servers from before identities.
    function chatIdentityFor(item) {
        var identity = item && item.identity;
        if (identity && identity.kind) return identity;
        if (!item || item.user_id === chatDefaultUserId()) {
            return { kind: "self", name: chatSelfProfile().name, detail: "You · Admin page", is_self: true };
        }
        return { kind: "device", name: item.origin || "Paired device", detail: "", is_self: false };
    }

    function chatIdentityLine(identity) {
        return identity.is_self ? String(identity.detail || "You") : [identity.name, identity.detail].filter(Boolean).join(" · ");
    }

    function chatFaceMarkup(identity, size) {
        if (identity && identity.is_self) {
            var self = chatSelfProfile();
            var photo = self.avatarUrl ? adminProfileImageUrl(self.avatarUserId, self.avatarUrl) : "";
            return "<span class=\"ayu-chat-face ayu-chat-face-" + size + " is-self" + (photo ? " has-image" : "") + "\" aria-hidden=\"true\">" + (photo ? "<img data-admin-profile-image src=\"" + escapeHtml(photo) + "\" alt=\"\">" : escapeHtml(avatarText(self.name))) + "</span>";
        }
        var kind = String((identity && identity.kind) || "device");
        return "<span class=\"ayu-chat-face ayu-chat-face-" + size + " kind-" + escapeHtml(kind) + "\" aria-hidden=\"true\">" + escapeHtml(kind === "room" ? "#" : chatInitials(identity && identity.name)) + "</span>";
    }

    function chatSelfCardMarkup() {
        var self = chatSelfProfile();
        var context = ["You", self.surfaceLabel, self.deviceName].filter(Boolean).join(" · ");
        return "<div class=\"ayu-chat-identity\" title=\"" + escapeHtml(context + ". Chats you start here are saved in history as " + self.userId + ".") + "\">" + chatFaceMarkup({ is_self: true }, "card") + "<span class=\"ayu-chat-identity-copy\"><small>" + escapeHtml(context) + "</small><strong>" + escapeHtml(self.name) + "</strong></span></div>";
    }

    function chatKindForMime(mimetype) {
        var value = String(mimetype || "").toLowerCase();
        if (value.indexOf("image/") === 0) return "image";
        if (value.indexOf("video/") === 0) return "video";
        if (value.indexOf("audio/") === 0) return "audio";
        return "file";
    }

    function chatAttachmentLabel(attachment) {
        return String((attachment || {}).filename || "attachment");
    }

    var chatTrackedObjectUrls = [];

    function chatTrackObjectUrl(url) {
        if (url && chatTrackedObjectUrls.indexOf(url) === -1) {
            chatTrackedObjectUrls.push(url);
        }
        return url;
    }

    function chatRevokeAttachmentUrl(attachment) {
        var url = attachment && attachment.previewUrl;
        if (!url) return;
        try {
            if (window.URL && typeof URL.revokeObjectURL === "function") {
                URL.revokeObjectURL(url);
            }
        } catch (error) {}
        var idx = chatTrackedObjectUrls.indexOf(url);
        if (idx >= 0) chatTrackedObjectUrls.splice(idx, 1);
        try { delete attachment.previewUrl; } catch (error) {}
    }

    function chatRevokeAttachmentUrls(list) {
        (list || []).forEach(chatRevokeAttachmentUrl);
    }

    function chatReadFile(file) {
        return new Promise(function (resolve, reject) {
            var reader = new FileReader();
            var previewUrl = "";
            try {
                if (typeof window !== "undefined" && window.URL && typeof URL.createObjectURL === "function") {
                    previewUrl = chatTrackObjectUrl(URL.createObjectURL(file));
                }
            } catch (error) {
                previewUrl = "";
            }
            reader.onload = function () {
                var result = String(reader.result || "");
                var comma = result.indexOf(",");
                var kind = chatKindForMime(file.type);
                resolve({
                    filename: file.name || "attachment",
                    mimetype: file.type || "application/octet-stream",
                    data: comma >= 0 ? result.slice(comma + 1) : result,
                    previewUrl: previewUrl,
                    size_bytes: file.size || 0,
                    kind: kind,
                    meta: { platform: "admin-web", kind: kind }
                });
            };
            reader.onerror = function () {
                if (previewUrl) chatRevokeAttachmentUrl({ previewUrl: previewUrl });
                reject(new Error("Could not read " + (file.name || "the selected file") + "."));
            };
            reader.readAsDataURL(file);
        });
    }

    function chatDataUrl(attachment) {
        if (!attachment) return "";
        if (attachment.previewUrl) return attachment.previewUrl;
        if (!attachment.data) return "";
        return "data:" + String(attachment.mimetype || "application/octet-stream") + ";base64," + attachment.data;
    }

    var CHAT_MEDIA_SOURCE_LABELS = {
        voice_note: "Voice note",
        voice_reply: "Spoken reply",
        media_reply: "Created by AutoYou",
        voice_call: "Voice call clip",
        upload: "Uploaded clip"
    };

    function chatMediaUrl(item, download) {
        var url = String((item || {}).url || "");
        if (!url || url.indexOf("/api/chat/") !== 0) return "";
        return download ? url + (url.indexOf("?") >= 0 ? "&" : "?") + "download=1" : url;
    }

    function chatAttachmentMarkup(attachment, removableIndex) {
        var item = attachment || {};
        var kind = String(item.kind || chatKindForMime(item.mimetype));
        var serverUrl = item.available === false ? "" : chatMediaUrl(item, false);
        var source = item.previewUrl || serverUrl || (item.data ? chatDataUrl(item) : "");
        var preview = "";
        if (source && kind === "image") {
            preview = "<a class=\"ayu-chat-attachment-link\" href=\"" + escapeHtml(source) + "\" target=\"_blank\" rel=\"noopener\"><img class=\"ayu-chat-attachment-preview\" src=\"" + escapeHtml(source) + "\" alt=\"" + escapeHtml(chatAttachmentLabel(item)) + "\" loading=\"lazy\"></a>";
        } else if (source && kind === "audio") {
            preview = "<audio class=\"ayu-chat-audio\" controls preload=\"" + (item.data ? "metadata" : "none") + "\" src=\"" + escapeHtml(source) + "\"></audio>";
        } else if (source && kind === "video") {
            preview = "<video class=\"ayu-chat-video\" controls preload=\"none\" src=\"" + escapeHtml(source) + "\"></video>";
        }
        var sourceLabel = CHAT_MEDIA_SOURCE_LABELS[String(item.source || "")] || "";
        var meta = [sourceLabel, formatByteSize(item.size_bytes || item.sizeBytes || 0)].filter(Boolean).join(" · ");
        var transcript = item.transcript && item.source !== "voice_reply" ? "<q class=\"ayu-chat-attachment-transcript\">" + escapeHtml(String(item.transcript).slice(0, 280)) + "</q>" : "";
        var download = serverUrl ? "<a class=\"ayu-chat-attachment-download\" href=\"" + escapeHtml(chatMediaUrl(item, true)) + "\" download=\"" + escapeHtml(chatAttachmentLabel(item)) + "\" aria-label=\"Download " + escapeHtml(chatAttachmentLabel(item)) + "\" title=\"Download\">" + icon("download") + "</a>" : "";
        var missing = item.available === false ? "<small class=\"ayu-chat-attachment-missing\">Only the name was kept on this server</small>" : "";
        var remove = removableIndex === undefined || removableIndex === null ? "" : "<button type=\"button\" class=\"ayu-chat-attachment-remove\" data-action=\"chat-discard-attachment:" + removableIndex + "\" aria-label=\"Remove " + escapeHtml(chatAttachmentLabel(item)) + "\">×</button>";
        return "<div class=\"ayu-chat-attachment\"><div class=\"ayu-chat-attachment-icon\">" + icon(kind === "audio" ? "mic" : (kind === "video" ? "video" : (kind === "image" ? "page" : "file"))) + "</div><div class=\"ayu-chat-attachment-copy\"><strong>" + escapeHtml(chatAttachmentLabel(item)) + "</strong><small>" + escapeHtml(meta) + "</small>" + missing + transcript + preview + "</div>" + download + remove + "</div>";
    }

    function chatMessageMarkup(message) {
        var item = message || {};
        var role = item.role === "user" ? "user" : "assistant";
        var attachments = Array.isArray(item.attachments) ? item.attachments : [];
        var body = String(item.content || "").trim();
        var attachmentHtml = attachments.map(function (attachment) { return chatAttachmentMarkup(attachment); }).join("");
        var timestamp = item.timestamp ? formatTimestamp(item.timestamp) : "";
        // The owner's turns read as theirs even inside someone else's
        // conversation; everyone else keeps their own name and face.
        var counterpart = chatThreadIdentity();
        var mine = role === "user" && (counterpart.is_self || item.author === "self");
        // An answer the owner gave the device in person, not one AutoYou wrote.
        var human = role === "assistant" && item.human === true;
        var face = role === "user" ? chatFaceMarkup(mine ? { is_self: true } : counterpart, "message") : (human ? chatFaceMarkup({ is_self: true }, "message") : "<div class=\"ayu-chat-avatar\">AI</div>");
        var authorName = role === "user" ? (mine ? "You" : counterpart.name) : (human ? "You · sent to the device" : "AutoYou");
        return "<article class=\"ayu-chat-message " + role + (role === "user" && !mine ? " from-other" : "") + "\">" + face + "<div class=\"ayu-chat-message-body\"><div class=\"ayu-chat-message-meta\"><strong>" + escapeHtml(authorName) + "</strong>" + (timestamp ? "<span>" + escapeHtml(timestamp) + "</span>" : "") + "</div>" + (body ? "<div class=\"ayu-chat-bubble\"><p>" + escapeHtml(body).replace(/\n/g, "<br>") + "</p>" + attachmentHtml + "</div>" : attachmentHtml) + (item.requestId ? chatTurnStatusMarkup(item) : ((item.pending ? "<small class=\"ayu-chat-pending\">Sending…</small>" : "") + (item.failed ? "<small class=\"ayu-chat-error\">Could not send</small>" : ""))) + "</div></article>";
    }

    function chatThreadIdentity() {
        return chatIdentityFor(state.chat.selected);
    }

    function chatVisibleSessions() {
        var query = String(state.chat.search || "").trim().toLowerCase();
        var filter = state.chat.filter || "all";
        return (state.chat.sessions || []).filter(function (item) {
            var identity = chatIdentityFor(item);
            var haystack = [item.title, item.auto_title, item.preview, item.origin, identity.name, identity.detail, item.user_id, item.session_id].join(" ").toLowerCase();
            if (query && haystack.indexOf(query) < 0) return false;
            if (filter === "voice" && !item.has_voice) return false;
            if (filter === "files" && !item.has_files) return false;
            if (filter === "training" && !item.has_training) return false;
            return true;
        });
    }

    function chatEmptyHistoryMarkup() {
        var filter = state.chat.filter || "all";
        var copy = {
            all: ["No conversations yet", "Start a chat, attach a file, or begin a voice note."],
            voice: ["No voice conversations", "Voice calls, voice notes, and spoken replies from any device appear here."],
            files: ["No conversations with files", "Photos, documents, and files sent from any device appear here."],
            training: ["No linked training clips", "With voice-training capture on in Speech settings, clips from calls appear here."]
        }[filter] || ["No conversations yet", ""];
        if (String(state.chat.search || "").trim()) copy = ["No matches", "Try a different name, message, or device."];
        return "<div class=\"ayu-chat-history-empty\"><span>⌁</span><strong>" + escapeHtml(copy[0]) + "</strong><p>" + escapeHtml(copy[1]) + "</p></div>";
    }

    function chatTrainingLibraryRow() {
        var summary = state.chat.trainingSummary || {};
        var count = Number(summary.count || 0);
        if (!count && state.chat.filter !== "training") return "";
        var active = state.chat.view === "training";
        var detail = count
            ? count + " clip" + (count === 1 ? "" : "s") + (summary.unlinked_count ? " · " + summary.unlinked_count + " not linked to a chat" : "")
            : (summary.capture_enabled ? "Capture is on · no clips yet" : "Capture is off in Speech settings");
        return "<button type=\"button\" class=\"ayu-chat-session-row ayu-chat-training-row" + (active ? " active" : "") + "\" data-action=\"chat-open-training\"><span class=\"ayu-chat-session-glyph\">" + icon("wave") + "</span><span class=\"ayu-chat-session-copy\"><strong>Voice training clips</strong><small>" + escapeHtml(detail) + "</small></span></button>";
    }

    function chatSessionBadges(item) {
        var badges = [];
        if (item.voice_count || item.has_voice) badges.push("<span class=\"ayu-chat-session-flag\" title=\"Voice\">" + icon("mic") + (item.voice_count ? escapeHtml(String(item.voice_count)) : "") + "</span>");
        if (item.file_count || item.has_files) badges.push("<span class=\"ayu-chat-session-flag\" title=\"Files\">" + icon("file") + (item.file_count ? escapeHtml(String(item.file_count)) : "") + "</span>");
        if (item.training_count) badges.push("<span class=\"ayu-chat-session-flag\" title=\"Voice training clips\">" + icon("wave") + escapeHtml(String(item.training_count)) + "</span>");
        return badges.join("");
    }

    function chatSessionListMarkup() {
        var sessions = chatVisibleSessions();
        var library = chatTrainingLibraryRow();
        if (!sessions.length) {
            return (library ? "<div class=\"ayu-chat-history-group\">" + library + "</div>" : "") + chatEmptyHistoryMarkup();
        }
        var groups = {};
        sessions.forEach(function (item) {
            var date = String(item.last_activity || item.created_at || "").slice(0, 10) || "Earlier";
            (groups[date] = groups[date] || []).push(item);
        });
        return (library ? "<div class=\"ayu-chat-history-group\">" + library + "</div>" : "") + Object.keys(groups).map(function (date) {
            var rows = groups[date].map(function (item) {
                var selected = state.chat.view !== "training" && state.chat.selected && state.chat.selected.session_id === item.session_id && state.chat.selected.user_id === item.user_id;
                var ids = " data-user-id=\"" + escapeHtml(item.user_id) + "\" data-session-id=\"" + escapeHtml(item.session_id) + "\"";
                var identity = chatIdentityFor(item);
                var subtitle = [chatIdentityLine(identity), item.custom_title && item.auto_title && item.auto_title !== item.title ? "“" + item.auto_title + "”" : ""].filter(Boolean).join(" · ");
                return "<div class=\"ayu-chat-session-item" + (selected ? " active" : "") + "\"><button type=\"button\" class=\"ayu-chat-session-row" + (selected ? " active" : "") + (identity.is_self ? " is-self" : "") + "\" data-action=\"chat-open-session\" data-identity-kind=\"" + escapeHtml(identity.kind) + "\"" + ids + ">" + chatFaceMarkup(identity, "row") + "<span class=\"ayu-chat-session-copy\"><strong>" + escapeHtml(item.title || "Conversation") + (item.custom_title ? "<span class=\"ayu-chat-session-named\" title=\"Named on this server\">" + icon("edit") + "</span>" : "") + "</strong><small>" + escapeHtml(item.preview || "No preview") + "</small><em>" + escapeHtml(subtitle || item.user_id || "") + "</em><span class=\"ayu-chat-session-flags\">" + chatSessionBadges(item) + "</span></span><span class=\"ayu-chat-session-count\">" + escapeHtml(String(item.message_count || 0)) + "</span></button><button type=\"button\" class=\"ayu-chat-session-rename\" data-action=\"chat-rename-session\"" + ids + " aria-label=\"Rename " + escapeHtml(item.title || "conversation") + "\" title=\"Rename\">" + icon("edit") + "</button></div>";
            }).join("");
            return "<div class=\"ayu-chat-history-group\"><div class=\"ayu-chat-history-group-label\">" + escapeHtml(date) + "</div>" + rows + "</div>";
        }).join("");
    }

    async function ensureChatData(force) {
        if (state.chat.loading) return;
        if (!state.chat.userId) state.chat.userId = chatDefaultUserId();
        if (!force && state.chat.loaded) return;
        state.chat.loading = true;
        renderApp({ passive: true });
        try {
            var response = await requestJson("/api/chat/sessions?limit=100");
            state.chat.sessions = Array.isArray(response && response.sessions) ? response.sessions : [];
            state.chat.viewer = (response && response.viewer) || state.chat.viewer;
            state.chat.trainingSummary = (response && response.voice_training) || null;
            if (state.chat.selected) {
                var fresh = state.chat.sessions.find(function (item) { return item.user_id === state.chat.selected.user_id && item.session_id === state.chat.selected.session_id; });
                if (fresh) state.chat.selected = Object.assign({}, state.chat.selected, fresh);
            }
            state.chat.loaded = true;
            assistantLoadStatus(false).catch(function () {});
        } catch (error) {
            setNotice("error", error.message || "Chat history is unavailable.");
        } finally {
            state.chat.loading = false;
            renderApp({ passive: true });
        }
    }

    async function loadChatSession(userId, sessionId) {
        state.chat.loading = true;
        state.chat.view = "thread";
        state.chat.renaming = false;
        state.chat.pendingTitle = "";
        state.chat.userId = userId || chatDefaultUserId();
        state.chat.sessionId = sessionId || "";
        var requestedUser = state.chat.userId, requestedSession = state.chat.sessionId;
        state.chat.mobileHistoryOpen = false;
        state.chat.messages = [];
        state.chat.files = [];
        state.chat.training = [];
        renderApp();
        try {
            var response = await requestJson("/api/chat/session?user_id=" + encodeURIComponent(state.chat.userId) + "&session_id=" + encodeURIComponent(state.chat.sessionId));
            if (state.chat.userId !== requestedUser || state.chat.sessionId !== requestedSession) return;
            var pendingTurns = chatConversationTurns(requestedUser, requestedSession);
            state.chat.messages = pendingTurns.length ? pendingTurns[0].messages : (Array.isArray(response && response.messages) ? response.messages : []);
            state.chat.files = Array.isArray(response && response.files) ? response.files : [];
            state.chat.training = Array.isArray(response && response.voice_training) ? response.voice_training : [];
            var listed = (state.chat.sessions || []).find(function (item) { return item.user_id === state.chat.userId && item.session_id === state.chat.sessionId; });
            state.chat.selected = Object.assign({ user_id: state.chat.userId, session_id: state.chat.sessionId, title: "Conversation" }, listed || {}, {
                title: (response && response.title) || (listed && listed.title) || "Conversation",
                auto_title: (response && response.auto_title) || (listed && listed.auto_title) || "",
                custom_title: Boolean(response && response.custom_title),
                identity: (listed && listed.identity) || (response && response.identity) || null
            });
        } catch (error) {
            setNotice("error", error.message || "Conversation could not be opened.");
        } finally {
            if (state.chat.userId === requestedUser && state.chat.sessionId === requestedSession) {
                state.chat.loading = false;
                renderApp();
            }
        }
    }

    var chatFollowUpsLoading = false;
    async function refreshChatFollowUps() {
        var chat = state.chat;
        if (chatFollowUpsLoading || document.hidden || state.screen !== "chat" || chat.view === "training"
            || chat.loading || !chat.sessionId || chatConversationTurns(chat.userId, chat.sessionId).length || hasActiveTextSelection()) return;
        var user = chat.userId, session = chat.sessionId;
        chatFollowUpsLoading = true;
        try {
            var response = await requestJson("/api/chat/session?user_id=" + encodeURIComponent(user) + "&session_id=" + encodeURIComponent(session));
            if (state.screen !== "chat" || chat.userId !== user || chat.sessionId !== session
                || chatConversationTurns(user, session).length) return;
            var messages = Array.isArray(response.messages) ? response.messages : [];
            var files = Array.isArray(response.files) ? response.files : [];
            if (JSON.stringify(messages) === JSON.stringify(chat.messages) && JSON.stringify(files) === JSON.stringify(chat.files)) return;
            var previousMessages = chat.messages.map(chatMessageMarkup);
            var previousFiles = chatFilesPanelMarkup();
            var previousHeading = chatThreadHeadMarkup(getByPath(state.bootstrap, "admin.server_name", "AutoYou-Server"));
            chat.messages = messages;
            chat.files = files;
            var messageMarkup = messages.map(chatMessageMarkup);
            var fileMarkup = chatFilesPanelMarkup();
            var transcript = root.querySelector('[data-role="chat-messages"]');
            if (transcript) {
                var scroller = transcript.closest(".ayu-chat-transcript");
                var atBottom = scroller && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
                var articles = transcript.querySelectorAll("article.ayu-chat-message");
                var appendOnly = previousMessages.length && articles.length === previousMessages.length
                    && previousMessages.every(function (markup, index) { return markup === messageMarkup[index]; });
                if (appendOnly) {
                    var panel = transcript.querySelector(".ayu-chat-files");
                    if (previousFiles !== fileMarkup) {
                        if (panel) panel.outerHTML = fileMarkup;
                        else if (fileMarkup) transcript.insertAdjacentHTML("afterbegin", fileMarkup);
                    }
                    transcript.insertAdjacentHTML("beforeend", messageMarkup.slice(previousMessages.length).join(""));
                } else {
                    transcript.innerHTML = fileMarkup + messageMarkup.join("");
                }
                if (atBottom) scroller.scrollTop = scroller.scrollHeight;
            }
            var heading = root.querySelector(".ayu-chat-thread-head");
            var headingMarkup = chatThreadHeadMarkup(getByPath(state.bootstrap, "admin.server_name", "AutoYou-Server"));
            if (heading && !chat.renaming) heading.outerHTML = headingMarkup;
            // Align only the regions patched above, so a later passive render
            // does not remount the transcript and stop an existing player.
            var previousTranscript = previousFiles + previousMessages.join("");
            if (previousTranscript && renderState.markup && renderState.markup.indexOf(previousTranscript) !== -1) {
                renderState.markup = renderState.markup.replace(previousTranscript, fileMarkup + messageMarkup.join(""));
                if (!chat.renaming) renderState.markup = renderState.markup.replace(previousHeading, headingMarkup);
            } else {
                renderState.markup = null;
            }
        } catch (_) {
            // A transient poll failure must leave the draft and transcript intact.
        } finally {
            chatFollowUpsLoading = false;
        }
    }

    function syncChatFollowUpPolling() {
        if (state.screen !== "chat") {
            if (liveIntervals.chatFollowUps) window.clearInterval(liveIntervals.chatFollowUps);
            liveIntervals.chatFollowUps = null;
        } else if (!liveIntervals.chatFollowUps) {
            liveIntervals.chatFollowUps = window.setInterval(refreshChatFollowUps, 3000);
        }
    }

    async function loadChatTrainingLibrary() {
        state.chat.view = "training";
        state.chat.renaming = false;
        state.chat.loading = true;
        renderApp();
        try {
            state.chat.trainingLibrary = await requestJson("/api/chat/voice-training?limit=300");
        } catch (error) {
            setNotice("error", error.message || "Voice training clips are unavailable.");
        } finally {
            state.chat.loading = false;
            renderApp();
        }
    }

    function chatStartRename() {
        if (state.chat.view === "training") return;
        state.chat.renaming = true;
        state.chat.titleDraft = state.chat.selected ? String(state.chat.selected.title || "") : String(state.chat.pendingTitle || "");
        renderApp();
        window.setTimeout(function () {
            var input = root && root.querySelector("[data-role=\"chat-title-input\"]");
            if (input) { input.focus(); input.select(); }
        }, 0);
    }

    function chatCancelRename() {
        state.chat.renaming = false;
        state.chat.titleDraft = "";
        renderApp();
    }

    async function chatSaveTitle(useAutomatic) {
        var input = root && root.querySelector("[data-role=\"chat-title-input\"]");
        var title = useAutomatic ? "" : String(input ? input.value : state.chat.titleDraft || "").replace(/\s+/g, " ").trim().slice(0, 120);
        if (!state.chat.selected) {
            // Not on the server yet: the name is saved with the first message.
            state.chat.pendingTitle = title;
            state.chat.renaming = false;
            renderApp();
            return;
        }
        var target = state.chat.selected;
        var response = await postJson("/api/chat/session/title", { user_id: target.user_id, session_id: target.session_id, title: title });
        var applied = {
            title: response.title || target.auto_title || "Conversation",
            custom_title: Boolean(response.custom_title)
        };
        state.chat.selected = Object.assign({}, target, applied);
        state.chat.sessions = (state.chat.sessions || []).map(function (item) {
            return item.user_id === target.user_id && item.session_id === target.session_id
                ? Object.assign({}, item, applied, { title: response.title || item.auto_title || "Conversation" })
                : item;
        });
        state.chat.renaming = false;
        state.chat.titleDraft = "";
        setNotice("success", applied.custom_title ? "Conversation renamed on this server." : "Automatic name restored.");
    }

    function chatNewConversation() {
        state.chat.userId = chatDefaultUserId();
        state.chat.sessionId = chatUuid("admin-chat");
        state.chat.selected = null;
        state.chat.view = "thread";
        state.chat.renaming = false;
        state.chat.pendingTitle = "";
        state.chat.messages = [];
        state.chat.files = [];
        state.chat.training = [];
        state.chat.composer = "";
        chatRevokeAttachmentUrls(state.chat.attachments);
        state.chat.attachments = [];
        renderApp();
        window.setTimeout(function () {
            var input = root && root.querySelector("[data-role=\"chat-input\"]");
            if (input) input.focus();
        }, 0);
    }

    async function chatReadSelectedFiles(files) {
        var selected = Array.prototype.slice.call(files || []);
        var accepted = [];
        // Files travel inside the chat request, so the browser must hold them in memory.
        var maxFileBytes = 25 * 1024 * 1024;
        for (var index = 0; index < selected.length; index += 1) {
            if (selected[index].size > maxFileBytes) {
                setNotice("error", selected[index].name + " is larger than the 25 MB browser limit.");
                continue;
            }
            accepted.push(await chatReadFile(selected[index]));
        }
        state.chat.attachments = state.chat.attachments.concat(accepted);
        renderApp();
    }

    function chatRecorderMime() {
        var candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
        for (var index = 0; index < candidates.length; index += 1) {
            if (!window.MediaRecorder || !MediaRecorder.isTypeSupported || MediaRecorder.isTypeSupported(candidates[index])) return candidates[index];
        }
        return "";
    }

    async function chatToggleRecording() {
        if (state.chat.recording && state.chat.recording.phase === "recording") {
            state.chat.recording.phase = "stopping";
            try { state.chat.recording.recorder.stop(); } catch (error) {}
            renderApp();
            return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
            setNotice("error", "This browser cannot record voice notes.");
            return;
        }
        try {
            var stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            var mime = chatRecorderMime();
            var recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
            var recording = { phase: "recording", startedAt: Date.now(), recorder: recorder, stream: stream, chunks: [] };
            state.chat.recording = recording;
            recorder.ondataavailable = function (event) { if (event.data && event.data.size) recording.chunks.push(event.data); };
            recorder.onstop = function () {
                var blob = new Blob(recording.chunks, { type: recorder.mimeType || mime || "audio/webm" });
                stream.getTracks().forEach(function (track) { track.stop(); });
                var file = new File([blob], "voice-note." + (blob.type.indexOf("ogg") >= 0 ? "ogg" : "webm"), { type: blob.type || "audio/webm" });
                chatReadFile(file).then(function (attachment) {
                    attachment.kind = "audio";
                    attachment.meta.kind = "audio";
                    attachment.duration_seconds = Math.max(1, Math.round((Date.now() - recording.startedAt) / 1000));
                    state.chat.attachments.push(attachment);
                    state.chat.recording = null;
                    renderApp();
                }).catch(function (error) {
                    state.chat.recording = null;
                    setNotice("error", error.message || "Voice note could not be saved.");
                    renderApp();
                });
            };
            recorder.start(250);
            renderApp();
        } catch (error) {
            setNotice("error", error.name === "NotAllowedError" ? "Microphone access was blocked." : (error.message || "Voice note could not start."));
        }
    }

    function chatSendCallControl(payload) {
        var call = state.chat.call;
        if (!call.dataChannel || call.dataChannel.readyState !== "open") return false;
        var envelope = {
            header: {
                message_id: chatUuid("message"),
                message_type: "voice_call_control",
                timestamp: Date.now() / 1000,
                session_id: call.sessionId,
                user_id: state.chat.userId || chatDefaultUserId()
            },
            payload: Object.assign({ platform: "admin-web", timestamp_ms: Date.now() }, payload || {})
        };
        call.dataChannel.send(JSON.stringify(envelope));
        return true;
    }

    function chatSendChunkAck(frame) {
        var info = frame && frame.chunk_info;
        if (!info) return;
        var call = state.chat.call;
        if (!call.dataChannel || call.dataChannel.readyState !== "open") return;
        call.dataChannel.send(JSON.stringify({
            header: { message_id: chatUuid("ack"), message_type: "chunk_ack", timestamp: Date.now() / 1000, session_id: call.sessionId, user_id: state.chat.userId || chatDefaultUserId() },
            payload: { chunk_id: info.chunk_id, chunk_index: info.chunk_index, total_chunks: info.total_chunks, checksum: info.checksum, original_message_id: (frame.payload || {}).original_message_id }
        }));
    }

    function chatBase64Bytes(value) {
        var raw = atob(String(value || ""));
        var bytes = new Uint8Array(raw.length);
        for (var index = 0; index < raw.length; index += 1) bytes[index] = raw.charCodeAt(index);
        return bytes;
    }

    function chatHandleCallFrame(frame) {
        if (!frame || !frame.header) return;
        var type = frame.header.message_type;
        if (type === "ping") {
            var pingCall = state.chat.call;
            if (pingCall.dataChannel && pingCall.dataChannel.readyState === "open") {
                pingCall.dataChannel.send(JSON.stringify({ header: { message_id: chatUuid("pong"), message_type: "pong", timestamp: Date.now() / 1000, session_id: pingCall.sessionId, user_id: state.chat.userId || chatDefaultUserId() }, payload: { ping_id: frame.header.message_id, fallback_text: "Pong" } }));
            }
            return;
        }
        if (type === "chunk") {
            chatSendChunkAck(frame);
            var info = frame.chunk_info;
            var chunk = frame.payload && frame.payload.chunk_data_b64;
            if (!info || !chunk) return;
            var chunks = state.chat.call.chunks[info.chunk_id] || { parts: [], total: Number(info.total_chunks || 0) };
            chunks.parts[Number(info.chunk_index)] = chunk;
            state.chat.call.chunks[info.chunk_id] = chunks;
            if (chunks.parts.filter(Boolean).length === chunks.total) {
                var decodedParts = chunks.parts.map(chatBase64Bytes);
                var totalBytes = decodedParts.reduce(function (sum, arr) { return sum + arr.length; }, 0);
                var merged = new Uint8Array(totalBytes);
                var offset = 0;
                decodedParts.forEach(function (arr) {
                    merged.set(arr, offset);
                    offset += arr.length;
                });
                delete state.chat.call.chunks[info.chunk_id];
                try {
                    chatHandleCallFrame(JSON.parse(new TextDecoder().decode(merged)));
                } catch (error) {}
            }
            return;
        }
        if (type === "voice_call_control") {
            var payload = frame.payload || {};
            var event = String(payload.event || "").toLowerCase();
            chatCallAssistantEvent(event, payload);
            if (event === "readiness") {
                state.chat.call.readiness = String(payload.state || "unknown");
                state.chat.call.status = String(payload.detail || "Voice pipeline status updated.");
            }
            renderApp({ passive: true });
            return;
        }
        if (type === "chat") {
            var chatPayload = frame.payload || {};
            var metadata = chatPayload.metadata || {};
            var fromUser = Boolean(metadata.is_from_user || metadata.is_transcription || (frame.header.session_id && frame.header.session_id === frame.header.user_id));
            state.chat.messages.push({ role: fromUser ? "user" : "assistant", author: fromUser ? "self" : "", content: String(chatPayload.message || chatPayload.text || ""), timestamp: Number(frame.header.timestamp || 0) * 1000, attachments: Array.isArray(chatPayload.context) ? chatPayload.context.reduce(function (all, group) { return all.concat(group.attachments || []); }, []) : [] });
            renderApp({ passive: true });
        }
    }

    async function startAdminCall() {
        var call = state.chat.call;
        if (call.phase !== "idle") return;
        if (!window.RTCPeerConnection || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            setNotice("error", "This browser does not support voice calls.");
            return;
        }
        state.chat.userId = state.chat.userId || chatDefaultUserId();
        call.phase = "starting";
        call.status = "Requesting microphone…";
        call.readiness = "warming";
        call.sessionId = chatUuid("admin-call");
        renderApp();
        try {
            var stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
            var pc = new RTCPeerConnection({ iceServers: [] });
            var dataChannel = pc.createDataChannel("chat", { ordered: true });
            call.localStream = stream;
            call.pc = pc;
            call.dataChannel = dataChannel;
            stream.getAudioTracks().forEach(function (track) { pc.addTrack(track, stream); });
            pc.ontrack = function (event) {
                call.remoteStream = event.streams && event.streams[0] ? event.streams[0] : call.remoteStream;
                var audio = root && root.querySelector("[data-role=\"chat-call-audio\"]");
                if (audio && call.remoteStream) audio.srcObject = call.remoteStream;
            };
            pc.onconnectionstatechange = function () {
                if (["failed", "disconnected", "closed"].indexOf(pc.connectionState) >= 0 && call.phase !== "idle") {
                    call.status = "Voice call disconnected.";
                    endAdminCall(false).catch(function () {});
                }
                renderApp({ passive: true });
            };
            dataChannel.onopen = function () {
                call.phase = "active";
                call.status = "Connected · waiting for voice pipeline";
                chatSendCallControl({ event: "call_state", active: true });
                renderApp({ passive: true });
            };
            dataChannel.onmessage = function (event) {
                try { chatHandleCallFrame(JSON.parse(typeof event.data === "string" ? event.data : "")); } catch (error) {}
            };
            dataChannel.onclose = function () { if (call.phase !== "idle") endAdminCall(false).catch(function () {}); };
            var offer = await pc.createOffer();
            await pc.setLocalDescription(offer);
            await new Promise(function (resolve) {
                if (pc.iceGatheringState === "complete") return resolve();
                var timer = window.setTimeout(resolve, 5000);
                pc.onicegatheringstatechange = function () {
                    if (pc.iceGatheringState === "complete") { window.clearTimeout(timer); resolve(); }
                };
            });
            var response = await postJson("/api/chat/call/offer", {
                session_id: call.sessionId,
                user_id: state.chat.userId,
                offer: { type: pc.localDescription.type, sdp: pc.localDescription.sdp, iceServers: [] }
            });
            await pc.setRemoteDescription(response.answer || response);
            call.status = "Secure voice link established.";
            renderApp({ passive: true });
        } catch (error) {
            call.status = error.message || "Voice call could not start.";
            await endAdminCall(true);
            setNotice("error", call.status);
        }
    }

    async function endAdminCall(notifyServer) {
        var call = state.chat.call;
        var callId = call.sessionId;
        if (call.dataChannel && call.dataChannel.readyState === "open" && notifyServer !== false) {
            try { chatSendCallControl({ event: "call_state", active: false }); } catch (error) {}
        }
        if (call.localStream) call.localStream.getTracks().forEach(function (track) { track.stop(); });
        if (call.pc) { try { call.pc.close(); } catch (error) {} }
        if (notifyServer !== false && callId) {
            try { await postJson("/api/chat/call/close", { session_id: callId, user_id: state.chat.userId || chatDefaultUserId() }); } catch (error) {}
        }
        state.chat.call = { phase: "idle", status: "Voice pipeline is waiting for a call.", readiness: "unknown", muted: false, sessionId: "", pc: null, dataChannel: null, localStream: null, remoteStream: null, chunks: {} };
        renderApp({ passive: true });
    }

    function renderChatCallCard() {
        var call = state.chat.call;
        if (call.phase === "idle") return "";
        var readinessTone = call.readiness === "ready" ? "green" : (call.readiness === "unavailable" ? "red" : "amber");
        return "<section class=\"ayu-chat-call-card\"><audio data-role=\"chat-call-audio\" autoplay></audio><div class=\"ayu-chat-call-orb\"><span></span><span></span><span></span></div><div class=\"ayu-chat-call-copy\"><span class=\"ayu-chat-eyebrow\">Voice call · microphone only</span><h2>Talk to AutoYou</h2><p>" + escapeHtml(call.status || "Connecting…") + "</p><div class=\"ayu-chat-call-status\">" + badge(String(call.readiness || "warming"), readinessTone) + "<span>STT + TTS stays on the server</span></div>" + chatCallAssistantMarkup() + "</div><div class=\"ayu-chat-call-controls\">" + button(call.muted ? "Unmute" : "Mute", "chat-call-mute", call.muted ? "secondary" : "ghost", "mic", "sm", "aria-pressed=\"" + String(Boolean(call.muted)) + "\"") + button("Stop talking", "chat-call-stop", "secondary", "stop", "sm") + button("End call", "chat-call-end", "danger", "close", "sm") + "</div></section>";
    }

    function chatTrainingClipMarkup(clip, showConversation) {
        var item = clip || {};
        var linked = item.session_id ? (state.chat.sessions || []).find(function (session) { return session.user_id === item.user_id && session.session_id === item.session_id; }) : null;
        var warnings = (item.quality_warnings || []).map(function (warning) { return badge(String(warning).replace(/_/g, " "), "amber"); }).join("");
        var status = item.training_eligible ? badge("Ready for training", "green") : "";
        var open = showConversation && item.session_id
            ? "<button type=\"button\" class=\"ayu-chat-clip-open\" data-action=\"chat-open-session\" data-user-id=\"" + escapeHtml(item.user_id) + "\" data-session-id=\"" + escapeHtml(item.session_id) + "\">" + escapeHtml(linked ? linked.title : "Open conversation") + "</button>"
            : (showConversation ? "<span class=\"ayu-chat-clip-unlinked\">Not linked to a conversation</span>" : "");
        var player = item.available === false
            ? "<small class=\"ayu-chat-attachment-missing\">Recording file is missing</small>"
            : "<audio class=\"ayu-chat-audio\" controls preload=\"none\" src=\"" + escapeHtml(chatMediaUrl(item, false)) + "\"></audio>";
        return "<article class=\"ayu-chat-clip\"><div class=\"ayu-chat-clip-head\"><span class=\"ayu-chat-attachment-icon\">" + icon("wave") + "</span><div><strong>" + escapeHtml(CHAT_MEDIA_SOURCE_LABELS[item.source] || "Voice clip") + "</strong><small>" + escapeHtml(formatTimestamp(item.timestamp)) + (item.duration_seconds ? " · " + escapeHtml(Number(item.duration_seconds).toFixed(1)) + "s" : "") + "</small></div>" + (item.available === false ? "" : "<a class=\"ayu-chat-attachment-download\" href=\"" + escapeHtml(chatMediaUrl(item, true)) + "\" download=\"" + escapeHtml(item.filename || "voice-clip.wav") + "\" title=\"Download\" aria-label=\"Download clip\">" + icon("download") + "</a>") + "</div>" + (item.transcript ? "<q class=\"ayu-chat-attachment-transcript\">" + escapeHtml(item.transcript) + "</q>" : "") + player + "<div class=\"ayu-chat-clip-meta\">" + status + warnings + open + "</div></article>";
    }

    function chatFilesPanelMarkup() {
        var chat = state.chat;
        var files = chat.files || [];
        var training = chat.training || [];
        var total = files.length + training.length;
        if (!total) return "";
        var audioFiles = files.filter(function (item) { return item.kind === "audio"; }).length;
        var otherFiles = files.length - audioFiles;
        var voiceCount = audioFiles + training.length;
        var summary = [
            voiceCount ? voiceCount + " voice" : "",
            otherFiles ? otherFiles + (otherFiles === 1 ? " file" : " files") : ""
        ].filter(Boolean).join(" · ");
        var body = chat.filesOpen
            ? "<div class=\"ayu-chat-files-body\">" + files.map(function (item) {
                return "<div class=\"ayu-chat-files-row\"><span class=\"ayu-chat-files-when\">" + escapeHtml(item.role === "assistant" ? "AutoYou" : "Sent") + " · " + escapeHtml(formatTimestamp(item.timestamp)) + "</span>" + chatAttachmentMarkup(item) + "</div>";
            }).join("") + (training.length ? "<div class=\"ayu-chat-files-subhead\">Voice training clips from this conversation</div>" + training.map(function (clip) { return chatTrainingClipMarkup(clip, false); }).join("") : "") + "</div>"
            : "";
        return "<section class=\"ayu-chat-files" + (chat.filesOpen ? " open" : "") + "\"><button type=\"button\" class=\"ayu-chat-files-toggle\" data-action=\"chat-files-toggle\" aria-expanded=\"" + String(Boolean(chat.filesOpen)) + "\">" + icon("file") + "<strong>Files &amp; voice</strong><span>" + escapeHtml(summary || String(total)) + "</span><em>" + (chat.filesOpen ? "Hide" : "Show all") + "</em></button>" + body + "</section>";
    }

    function chatTrainingLibraryMarkup() {
        var library = state.chat.trainingLibrary || {};
        var clips = Array.isArray(library.captures) ? library.captures : [];
        if (state.chat.loading && !clips.length) {
            return '<div class="ayu-chat-empty"><div class="ayu-spinner"></div><span>Loading voice training clips…</span></div>';
        }
        var intro = "<div class=\"ayu-chat-training-intro\">" + (library.capture_enabled
            ? badge("Capture on", "green") + "<span>Clear phrases from voice calls are kept for the Voice Training app. Clips spoken in a conversation link back to it.</span>"
            : badge("Capture off", "gray") + "<span>Turn on voice-training capture in Speech settings to collect clips from calls. Existing clips stay listed here.</span>") + "</div>";
        if (!clips.length) {
            return intro + '<div class="ayu-chat-empty"><span>No voice training clips yet.</span></div>';
        }
        return intro + clips.map(function (clip) { return chatTrainingClipMarkup(clip, true); }).join("");
    }

    function chatThreadHeadMarkup(serverName) {
        var chat = state.chat;
        if (chat.view === "training") {
            var library = chat.trainingLibrary || {};
            return '<header class="ayu-chat-thread-head"><div><span class="ayu-chat-eyebrow">Voice training</span><h2>Voice training clips</h2><p>' + escapeHtml(String(library.count || 0)) + ' clip' + (Number(library.count || 0) === 1 ? "" : "s") + ' on this server</p></div><div class="ayu-chat-thread-actions">' + button("Refresh", "chat-open-training", "ghost", "refresh", "sm") + '</div></header>';
        }
        var selected = chat.selected;
        var title = selected && selected.title ? selected.title : (chat.pendingTitle || serverName);
        var eyebrow = selected ? (chatIdentityLine(chatIdentityFor(selected)) || selected.origin || "Session") : (chat.pendingTitle ? "New conversation" : "Conversation");
        var sessionLine = chat.sessionId ? "SessionID " + escapeHtml(chat.sessionId) : "A fresh conversation will be saved automatically";
        if (selected && selected.custom_title && selected.auto_title && selected.auto_title !== selected.title) {
            sessionLine = "Started with “" + escapeHtml(selected.auto_title) + "” · " + sessionLine;
        }
        var threadBadge = chat.sessionId && chat.messages.length ? badge(String(chat.messages.length) + " messages", "blue") : badge("Private admin session", "gray");
        var heading;
        if (chat.renaming) {
            heading = '<div class="ayu-chat-title-form" role="group" aria-label="Rename conversation"><input data-role="chat-title-input" type="text" maxlength="120" value="' + escapeHtml(chat.titleDraft || "") + '" placeholder="' + escapeHtml((selected && selected.auto_title) || "Name this conversation") + '" aria-label="Conversation name"><div class="ayu-chat-title-actions">' + button("Save", "chat-title-save", "primary", "check", "sm") + button("Cancel", "chat-title-cancel", "ghost", "", "sm") + (selected && selected.custom_title ? button("Use automatic name", "chat-title-reset", "ghost", "refresh", "sm") : "") + '</div></div><p>Names stay on this server; connected devices keep their own.</p>';
        } else {
            heading = '<div class="ayu-chat-title-line"><h2>' + escapeHtml(title) + '</h2><button type="button" class="ayu-chat-title-edit" data-action="chat-title-edit" aria-label="Rename conversation" title="Rename conversation">' + icon("edit") + '</button></div><p>' + sessionLine + '</p>';
        }
        return '<header class="ayu-chat-thread-head"><div class="ayu-chat-thread-title"><span class="ayu-chat-eyebrow">' + escapeHtml(eyebrow) + '</span>' + heading + '</div><div class="ayu-chat-thread-actions">' + threadBadge + '</div></header>';
    }

    // <autoyou-wake-word-engine v1>
    // JavaScript port of shared/wake_word.py (model format 1). The parent repo's
    // tests/fixtures/wake_word/v1.json pins it to the Python reference; keep the
    // two in step. Feature recipe, DTW and window rules are documented there.
    var AutoYouWakeWord = (function () {
        var SR = 16000, FRAME = 400, HOP = 160, NFFT = 512, NMELS = 26, NMFCC = 12;
        var PRE = 0.97, LOW_HZ = 60, HIGH_HZ = 7600, LOG_FLOOR = 1e-10, COS_EPS = 1e-9;
        var SLACK = 6, EVAL_HOP = 5, SPEECH_DBFS = -48, MIN_SPEECH_RATIO = 0.3, REFRACTORY = 2.0;
        var MIN_THRESHOLD = 0.06, MAX_THRESHOLD = 0.32, BINS = NFFT / 2 + 1;
        var hamming = new Float64Array(FRAME);
        var index;
        for (index = 0; index < FRAME; index += 1) hamming[index] = 0.54 - 0.46 * Math.cos(2 * Math.PI * index / (FRAME - 1));
        function hzToMel(hz) { return 2595 * Math.log10(1 + hz / 700); }
        function melToHz(mel) { return 700 * (Math.pow(10, mel / 2595) - 1); }
        var melBank = (function () {
            var low = hzToMel(LOW_HZ), high = hzToMel(HIGH_HZ), edges = [], bank = [];
            for (var e = 0; e < NMELS + 2; e += 1) edges.push(melToHz(low + (high - low) * e / (NMELS + 1)));
            for (var m = 0; m < NMELS; m += 1) {
                var row = new Float64Array(BINS), left = edges[m], centre = edges[m + 1], right = edges[m + 2];
                for (var b = 0; b < BINS; b += 1) {
                    var hz = b * SR / NFFT;
                    row[b] = Math.max(0, Math.min((hz - left) / (centre - left), (right - hz) / (right - centre)));
                }
                bank.push(row);
            }
            return bank;
        })();
        var dct = (function () {
            var rows = [];
            for (var k = 1; k <= NMFCC; k += 1) {
                var row = new Float64Array(NMELS);
                for (var n = 0; n < NMELS; n += 1) row[n] = Math.sqrt(2 / NMELS) * Math.cos(Math.PI * k * (2 * n + 1) / (2 * NMELS));
                rows.push(row);
            }
            return rows;
        })();
        var bitReverse = new Uint16Array(NFFT), cosTable = new Float64Array(NFFT / 2), sinTable = new Float64Array(NFFT / 2);
        for (index = 0; index < NFFT; index += 1) {
            var reversed = 0;
            for (var bit = 0; bit < 9; bit += 1) reversed |= ((index >> bit) & 1) << (8 - bit);
            bitReverse[index] = reversed;
        }
        for (index = 0; index < NFFT / 2; index += 1) {
            cosTable[index] = Math.cos(2 * Math.PI * index / NFFT);
            sinTable[index] = Math.sin(2 * Math.PI * index / NFFT);
        }
        function powerSpectrum(frame, out) {
            var re = new Float64Array(NFFT), im = new Float64Array(NFFT), i;
            for (i = 0; i < FRAME; i += 1) re[bitReverse[i]] = frame[i];
            for (var size = 2; size <= NFFT; size *= 2) {
                var half = size / 2, step = NFFT / size;
                for (var start = 0; start < NFFT; start += size) {
                    for (var j = 0; j < half; j += 1) {
                        var k = j * step, a = start + j, b = a + half;
                        var tr = re[b] * cosTable[k] + im[b] * sinTable[k];
                        var ti = im[b] * cosTable[k] - re[b] * sinTable[k];
                        re[b] = re[a] - tr; im[b] = im[a] - ti;
                        re[a] += tr; im[a] += ti;
                    }
                }
            }
            for (i = 0; i < BINS; i += 1) out[i] = (re[i] * re[i] + im[i] * im[i]) / NFFT;
        }
        function centre(frames) {
            if (!frames.length) return frames;
            var mean = new Float64Array(NMFCC), out = [], i, k;
            for (i = 0; i < frames.length; i += 1) for (k = 0; k < NMFCC; k += 1) mean[k] += frames[i][k];
            for (k = 0; k < NMFCC; k += 1) mean[k] /= frames.length;
            for (i = 0; i < frames.length; i += 1) {
                var row = new Float64Array(NMFCC);
                for (k = 0; k < NMFCC; k += 1) row[k] = frames[i][k] - mean[k];
                out.push(row);
            }
            return out;
        }
        function mfcc(samples, normalize) {
            var length = samples.length;
            if (length < FRAME) return [];
            var count = 1 + Math.floor((length - FRAME) / HOP), frame = new Float64Array(FRAME), power = new Float64Array(BINS), out = [];
            for (var t = 0; t < count; t += 1) {
                var base = t * HOP;
                for (var i = 0; i < FRAME; i += 1) {
                    var at = base + i;
                    frame[i] = (at === 0 ? samples[0] : samples[at] - PRE * samples[at - 1]) * hamming[i];
                }
                powerSpectrum(frame, power);
                var logs = new Float64Array(NMELS), cepstrum = new Float64Array(NMFCC), m, sum;
                for (m = 0; m < NMELS; m += 1) {
                    sum = 0;
                    for (var b = 0; b < BINS; b += 1) sum += power[b] * melBank[m][b];
                    logs[m] = Math.log(Math.max(sum, LOG_FLOOR));
                }
                for (var k = 0; k < NMFCC; k += 1) {
                    sum = 0;
                    for (m = 0; m < NMELS; m += 1) sum += logs[m] * dct[k][m];
                    cepstrum[k] = sum;
                }
                out.push(cepstrum);
            }
            return normalize === false ? out : centre(out);
        }
        function trailingWindow(raw, frames) {
            return centre(raw.slice(Math.max(0, raw.length - Math.max(1, frames))));
        }
        function dtw(first, second, openStart, openEnd) {
            var n = first.length, m = second.length;
            openStart = Math.max(0, openStart || 0); openEnd = Math.max(0, openEnd || 0);
            if (!n || !m || n > 2 * m + 1 || m > 2 * n + 1 + openStart + openEnd) return Infinity;
            var cost = new Float64Array(n * m), i, j, k;
            var normsA = new Float64Array(n), normsB = new Float64Array(m);
            for (i = 0; i < n; i += 1) { var sa = 0; for (k = 0; k < NMFCC; k += 1) sa += first[i][k] * first[i][k]; normsA[i] = Math.sqrt(sa) + COS_EPS; }
            for (j = 0; j < m; j += 1) { var sb = 0; for (k = 0; k < NMFCC; k += 1) sb += second[j][k] * second[j][k]; normsB[j] = Math.sqrt(sb) + COS_EPS; }
            for (i = 0; i < n; i += 1) for (j = 0; j < m; j += 1) {
                var dot = 0;
                for (k = 0; k < NMFCC; k += 1) dot += first[i][k] * second[j][k];
                cost[i * m + j] = 1 - dot / (normsA[i] * normsB[j]);
            }
            var total = new Float64Array(n * m).fill(Infinity), origin = new Int32Array(n * m);
            for (j = 0; j <= Math.min(openStart, m - 1); j += 1) { total[j] = 2 * cost[j]; origin[j] = j; }
            for (i = 1; i < n; i += 1) {
                for (j = 0; j < m; j += 1) {
                    var best = Infinity, from = 0, value;
                    if (j >= 1) { best = total[(i - 1) * m + j - 1] + 2 * cost[i * m + j]; from = origin[(i - 1) * m + j - 1]; }
                    if (j >= 2) {
                        value = total[(i - 1) * m + j - 2] + 2 * cost[i * m + j - 1] + cost[i * m + j];
                        if (value < best) { best = value; from = origin[(i - 1) * m + j - 2]; }
                    }
                    if (i >= 2 && j >= 1) {
                        value = total[(i - 2) * m + j - 1] + 2 * cost[(i - 1) * m + j] + cost[i * m + j];
                        if (value < best) { best = value; from = origin[(i - 2) * m + j - 1]; }
                    }
                    total[i * m + j] = best; origin[i * m + j] = from;
                }
            }
            var result = Infinity;
            for (var end = Math.max(0, m - 1 - openEnd); end < m; end += 1) {
                var final = total[(n - 1) * m + end];
                if (!isFinite(final)) continue;
                var distance = final / (n + (end - origin[(n - 1) * m + end] + 1));
                if (distance < result) result = distance;
            }
            return result;
        }
        function matchDistances(templates, raw) {
            return templates.map(function (template) {
                return dtw(template, trailingWindow(raw, template.length + 2 * SLACK), 2 * SLACK, 2 * SLACK);
            });
        }
        function frameDbfs(samples) {
            var out = [];
            if (samples.length < FRAME) return out;
            var count = 1 + Math.floor((samples.length - FRAME) / HOP);
            for (var t = 0; t < count; t += 1) {
                var sum = 0;
                for (var i = 0; i < FRAME; i += 1) { var v = samples[t * HOP + i]; sum += v * v; }
                out.push(20 * Math.log10(Math.max(Math.sqrt(sum / FRAME), 1e-6)));
            }
            return out;
        }
        function rmsDbfs(samples) {
            if (!samples.length) return -120;
            var sum = 0;
            for (var i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
            return 20 * Math.log10(Math.max(Math.sqrt(sum / samples.length), 1e-6));
        }
        function sensitivity(value) {
            var number = Number(value);
            if (!isFinite(number)) return 0.5;
            return Math.max(0, Math.min(1, number));
        }
        function thresholdFor(base, value) {
            return Math.max(MIN_THRESHOLD, Math.min(MAX_THRESHOLD, Number(base) * (0.8 + 0.4 * sensitivity(value))));
        }
        function loadModel(payload) {
            if (!payload || payload.format !== "autoyou-wake-word" || Number(payload.version) !== 1) throw new Error("This wake word model is not supported here.");
            var templates = (payload.templates || []).map(function (item) {
                return (item.mfcc || []).map(function (row) { return Float64Array.from(row); });
            }).filter(function (item) { return item.length; });
            if (!templates.length) throw new Error("The wake word model has no recordings.");
            var maxFrames = templates.reduce(function (most, item) { return Math.max(most, item.length); }, 0);
            return { phrase: String(payload.phrase || ""), templates: templates, maxFrames: maxFrames, threshold: thresholdFor(payload.base_threshold, payload.sensitivity) };
        }
        function score(model, distance) {
            if (!isFinite(distance) || model.threshold <= 0) return 0;
            return Math.max(0, Math.min(1, 1 - distance / (2 * model.threshold)));
        }
        function Detector(model, preRollSeconds) {
            this.model = model;
            this.windowSamples = (model.maxFrames + 2 * SLACK - 1) * HOP + FRAME;
            this.keepSamples = Math.max(this.windowSamples, Math.floor((preRollSeconds || 2) * SR));
            this.buffer = new Float64Array(0);
            this.sinceEval = 0;
            this.lastHit = -Infinity;
            this.clock = 0;
            this.evaluations = 0;
        }
        Detector.prototype.reset = function () { this.buffer = new Float64Array(0); this.sinceEval = 0; };
        Detector.prototype.feed = function (samples) {
            if (!samples || !samples.length) return null;
            this.clock += samples.length / SR;
            var joined = new Float64Array(this.buffer.length + samples.length);
            joined.set(this.buffer, 0); joined.set(samples, this.buffer.length);
            this.buffer = joined.length > this.keepSamples ? joined.slice(joined.length - this.keepSamples) : joined;
            this.sinceEval += samples.length;
            if (this.sinceEval < EVAL_HOP * HOP || this.buffer.length < this.windowSamples) return null;
            this.sinceEval = 0;
            if (this.clock - this.lastHit < REFRACTORY) return null;
            var windowSamples = this.buffer.subarray(this.buffer.length - this.windowSamples);
            var levels = frameDbfs(windowSamples);
            var voiced = levels.filter(function (level) { return level >= SPEECH_DBFS; }).length;
            if (!levels.length || voiced / levels.length < MIN_SPEECH_RATIO) return null;
            this.evaluations += 1;
            var distances = matchDistances(this.model.templates, mfcc(windowSamples, false));
            distances.sort(function (a, b) { return a - b; });
            var best = distances[Math.min(1, distances.length - 1)];
            if (isFinite(best) && best <= this.model.threshold) {
                this.lastHit = this.clock;
                var preRoll = this.buffer.slice(0);
                this.buffer = new Float64Array(0);
                return { score: score(this.model, best), distance: best, preRoll: preRoll };
            }
            return null;
        };
        return {
            SAMPLE_RATE: SR, mfcc: mfcc, dtw: dtw, matchDistances: matchDistances, trailingWindow: trailingWindow,
            frameDbfs: frameDbfs, rmsDbfs: rmsDbfs, thresholdFor: thresholdFor, loadModel: loadModel,
            score: score, Detector: Detector
        };
    })();
    // </autoyou-wake-word-engine v1>

    // ---- Assistant mode (Chat & History) --------------------------------------------
    // The server owns the wake word: settings, recordings, training. This page can
    // also listen itself: its own detector hears the word, the command is sent to
    // the server for local transcription, and the result is asked here like a
    // typed message. Nothing leaves the browser before the word matches, except in
    // "typed text only" mode, where short bursts are transcribed and discarded.
    function assistantState() {
        if (!state.assistant) {
            state.assistant = { open: false, loaded: false, loading: false, status: null, draft: null, capture: null, test: null, listen: null };
        }
        return state.assistant;
    }

    function assistantDraftFromStatus(status) {
        return {
            enabled: Boolean(status.enabled),
            wake_phrase: status.wake_phrase_configured ? String(status.wake_phrase || "") : "",
            confirm: status.confirm || "both",
            sensitivity: Math.round(Number(status.sensitivity || 0.5) * 100),
            listen_seconds: Number(status.listen_seconds || 8),
            listen_during_safety_recording: Boolean(status.listen_during_safety_recording),
            use_voice_training_clips: status.use_voice_training_clips !== false,
            wake_word_in_calls: Boolean(status.wake_word_in_calls),
            use_live_video: status.use_live_video !== false,
            allow_call_toggle: status.allow_call_toggle !== false,
            allow_device_teaching: status.allow_device_teaching !== false,
            web_auto_start: status.web_auto_start !== false,
            web_speak_replies: status.web_speak_replies !== false,
            web_follow_up: status.web_follow_up !== false
        };
    }

    async function assistantLoadStatus(force) {
        var assistant = assistantState();
        if (assistant.loading || (assistant.loaded && !force)) return assistant.status;
        assistant.loading = true;
        try {
            var response = await requestJson("/api/assistant-mode");
            assistant.status = response;
            if (!assistant.draft || force) assistant.draft = assistantDraftFromStatus(response);
            assistant.loaded = true;
        } catch (error) {
            assistant.error = error.message || "Assistant mode could not be loaded.";
        } finally {
            assistant.loading = false;
            renderApp({ passive: true });
        }
        return assistant.status;
    }

    function assistantSettingsPayload(extra) {
        var draft = assistantState().draft || {};
        return Object.assign({
            enabled: Boolean(draft.enabled),
            wake_phrase: String(draft.wake_phrase || "").trim(),
            confirm: draft.confirm || "both",
            sensitivity: Math.max(0, Math.min(100, Number(draft.sensitivity == null ? 50 : draft.sensitivity))) / 100,
            listen_seconds: Math.max(3, Math.min(30, Number(draft.listen_seconds || 8))),
            listen_during_safety_recording: Boolean(draft.listen_during_safety_recording),
            use_voice_training_clips: Boolean(draft.use_voice_training_clips),
            wake_word_in_calls: Boolean(draft.wake_word_in_calls),
            use_live_video: Boolean(draft.use_live_video),
            allow_call_toggle: Boolean(draft.allow_call_toggle),
            allow_device_teaching: Boolean(draft.allow_device_teaching),
            web_auto_start: Boolean(draft.web_auto_start),
            web_speak_replies: Boolean(draft.web_speak_replies),
            web_follow_up: Boolean(draft.web_follow_up)
        }, extra || {});
    }

    async function assistantSaveSettings(extra) {
        var assistant = assistantState();
        var response = await postJson("/api/assistant-mode/settings", assistantSettingsPayload(extra));
        assistant.status = response;
        assistant.draft = assistantDraftFromStatus(response);
        return response;
    }

    function assistantBase64(bytes) {
        var binary = "", chunk = 0x8000;
        for (var offset = 0; offset < bytes.length; offset += chunk) {
            binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + chunk));
        }
        return btoa(binary);
    }

    function assistantWav(samples) {
        var length = samples.length, buffer = new ArrayBuffer(44 + length * 2), view = new DataView(buffer);
        function text(offset, value) { for (var i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i)); }
        text(0, "RIFF"); view.setUint32(4, 36 + length * 2, true); text(8, "WAVE"); text(12, "fmt ");
        view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
        view.setUint32(24, 16000, true); view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
        text(36, "data"); view.setUint32(40, length * 2, true);
        for (var i = 0; i < length; i += 1) {
            var sample = Math.max(-1, Math.min(32767 / 32768, samples[i]));
            view.setInt16(44 + i * 2, Math.round(sample * 32768), true);
        }
        return assistantBase64(new Uint8Array(buffer));
    }

    function assistantJoin(chunks) {
        var total = chunks.reduce(function (sum, chunk) { return sum + chunk.length; }, 0), out = new Float64Array(total), offset = 0;
        chunks.forEach(function (chunk) { out.set(chunk, offset); offset += chunk.length; });
        return out;
    }

    // Microphone at 16 kHz mono. Chrome resamples properly when the context asks
    // for 16 kHz; elsewhere a continuous linear resampler is used.
    async function assistantOpenMic(onSamples) {
        if (window.isSecureContext === false) throw new Error("Microphone access needs trusted HTTPS or localhost. Install and trust this server's certificate on your phone.");
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("This browser cannot use the microphone.");
        var stream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
        } catch (firstError) {
            var errName = String((firstError && firstError.name) || "");
            var errMsg = String((firstError && firstError.message) || "").toLowerCase();
            if (errName === "OverconstrainedError" || errName === "ConstraintNotSatisfiedError" || errName === "TypeError" || errMsg.indexOf("constraint") !== -1) {
                try {
                    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                } catch (fallbackError) {
                    var fbName = String((fallbackError && fallbackError.name) || "");
                    var fbMsg = String((fallbackError && fallbackError.message) || "").toLowerCase();
                    if (fbName === "NotFoundError" || fbName === "OverconstrainedError" || fbMsg.indexOf("constraint") !== -1) {
                        throw new Error("No microphone detected on this computer. Connect a microphone and try again.");
                    }
                    throw fallbackError;
                }
            } else {
                throw firstError;
            }
        }
        var Context = window.AudioContext || window.webkitAudioContext, context;
        try { context = new Context({ sampleRate: 16000 }); } catch (error) {
            try { context = new Context(); }
            catch (contextError) { stream.getTracks().forEach(function (track) { track.stop(); }); throw contextError; }
        }
        var source;
        try { source = context.createMediaStreamSource(stream); } catch (error) {
            try { context.close(); } catch (closeError) {}
            context = null;
            try { context = new Context(); source = context.createMediaStreamSource(stream); }
            catch (sourceError) {
                stream.getTracks().forEach(function (track) { track.stop(); });
                if (context) { try { context.close(); } catch (closeError) {} }
                throw sourceError;
            }
        }
        if (context.state === "suspended") {
            var resumeTimer;
            try {
                await Promise.race([context.resume(), new Promise(function (_, reject) {
                    resumeTimer = setTimeout(function () { reject(new Error("The browser did not start audio capture. Tap Test again and allow microphone access.")); }, 5000);
                })]);
            } catch (resumeError) {
                stream.getTracks().forEach(function (track) { track.stop(); });
                try { context.close(); } catch (closeError) {}
                throw resumeError;
            } finally { clearTimeout(resumeTimer); }
        }
        var ratio = context.sampleRate / 16000, position = 0, previous = 0;
        var node = context.createScriptProcessor(4096, 1, 1);
        node.onaudioprocess = function (event) {
            var input = event.inputBuffer.getChannelData(0);
            if (Math.abs(ratio - 1) < 1e-9) { onSamples(Float64Array.from(input)); return; }
            var out = [];
            while (true) {
                var whole = Math.floor(position), fraction = position - whole;
                if (whole + 1 >= input.length) break;
                var first = whole < 0 ? previous : input[whole];
                out.push(first + (input[whole + 1] - first) * fraction);
                position += ratio;
            }
            position -= input.length;
            previous = input[input.length - 1];
            onSamples(Float64Array.from(out));
        };
        source.connect(node);
        node.connect(context.destination);
        var stopped = false;
        return {
            stop: function () {
                if (stopped) return;
                stopped = true;
                try { node.disconnect(); source.disconnect(); } catch (error) {}
                stream.getTracks().forEach(function (track) { track.stop(); });
                try { var closing = context.close(); if (closing && closing.catch) closing.catch(function () {}); } catch (error) {}
            }
        };
    }

    // Speech start/end on audio time, the same rule the server uses.
    function assistantEndpointer() {
        return { noise: -60, speech: 0, silence: 0, started: false };
    }

    function assistantObserve(endpoint, samples) {
        var seconds = samples.length / 16000, level = AutoYouWakeWord.rmsDbfs(samples);
        var speech = level >= Math.max(-50, endpoint.noise + 10);
        if (!speech) {
            var weight = level < endpoint.noise ? 0.3 : 0.02;
            endpoint.noise = (1 - weight) * endpoint.noise + weight * level;
            endpoint.silence += seconds;
            if (!endpoint.started) endpoint.speech = 0;
        } else {
            endpoint.silence = 0;
            endpoint.speech += seconds;
            if (endpoint.speech >= 0.06) endpoint.started = true;
        }
        return speech;
    }

    // One clip: from the first speech to 0.6 s of quiet, or the time limit.
    async function assistantCaptureClip(purpose, maxSeconds) {
        var assistant = assistantState();
        if (assistant.listen) await assistantStopListening();
        assistant.capture = { purpose: purpose, startedAt: Date.now(), heard: false };
        renderApp({ passive: true });
        var chunks = [], total = 0, endpoint = assistantEndpointer(), mic = null, finished = false;
        try {
            var samples = await new Promise(function (resolve, reject) {
                var limit = null;
                var permissionTimer = setTimeout(function () {
                    if (!finished) { finished = true; reject(new Error("Microphone access did not start. Check the browser permission and certificate trust, then try again.")); }
                }, 30000);
                assistantOpenMic(function (chunk) {
                    if (finished) return;
                    var speech = assistantObserve(endpoint, chunk);
                    if (speech || endpoint.started) { chunks.push(chunk); total += chunk.length; }
                    if (endpoint.started && !assistant.capture.heard) { assistant.capture.heard = true; renderApp({ passive: true }); }
                    if ((endpoint.started && endpoint.silence >= 0.6) || total >= maxSeconds * 16000) {
                        finished = true;
                        clearTimeout(limit);
                        clearTimeout(permissionTimer);
                        resolve(assistantJoin(chunks));
                    }
                }).then(function (opened) {
                    mic = opened;
                    clearTimeout(permissionTimer);
                    if (finished) { opened.stop(); return; }
                    assistant.capture.startedAt = Date.now();
                    limit = setTimeout(function () {
                        if (!finished) { finished = true; resolve(assistantJoin(chunks)); }
                    }, (maxSeconds + 1.5) * 1000);
                }).catch(function (error) { finished = true; clearTimeout(limit); clearTimeout(permissionTimer); reject(error); });
            });
            if (samples.length < 16000 * 0.2) throw new Error("No speech was heard. Try again a little closer to the microphone.");
            return samples;
        } finally {
            if (mic) mic.stop();
            assistant.capture = null;
            renderApp({ passive: true });
        }
    }

    async function assistantRecordSample() {
        var samples = await assistantCaptureClip("sample", 3.5);
        var response = await postJson("/api/assistant-mode/samples", {
            audio_base64: assistantWav(samples),
            wake_phrase: assistantSettingsPayload().wake_phrase
        });
        var sample = response.sample || {};
        if (!response.success) {
            var reasons = { too_short: "too short", too_long: "too long — say only the wake word", too_quiet: "too quiet" };
            throw new Error("That recording was not kept (" + (sample.problems || []).map(function (item) { return reasons[item] || item; }).join(", ") + ").");
        }
        setNotice("success", "Recording kept (" + Number(sample.duration_seconds || 0).toFixed(1) + " s).");
        await assistantLoadStatus(true);
    }

    async function assistantTest() {
        var assistant = assistantState();
        assistant.test = null;
        assistant.testError = "";
        try {
            var status = await assistantLoadStatus(true);
            if (!status) throw new Error("Assistant mode settings could not be loaded.");
            if (status.confirm !== "text" && !(status.model && status.model.matches_phrase)) {
                assistant.test = await postJson("/api/assistant-mode/test", {});
            } else {
                var samples = await assistantCaptureClip("test", 5);
                assistant.test = await postJson("/api/assistant-mode/test", { audio_base64: assistantWav(samples) });
            }
        } catch (error) {
            assistant.testError = error.message || "The wake word test failed.";
            throw error;
        } finally { renderApp({ passive: true }); }
    }

    async function assistantSendCommand(command, wake) {
        var text = String(command || "").trim();
        if (!text) return;
        var input = root && root.querySelector('[data-role="chat-input"]');
        var draft = input ? input.value : state.chat.composer;
        if (input) input.value = text;
        state.chat.composer = text;
        try {
            await sendChatTurn();
        } finally {
            var after = root && root.querySelector('[data-role="chat-input"]');
            state.chat.composer = draft || "";
            if (after) after.value = draft || "";
        }
        assistantState().lastWake = { at: Date.now(), via: wake, text: text };
    }

    async function assistantTranscribe(samples, requirePhrase, listen, spotWake) {
        return postJson("/api/assistant-mode/transcribe", { audio_base64: assistantWav(samples), require_phrase: Boolean(requirePhrase), listener_id: listen && listen.listenerId, spot_wake: Boolean(spotWake) });
    }

    async function assistantStartListening() {
        var assistant = assistantState();
        var status = await assistantLoadStatus(true);
        if (!status || !status.enabled) throw new Error("Turn Assistant mode on first.");
        var model = null;
        if (status.confirm !== "text") {
            if (!(status.model && status.model.matches_phrase)) throw new Error("Record and train your wake word first, or choose \"Typed text only\".");
            model = AutoYouWakeWord.loadModel((await requestJson("/api/assistant-mode/model")).model);
        }
        var listen = {
            listenerId: chatUuid("assistant"),
            phase: "waiting", confirm: status.confirm, phrase: status.wake_phrase, listenSeconds: Number(status.listen_seconds || 8),
            detector: model ? new AutoYouWakeWord.Detector(model, (model.maxFrames * 160) / 16000 + 0.3) : null,
            endpoint: assistantEndpointer(), chunks: [], waited: 0, busy: false, mic: null
        };
        var previous = assistant.listen;
        assistant.listen = listen;
        if (previous && previous.mic) previous.mic.stop();
        try {
            var mic = await assistantOpenMic(function (chunk) { assistantOnListenChunk(listen, chunk); });
            if (assistant.listen !== listen) { mic.stop(); return; }
            listen.mic = mic;
        } catch (error) {
            if (assistant.listen !== listen) return;
            assistant.listen = null;
            throw error;
        }
        renderApp({ passive: true });
    }

    async function assistantStopListening() {
        var assistant = assistantState();
        var listen = assistant.listen;
        assistant.listen = null;
        if (listen && listen.mic) listen.mic.stop();
        renderApp({ passive: true });
    }

    function assistantBeginCommand(listen, preRoll, alreadyAccepted, score) {
        // The server decides after a moment which listener in the home heard
        // the word best; an Assistant page on this computer always takes it.
        var claim = { listener_id: listen.listenerId };
        if (typeof score === "number" && isFinite(score)) claim.score = score;
        listen.wake = alreadyAccepted ? Promise.resolve(true) : postJson("/api/assistant-mode/wake", claim).then(function (result) {
            if (!result.accepted && assistantState().listen === listen) setNotice("info", result.message || "Another device is answering this wake word.");
            return Boolean(result.accepted);
        }).catch(function (error) {
            if (assistantState().listen === listen) setNotice("error", error.message || "The wake word could not be checked.");
            return false;
        });
        listen.phase = "command";
        listen.chunks = preRoll ? [preRoll] : [];
        listen.waited = 0;
        listen.endpoint = assistantEndpointer();
        renderApp({ passive: true });
    }

    function assistantOnListenChunk(listen, chunk) {
        if (assistantState().listen !== listen) return;
        var speech = assistantObserve(listen.endpoint, chunk);
        if (listen.phase === "waiting") {
            if (listen.detector) {
                var hit = listen.detector.feed(chunk);
                if (hit) assistantBeginCommand(listen, listen.confirm === "both" ? hit.preRoll : null, false, hit.score);
                return;
            }
            // Typed text only: short bursts go to the server and are discarded
            // unless they contain the wake phrase.
            if (listen.busy) return;
            if (speech || listen.endpoint.started) listen.chunks.push(chunk);
            else listen.chunks = [];
            var burst = listen.chunks.reduce(function (sum, item) { return sum + item.length; }, 0) / 16000;
            if (listen.endpoint.started && (listen.endpoint.silence >= 0.6 || burst >= 6)) {
                var audio = assistantJoin(listen.chunks);
                listen.chunks = [];
                listen.endpoint = assistantEndpointer();
                listen.busy = true;
                assistantTranscribe(audio, true, listen, true).then(function (result) {
                    if (assistantState().listen !== listen) return;
                    if (result.matched && result.wake_accepted === false) {
                        setNotice("info", result.message || "Another device is answering this wake word.");
                        return;
                    }
                    if (result.matched && result.command) return assistantSendCommand(result.command, "text");
                    if (result.matched) assistantBeginCommand(listen, null, true);
                }).catch(function () {}).then(function () { listen.busy = false; });
            }
            return;
        }
        if (listen.phase !== "command") return;
        listen.chunks.push(chunk);
        listen.waited += chunk.length / 16000;
        if (!listen.endpoint.started) {
            if (listen.waited >= listen.listenSeconds) {
                listen.phase = "waiting";
                listen.chunks = [];
                if (listen.detector) listen.detector.reset();
                renderApp({ passive: true });
            }
            return;
        }
        var seconds = listen.chunks.reduce(function (sum, item) { return sum + item.length; }, 0) / 16000;
        if (listen.endpoint.silence >= 1.0 || seconds >= 20) {
            var command = assistantJoin(listen.chunks);
            listen.chunks = [];
            listen.phase = "thinking";
            renderApp({ passive: true });
            Promise.resolve(listen.wake).then(function (accepted) {
                if (accepted === false || assistantState().listen !== listen) return null;
                return assistantTranscribe(command, listen.confirm === "both", listen, false);
            }).then(function (result) {
                if (!result || assistantState().listen !== listen) return;
                if (result.command) return assistantSendCommand(result.command, listen.detector ? "voice" : "text");
                setNotice("info", listen.confirm === "both" && !result.matched ? "That did not sound like your wake word, so nothing was sent." : "Nothing was heard after the wake word.");
            }).catch(function (error) {
                if (assistantState().listen !== listen) return;
                setNotice("error", error.message || "The command could not be transcribed.");
            }).then(function () {
                if (assistantState().listen !== listen) return;
                listen.phase = "waiting";
                listen.endpoint = assistantEndpointer();
                if (listen.detector) listen.detector.reset();
                renderApp({ passive: true });
            });
        }
    }

    function assistantListeningMarkup() {
        var listen = assistantState().listen;
        if (!listen) return "";
        var copy = {
            waiting: "Listening for “" + listen.phrase + "”",
            command: "Heard you — go ahead",
            thinking: "Working on it…"
        }[listen.phase] || "Listening";
        return '<div class="ayu-chat-listening ayu-chat-listening-' + escapeHtml(listen.phase) + '"><span class="ayu-chat-recording-dot"></span><strong>' + escapeHtml(copy) + '</strong><span>Assistant mode in this browser</span></div>';
    }

    function assistantHeadingButton() {
        var status = assistantState().status;
        var on = Boolean(status && status.enabled);
        return '<a class="ayu-chat-assistant-pill' + (on ? " on" : "") + '" href="' + assistantWebsitePath() + '?settings=server" target="_blank" rel="noopener noreferrer" title="Open Assistant settings and speaker devices"><span></span>Assistant &amp; devices' + (on ? " · on" : "") + '</a>';
    }

    // Only an admin on this computer (localhost) may change Assistant mode; the
    // server says so in status.editable and refuses changes from elsewhere.
    function assistantEditable(status) {
        return Boolean(status && status.editable !== false);
    }

    function assistantLockNote(status) {
        if (assistantEditable(status)) return "";
        return '<div class="ayu-assistant-lock">' + icon("shield") + '<div><strong>View only from this connection.</strong><span>Only an admin on this computer (localhost) can change Assistant mode. From here you can still test the wake word, listen in this browser, and turn Assistant mode on during a call.</span></div></div>';
    }

    function assistantFlowMarkup(status) {
        var phrase = status.wake_phrase || status.assistant_name || "AutoYou";
        var steps = [
            ["mic", "Say “" + phrase + "”", "Until then nothing is transcribed or sent to AI."],
            ["wave", "Then say what you need", "“…open example.com and read the title.”"],
            ["msg", "The answer arrives", "Here in chat, and on the phone or computer you spoke to."]
        ];
        return '<ol class="ayu-assistant-flow" aria-label="How Assistant mode works">' + steps.map(function (step) {
            return '<li><span class="ayu-assistant-flow-icon">' + icon(step[0]) + '</span><span><strong>' + escapeHtml(step[1]) + '</strong><small>' + escapeHtml(step[2]) + '</small></span></li>';
        }).join("") + '</ol>';
    }

    function assistantSetupSteps(status, draft) {
        var assistant = assistantState();
        var samples = Array.isArray(status.samples) ? status.samples : [];
        var needed = Number(status.min_samples || 3);
        var textOnly = (draft.confirm || status.confirm) === "text";
        var model = status.model;
        var trained = Boolean(model && model.matches_phrase);
        var test = assistant.test;
        return [
            { id: "name", title: "Choose the wake word", done: Boolean(String(status.wake_phrase || "").trim()),
                detail: "Now “" + (status.wake_phrase || "") + "”. Two or three syllables work best, like “Hey Jarvis”." },
            { id: "record", title: "Record it " + needed + " times", done: textOnly || samples.length >= needed, skipped: textOnly,
                detail: textOnly ? "Not needed with Typed text only." : Math.min(samples.length, needed) + " of " + needed + " recorded. Say only the wake word, the way you will say it." },
            { id: "train", title: "Train", done: textOnly || trained, skipped: textOnly,
                detail: textOnly ? "Not needed with Typed text only." : (trained ? "Trained from " + model.templates + " recordings" + (model.calibration && model.calibration.negatives_used ? ", checked against " + model.calibration.negatives_used + " Voice Training clips" : "") + "." : (model ? "Trained for “" + model.phrase + "”. Train again for the new word." : "Takes a few seconds on this computer.")) },
            { id: "test", title: "Test it", done: Boolean(test && test.would_wake),
                detail: test && test.reason === "needs_training" ? "Finish recording and training the current word before testing." : test ? (test.would_wake ? "It woke. You are ready." : "The test did not match. Check the capture and match details below.") : "Say the wake word and a short question." },
            { id: "on", title: "Turn it on", done: Boolean(status.enabled),
                detail: status.enabled ? "On. Devices with Assistant mode in their settings listen for the word." : "Then turn on Assistant mode in each phone or computer that should listen, or during a call." }
        ];
    }

    function assistantStepBody(step, status, draft, editable) {
        var assistant = assistantState();
        var samples = Array.isArray(status.samples) ? status.samples : [];
        if (step.id === "name") {
            return '<div class="ayu-assistant-step-row"><input class="ayu-input" type="text" maxlength="48" data-assistant-field="wake_phrase" value="' + escapeHtml(draft.wake_phrase || "") + '" placeholder="' + escapeHtml(status.assistant_name) + '" aria-label="Wake word"' + (editable ? "" : " disabled") + '>' + (editable ? button("Save word", "assistant-save", "secondary", "save", "sm") : "") + '</div><small class="ayu-assistant-note">Blank uses this server’s name, “' + escapeHtml(status.assistant_name) + '”. Changing the word needs new recordings.</small>';
        }
        if (step.id === "record") {
            if (step.skipped) return "";
            var needed = Number(status.min_samples || 3);
            var dots = "";
            for (var index = 0; index < Math.max(needed, samples.length); index += 1) {
                dots += '<span class="ayu-assistant-dot' + (index < samples.length ? " on" : "") + '"></span>';
            }
            var list = samples.map(function (sample, number) {
                return '<span class="ayu-assistant-sample"><strong>#' + (number + 1) + '</strong><span>' + Number(sample.duration_seconds || 0).toFixed(1) + ' s · ' + escapeHtml(sample.source === "device" ? "from a device" : "from this page") + '</span><audio controls preload="none" src="/api/assistant-mode/samples/' + encodeURIComponent(sample.id) + '/audio"></audio>' + (editable ? '<button type="button" class="ayu-assistant-x" data-action="assistant-sample-delete:' + escapeHtml(sample.id) + '" aria-label="Delete recording" title="Delete recording">×</button>' : "") + '</span>';
            }).join("");
            var capture = assistant.capture && assistant.capture.purpose === "sample"
                ? '<div class="ayu-assistant-capture"><span class="ayu-chat-recording-dot"></span>' + escapeHtml(assistant.capture.heard ? "Got it…" : "Say “" + status.wake_phrase + "” now…") + '</div>'
                : "";
            return '<div class="ayu-assistant-dots" aria-label="' + samples.length + ' recordings">' + dots + '</div>' + capture
                + (list ? '<div class="ayu-assistant-samples">' + list + '</div>' : "")
                + (editable ? '<div class="ayu-assistant-actions">' + button(samples.length ? "Record another" : "Record wake word", "assistant-record-sample", samples.length >= needed ? "ghost" : "primary", "mic", "sm") + (samples.length ? button("Delete all", "assistant-clear-samples", "ghost", "trash", "sm") : "") + '</div>' : "");
        }
        if (step.id === "train") {
            if (step.skipped || !editable) return "";
            var ready = samples.length >= Number(status.min_samples || 3);
            return '<div class="ayu-assistant-actions">' + button("Train", "assistant-train", step.done ? "ghost" : "primary", "bolt", "sm", ready ? "" : "disabled") + '</div>';
        }
        if (step.id === "test") {
            var test = assistant.test, result = "";
            if (assistant.testError) result = '<div class="ayu-assistant-test miss" role="alert">' + escapeHtml(assistant.testError) + '</div>';
            if (test) {
                var acoustic = test.acoustic ? "Voice match " + Math.round(Number(test.acoustic.score || 0) * 100) + "%" : "";
                var heard = test.transcript !== undefined ? "Heard “" + (test.transcript || "nothing") + "”" : "";
                var details = [acoustic, heard];
                if (test.diagnostics) details.push(Number(test.diagnostics.duration_seconds).toFixed(1) + "s captured, " + test.diagnostics.level_dbfs + " dBFS");
                if (test.acoustic && test.acoustic.distance != null) details.push("Voice distance " + test.acoustic.distance + ", needs at most " + test.acoustic.threshold);
                result = '<div class="ayu-assistant-test ' + (test.would_wake ? "ok" : "miss") + '" role="status"><strong>' + (test.reason === "needs_training" ? "Train the wake word first." : test.would_wake ? "It would wake." : "It would not wake.") + '</strong><span>' + escapeHtml(test.message || details.filter(Boolean).join(" - ")) + '</span></div>';
            }
            var testing = assistant.capture && assistant.capture.purpose === "test"
                ? '<div class="ayu-assistant-capture"><span class="ayu-chat-recording-dot"></span>' + escapeHtml(assistant.capture.heard ? "Got it — keep going until you stop…" : "Say the wake word and a short question now…") + '</div>'
                : "";
            return testing + result + '<div class="ayu-assistant-actions">' + button("Test", "assistant-test", "secondary", "play", "sm") + '</div>';
        }
        if (step.id === "on") {
            if (!editable) return "";
            return '<div class="ayu-assistant-actions">' + button(status.enabled ? "Turn off" : "Turn on Assistant mode", "assistant-enable-toggle", status.enabled ? "ghost" : "primary", "power", "sm") + '</div>';
        }
        return "";
    }

    function assistantCheckbox(field, title, help, draft, editable) {
        return '<label class="ayu-checkbox"><input type="checkbox" data-assistant-field="' + field + '"' + (draft[field] ? " checked" : "") + (editable ? "" : " disabled") + '><div><span>' + escapeHtml(title) + '</span><small>' + escapeHtml(help) + '</small></div></label>';
    }

    function assistantPermissionFields(draft, editable) {
        return assistantCheckbox("wake_word_in_calls", "Wake word in every call", "Every call answers only after the wake word. Off: each person chooses during their own call.", draft, editable)
            + assistantCheckbox("allow_call_toggle", "Devices can turn it on during a call", "Someone on a call can switch that call to answer only after the wake word. It ends with the call.", draft, editable)
            + assistantCheckbox("allow_device_teaching", "Devices can record and train the wake word", "Phones, computers and the Raspberry Pi may teach the word from their own microphone. Off: only this page on this computer.", draft, editable)
            + assistantCheckbox("listen_during_safety_recording", "Listen during Safety Recording", "Devices already recording can also wake the assistant. Recording itself is unchanged.", draft, editable)
            + assistantCheckbox("use_live_video", "Let it see the camera", "In a video call, what you ask after the wake word includes the latest camera picture, handled like a photo sent in chat.", draft, editable);
    }

    // The Assistant website (assistant_agent): a page any signed-in browser,
    // kiosk or screenless device can keep open to talk hands-free.
    function assistantWebsitePath() { return "/agent/assistant_agent/"; }

    function assistantWebsiteMarkup(draft, editable) {
        var assistant = assistantState();
        var link = assistant.deviceLink;
        var linkMarkup = link
            ? '<div class="ayu-note ayu-note-blue"><strong>Device link (works for ' + Number(link.days) + ' days)</strong><p>Open it once on the kiosk or screenless device. It signs that browser in to the Assistant website only. Anyone with the link can talk to your assistant, so treat it like a key; Website Apps → Sign out all website sessions cancels it.</p><code class="ayu-code" style="word-break:break-all">' + escapeHtml(link.url) + '</code>' + (link.localOnly ? '<p>This computer is not on the home network with HTTPS, so the link works only on this computer. Turn on home network access to use it on other devices.</p>' : '') + '<div class="ayu-assistant-actions">' + button("Copy link", "assistant-device-link-copy", "secondary", "copy", "sm") + '</div></div>'
            : "";
        return '<details class="ayu-assistant-more" open><summary>Assistant website</summary><div class="ayu-assistant-more-body">'
            + '<p class="ayu-field-hint">A page with an animated assistant that listens for the wake word and speaks the answer. Leave it open on any browser, a kiosk, a thin client, or a device with no screen (add ?headless=1). It asks for the authenticator code unless you allow it without OTP in Website Apps.</p>'
            + '<div class="ayu-assistant-grid">'
            + assistantCheckbox("web_auto_start", "Start listening when the page opens", "The microphone turns on and it waits for the wake word as soon as the page loads. Browsers that need a tap first show a Tap to start button.", draft, editable)
            + assistantCheckbox("web_speak_replies", "Speak replies", "Answers are spoken with this computer's voice (Speech settings), or the browser's own voice if that is not available.", draft, editable)
            + assistantCheckbox("web_follow_up", "Follow-up questions without the wake word", "For a few seconds after an answer, the next question needs no wake word.", draft, editable)
            + '</div>'
            + '<div class="ayu-assistant-actions"><a class="ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm" href="' + assistantWebsitePath() + '" target="_blank" rel="noopener noreferrer">' + icon("external") + '<span>Open Assistant website</span></a>'
            + (editable ? button("Create device link", "assistant-device-link", "secondary", "shield", "sm") : "") + '</div>'
            + linkMarkup
            + '</div></details>';
    }

    // ---- Speaker devices: ESP32 voice devices paired with the Assistant agent ------
    function speakerState() {
        if (!state.speakers) {
            state.speakers = { data: null, loading: false, error: "", code: "", name: "", text: {}, timer: null, signature: "" };
        }
        return state.speakers;
    }

    function speakersApply(data, quiet) {
        var speakers = speakerState();
        speakers.data = data;
        speakers.error = "";
        var signature = JSON.stringify([data.running, data.error, data.settings, data.addresses, data.editable, data.assistant_mode_enabled, data.wake, data.appearance,
            (data.pending || []).map(function (item) { return [item.pair_id, item.name, item.ready, item.approved]; }),
            (data.devices || []).map(function (item) {
                var status = item.status || {};
                return [item.device_id, item.name, item.enabled, item.online, item.in_conversation, item.controllable, item.capabilities, item.firmware, item.pending_update, item.wake_revision, item.wake_supported, item.wake_active, item.appearance_revision, status.volume, status.brightness, status.display, status.theme, status.battery, status.charging, status.ip, status.robot_view, status.robot_full, status.robot_world];
            })]);
        var changed = signature !== speakers.signature;
        speakers.signature = signature;
        if (changed || !quiet) renderApp({ passive: true });
    }

    function speakersSchedule() {
        var speakers = speakerState();
        window.clearTimeout(speakers.timer);
        speakers.timer = window.setTimeout(function () {
            if (!assistantState().open || !document.querySelector("[data-role='assistant-speakers']")) return;
            if (document.hidden) { speakersSchedule(); return; }
            speakersLoad(true);
        }, 4000);
    }

    async function speakersLoad(quiet) {
        var speakers = speakerState();
        if (speakers.loading) return;
        speakers.loading = true;
        try {
            var data = await requestJson("/api/assistant-devices");
            speakers.loading = false;
            speakersApply(data, quiet);
        } catch (error) {
            speakers.error = (error && error.message) || "Speaker devices could not be loaded.";
            speakers.loading = false;
            if (!quiet) renderApp({ passive: true });
        } finally {
            speakers.loading = false;
            speakersSchedule();
        }
    }

    function speakerRange(device, setting, label, editable) {
        var value = Number((device.status || {})[setting]);
        var known = !isNaN(value);
        var disabled = editable && device.controllable ? "" : " disabled";
        return '<div class="ayu-field"><span class="ayu-field-label">' + label + (known ? " · " + value + "%" : "") + '</span><input type="range" min="0" max="100" step="5" aria-label="' + label + ' of ' + escapeHtml(device.name) + '" data-speaker-setting="' + setting + '" data-speaker-id="' + escapeHtml(device.device_id) + '" value="' + (known ? value : 50) + '"' + disabled + '></div>';
    }

    function speakerWakeNote(device, wake) {
        if (device.kind === "xiaozhi" || !device.online || !wake || !wake.phrase) return "";
        var text = device.wake_supported === false ? "This device has not reported support for the server wake word. Use its own controls to start a conversation."
            : !wake.on_device ? "No trained wake word is available. Train one above if this device supports it."
            : device.wake_revision === wake.revision && device.wake_active === false ? "The speaker could not activate this wake word. Retrain it or check the device."
            : (device.wake_revision === wake.revision ? "Wake word loaded: “" + wake.phrase + "”. Test it on the speaker." : "Getting your wake word “" + wake.phrase + "”…");
        return '<p class="ayu-assistant-note">' + escapeHtml(text) + '</p>';
    }

    function speakerDeviceMarkup(device, editable, wake, appearance) {
        var status = device.status || {};
        var capabilities = device.capabilities;
        var supports = function (name) { return capabilities == null || capabilities[name] === true; };
        var id = device.device_id;
        var presence = !device.enabled ? badge("Turned off", "amber") : (device.in_conversation ? badge("Talking", "green") : (device.online ? badge("Online", "green") : badge("Offline", "gray")));
        var facts = [device.board, device.firmware ? "firmware " + device.firmware : "",
            status.battery != null ? "battery " + Number(status.battery) + "%" + (status.charging ? ", charging" : "") : "",
            status.ip || ""].filter(Boolean).join(" · ");
        var stock = device.kind === "xiaozhi" ? '<p class="ayu-assistant-warning">Stock XiaoZhi firmware: its audio crosses your network unencrypted.</p>' : "";
        var theme = "";
        if (status.theme) {
            theme = '<div class="ayu-field"><span class="ayu-field-label">Theme</span><select class="ayu-select" aria-label="Theme of ' + escapeHtml(device.name) + '" data-speaker-setting="theme" data-speaker-id="' + escapeHtml(id) + '"' + (editable && device.controllable ? "" : " disabled") + '>' + ["light", "dark"].map(function (name) { return '<option value="' + name + '"' + (status.theme === name ? " selected" : "") + '>' + (name === "light" ? "Light" : "Dark") + '</option>'; }).join("") + '</select></div>';
        }
        var robotView = "";
        if (status.robot_view) {
            var views = [["portrait", "Face and hands"]];
            if (status.robot_full) views.push(["full", "Full body"]);
            if (status.robot_world) views.push(["world", "World"]);
            robotView = '<div class="ayu-field"><span class="ayu-field-label">Assistant view</span><select class="ayu-select" aria-label="Assistant view of ' + escapeHtml(device.name) + '" data-speaker-setting="robot_view" data-speaker-id="' + escapeHtml(id) + '"' + (editable && device.controllable ? "" : " disabled") + '>' + views.map(function (view) { return '<option value="' + view[0] + '"' + (status.robot_view === view[0] ? ' selected' : '') + '>' + view[1] + '</option>'; }).join("") + '</select><span class="ayu-field-hint">Appearance and world follow the Assistant website.</span></div>';
        }
        var appearanceNote = "";
        if (device.online && device.kind !== "xiaozhi" && status.display !== false &&
            (status.display === true || status.robot_view || status.brightness != null || typeof device.appearance_revision === "string")) {
            var lookState = appearance || {};
            var lookText = typeof device.appearance_revision !== "string" ? "This device has not reported support for appearance sync."
                : lookState.state === "error" ? "Appearance sync could not be prepared. Check the server's browser and image dependencies."
                : lookState.state === "rendering" ? "Preparing the Assistant appearance for this speaker."
                : lookState.revision && lookState.revision === device.appearance_revision ? "Appearance is synced with the Assistant website."
                : "Waiting to sync the Assistant appearance.";
            appearanceNote = '<p class="ayu-assistant-note">' + escapeHtml(lookText) + '</p>';
        }
        var controls = device.controllable
            ? '<div class="ayu-assistant-grid">' + (status.volume != null ? speakerRange(device, "volume", "Volume", editable) : "") + (status.brightness != null ? speakerRange(device, "brightness", "Brightness", editable) : "") + theme + robotView + '</div>'
            : '<p class="ayu-assistant-note">' + (device.kind === "xiaozhi" ? "Stock firmware can be adjusted only while it is in a conversation." : device.online && !supports("controls") ? "This device does not provide remote settings." : "Settings appear when the device is online.") + '</p>';
        var announce = device.online && device.kind !== "xiaozhi" && editable && supports("announce")
            ? '<div class="ayu-assistant-step-row"><input class="ayu-input" type="text" maxlength="600" placeholder="Say something on this speaker" aria-label="Announcement for ' + escapeHtml(device.name) + '" data-speaker-field="text:' + escapeHtml(id) + '" value="' + escapeHtml(speakerState().text[id] || "") + '">' + button("Announce", "assistant-speaker-announce:" + id, "secondary", "wave", "sm") + '</div>'
            : "";
        var update = "";
        if (device.pending_update) {
            update = '<span class="ayu-assistant-note">Update ' + escapeHtml(device.pending_update.version) + ' installs at its next check.</span>' + button("Cancel update", "assistant-speaker-update-cancel:" + id, "ghost", "trash", "sm");
        } else if (device.kind !== "xiaozhi" && supports("firmware_update")) {
            update = '<label class="ayu-btn ayu-btn-ghost ayu-btn-sm ayu-speaker-file"><span>Update firmware…</span><input type="file" accept=".bin" data-speaker-file="' + escapeHtml(id) + '"></label>';
        }
        var actions = editable
            ? '<div class="ayu-assistant-actions">' + button("Rename", "assistant-speaker-rename:" + id, "ghost", null, "sm")
                + button(device.enabled ? "Turn off" : "Turn on", "assistant-speaker-enable-device:" + id, "ghost", "power", "sm")
                + (device.online && device.kind !== "xiaozhi" && supports("restart") ? button("Restart", "assistant-speaker-restart:" + id, "ghost", null, "sm") : "")
                + update
                + button("Remove", "assistant-speaker-remove:" + id, "ghost", "trash", "sm") + '</div>'
            : "";
        return '<li class="ayu-speaker"><div class="ayu-speaker-head"><div><strong>' + escapeHtml(device.name) + '</strong><small>' + escapeHtml(facts) + '</small></div>' + presence + '</div>' + stock + speakerWakeNote(device, wake) + appearanceNote + controls + announce + actions + '</li>';
    }

    function speakerPendingMarkup(item, editable) {
        var label = item.name || "New voice device";
        var note = item.approved ? "Approved. Waiting for the device to finish." : (item.ready ? "The device is showing or speaking a code. Enter it above." : "Starting to pair…");
        return '<li class="ayu-speaker-pending"><div><strong>' + escapeHtml(label) + '</strong><small>' + escapeHtml(note) + '</small></div>' + (editable ? button("Dismiss", "assistant-speaker-reject:" + item.pair_id, "ghost", "trash", "sm") : "") + '</li>';
    }

    function assistantSpeakersMarkup() {
        var speakers = speakerState();
        var data = speakers.data;
        var open = '<details class="ayu-assistant-more" open data-role="assistant-speakers"><summary>Voice devices</summary><div class="ayu-assistant-more-body">';
        var close = '</div></details>';
        if (!data) {
            if (!speakers.loading && !speakers.error) window.setTimeout(function () { speakersLoad(false); }, 0);
            return open + '<div class="ayu-chat-history-loading"><div class="ayu-spinner"></div>' + escapeHtml(speakers.error || "Loading speaker devices…") + '</div>' + close;
        }
        if (!speakers.loading) speakersSchedule();
        var editable = Boolean(data.editable);
        var settings = data.settings || {};
        var intro = '<p class="ayu-field-hint">Connect a voice device on your home network to talk with this computer’s assistant. No account is needed.</p>';
        var address = (data.addresses || [])[0] || "";
        var statusLine = settings.enabled
            ? (data.running ? "Ready for devices on your home network." : "Not running.")
            : "Off. No port is open.";
        var power = '<div class="ayu-assistant-actions"><span class="ayu-assistant-note">' + escapeHtml(statusLine) + '</span>'
            + (editable ? button(settings.enabled ? "Turn off" : "Turn on speaker devices", "assistant-speaker-enable", settings.enabled ? "ghost" : "primary", "power", "sm") : "") + '</div>';
        var problems = (data.error ? '<p class="ayu-assistant-warning">' + escapeHtml(data.error) + '</p>' : "")
            + (settings.enabled && !data.assistant_mode_enabled ? '<p class="ayu-assistant-warning">Assistant mode is off, so speakers cannot answer yet. Turn it on above.</p>' : "")
            + (editable ? "" : '<p class="ayu-assistant-note">Only an admin on this computer (localhost) can pair or change speaker devices.</p>');
        if (!settings.enabled) return open + intro + power + problems + close;
        var pairForm = editable
            ? '<div class="ayu-field"><span class="ayu-field-label">Add a device</span><div class="ayu-assistant-step-row ayu-speaker-pair"><input class="ayu-input" type="text" inputmode="numeric" autocomplete="off" maxlength="7" placeholder="6-digit code" aria-label="Pairing code" data-speaker-field="code" value="' + escapeHtml(speakers.code) + '"><input class="ayu-input" type="text" maxlength="40" placeholder="Name, e.g. Kitchen" aria-label="Device name" data-speaker-field="name" value="' + escapeHtml(speakers.name) + '">' + button("Pair", "assistant-speaker-pair", "primary", "shield", "sm") + '</div><span class="ayu-field-hint">Connect the device to the same network as this computer and start pairing on the device. Enter the code it shows or speaks.</span></div>'
            : "";
        var pending = (data.pending || []).length
            ? '<ul class="ayu-speaker-list">' + data.pending.map(function (item) { return speakerPendingMarkup(item, editable); }).join("") + '</ul>'
            : "";
        var devices = (data.devices || []).length
            ? '<ul class="ayu-speaker-list">' + data.devices.map(function (device) { return speakerDeviceMarkup(device, editable, data.wake, data.appearance); }).join("") + '</ul>'
            : '<p class="ayu-assistant-note">No device is paired yet.</p>';
        var stockUrl = settings.allow_stock_xiaozhi && address ? '<p class="ayu-assistant-note">In the device’s Wi-Fi setup page, set the OTA address to <code class="ayu-code">http://' + escapeHtml(address) + ':' + Number(settings.http_port) + '/xiaozhi/ota/</code></p>' : "";
        var stock = '<label class="ayu-checkbox"><input type="checkbox" data-speaker-stock="1"' + (settings.allow_stock_xiaozhi ? " checked" : "") + (editable ? "" : " disabled") + '><div><span>Also allow stock XiaoZhi firmware</span><small>Unchanged XiaoZhi firmware can use this computer without reflashing. It cannot encrypt, so anyone on your Wi-Fi could listen. AutoYou firmware does not need this.</small></div></label>';
        var networkDetails = '<details class="ayu-assistant-more"><summary>Connection details and other devices</summary><div class="ayu-assistant-more-body">'
            + (address ? '<p class="ayu-assistant-note">Server address: ' + escapeHtml(address) + '</p>' : "") + stock + stockUrl + '</div></details>';
        return open + intro + power + problems + pairForm + pending + devices + networkDetails + close;
    }

    async function speakersSend(url, payload, method) {
        var options = { method: method || "POST", headers: { "Content-Type": "application/json" } };
        if (payload !== undefined) options.body = JSON.stringify(payload);
        var data = await requestJson(url, options);
        if (data && data.devices) speakersApply(data, false);
        return data;
    }

    async function handleSpeakerAction(action) {
        var speakers = speakerState();
        var data = speakers.data || {};
        if (!data.editable) {
            setNotice("error", "Only an admin on this computer (localhost) can change speaker devices.");
            return;
        }
        var split = action.indexOf(":");
        var verb = split < 0 ? action : action.slice(0, split);
        var id = split < 0 ? "" : action.slice(split + 1);
        var device = (data.devices || []).filter(function (item) { return item.device_id === id; })[0];
        var base = "/api/assistant-devices/" + encodeURIComponent(id);
        if (verb === "assistant-speaker-enable") {
            var turnOn = !(data.settings && data.settings.enabled);
            var saved = await speakersSend("/api/assistant-devices/settings", { enabled: turnOn });
            setNotice(saved.error ? "error" : "success", saved.error || (turnOn ? "Speaker devices are on. If Windows asks, allow AutoYou on private networks." : "Speaker devices are off."));
            return;
        }
        if (verb === "assistant-speaker-pair") {
            var paired = await speakersSend("/api/assistant-devices/pair", { code: speakers.code, name: speakers.name });
            speakers.code = "";
            speakers.name = "";
            setNotice("success", "Approved " + ((paired.approved && paired.approved.mac) || "the device") + ". It connects in a few seconds.");
            renderApp({ passive: true });
            return;
        }
        if (verb === "assistant-speaker-reject") {
            await speakersSend("/api/assistant-devices/pending/" + encodeURIComponent(id) + "/reject", {});
            return;
        }
        if (!device) return;
        if (verb === "assistant-speaker-rename") {
            var name = window.prompt("Name this speaker", device.name);
            if (name && name.trim()) await speakersSend(base, { name: name.trim() });
            return;
        }
        if (verb === "assistant-speaker-enable-device") {
            await speakersSend(base, { enabled: !device.enabled });
            return;
        }
        if (verb === "assistant-speaker-restart") {
            await speakersSend(base + "/control", { command: "reboot" });
            setNotice("success", device.name + " is restarting.");
            return;
        }
        if (verb === "assistant-speaker-announce") {
            var text = String(speakers.text[id] || "").trim();
            if (!text) { setNotice("error", "Type what to say."); return; }
            await speakersSend(base + "/announce", { text: text });
            speakers.text[id] = "";
            setNotice("success", "Announced on " + device.name + ".");
            renderApp({ passive: true });
            return;
        }
        if (verb === "assistant-speaker-update-cancel") {
            await speakersSend(base + "/firmware", undefined, "DELETE");
            return;
        }
        if (verb === "assistant-speaker-remove") {
            if (!window.confirm("Remove " + device.name + "?\n\nIt stops working with this computer until it is paired again.")) return;
            await speakersSend(base, undefined, "DELETE");
            setNotice("success", device.name + " was removed.");
        }
    }

    function speakerSettingChanged(target) {
        var setting = target.getAttribute("data-speaker-setting");
        var id = target.getAttribute("data-speaker-id");
        var tools = { volume: "self.audio_speaker.set_volume", brightness: "self.screen.set_brightness", theme: "self.screen.set_theme", robot_view: "self.screen.set_robot_view" };
        if (!tools[setting]) return;
        var args = {};
        args[setting] = (setting === "theme" || setting === "robot_view") ? target.value : Number(target.value);
        speakersSend("/api/assistant-devices/" + encodeURIComponent(id) + "/control", { tool: tools[setting], arguments: args }).catch(function (error) {
            setNotice("error", (error && error.message) || "The speaker did not change.");
        });
    }

    async function speakerFirmwareChosen(target) {
        var id = target.getAttribute("data-speaker-file");
        var file = target.files && target.files[0];
        target.value = "";
        if (!file) return;
        if (!window.confirm("Send " + file.name + " to this speaker?\n\nIt installs the image and restarts. Choose only a firmware built for this board.")) return;
        try {
            var data = await requestJson("/api/assistant-devices/" + encodeURIComponent(id) + "/firmware", {
                method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file
            });
            speakersApply(data, false);
            setNotice("success", data.installing ? "Installing version " + data.update.version + "…" : "Version " + data.update.version + " installs when the speaker next connects.");
        } catch (error) {
            setNotice("error", (error && error.message) || "The update could not be sent.");
        }
    }

    function assistantPanelMarkup() {
        var assistant = assistantState();
        if (!assistant.open) return "";
        var status = assistant.status;
        if (!status) {
            return '<section class="ayu-assistant-panel"><div class="ayu-chat-history-loading"><div class="ayu-spinner"></div>' + escapeHtml(assistant.error || "Loading Assistant mode…") + '</div></section>';
        }
        var editable = assistantEditable(status);
        var draft = assistant.draft || assistantDraftFromStatus(status);
        var training = status.voice_training || { matching: [], other_clips: 0 };
        var liveSessions = Object.keys((status.live && status.live.sessions) || {}).length;
        var callSessions = ((status.live && status.live.call_mode_sessions) || []).length;
        var steps = assistantSetupSteps(status, draft);
        var nextStep = steps.filter(function (step) { return !step.done && !step.skipped; })[0];
        var stepsMarkup = steps.map(function (step, index) {
            var stateClass = step.skipped ? "skipped" : (step.done ? "done" : (nextStep && nextStep.id === step.id ? "current" : "upcoming"));
            return '<li class="ayu-assistant-step ' + stateClass + '"><span class="ayu-assistant-step-n" aria-hidden="true">' + (step.done && !step.skipped ? icon("check") : String(index + 1)) + '</span><div class="ayu-assistant-step-body"><strong>' + escapeHtml(step.title) + '</strong><small>' + escapeHtml(step.detail) + '</small>' + assistantStepBody(step, status, draft, editable) + '</div></li>';
        }).join("");
        var choices = [
            ["both", "Recorded voice + text (recommended)", "Start with your wake phrase. The computer checks both the sound and the words before sending a message."],
            ["voice", "Recorded voice only", "A sound match starts a command without checking the words. Similar speech can trigger it."],
            ["text", "Typed text only", "No recordings needed. Speech is transcribed on this computer and discarded unless it starts with the wake phrase."]
        ].map(function (choice) {
            return '<label class="ayu-assistant-choice' + (draft.confirm === choice[0] ? " selected" : "") + '"><input type="radio" name="assistant-confirm" value="' + choice[0] + '" data-assistant-field="confirm"' + (draft.confirm === choice[0] ? " checked" : "") + (editable ? "" : " disabled") + '><span><strong>' + escapeHtml(choice[1]) + '</strong><small>' + escapeHtml(choice[2]) + '</small></span></label>';
        }).join("");
        var disabled = editable ? "" : " disabled";
        var fineTune = '<details class="ayu-assistant-more"><summary>Fine-tune recognition</summary><div class="ayu-assistant-more-body">'
            + '<div class="ayu-field"><span class="ayu-field-label">How the wake word is recognised</span><div class="ayu-assistant-choices">' + choices + '</div></div>'
            + '<div class="ayu-assistant-grid">'
            + '<div class="ayu-field"><span class="ayu-field-label">Sensitivity · ' + Number(draft.sensitivity || 50) + '%</span><input type="range" min="0" max="100" step="5" data-assistant-field="sensitivity" value="' + Number(draft.sensitivity || 50) + '"' + disabled + '><span class="ayu-field-hint">Higher wakes more easily; lower wakes less by accident.</span></div>'
            + '<div class="ayu-field"><span class="ayu-field-label">Listen after the wake word</span><select class="ayu-select" data-assistant-field="listen_seconds"' + disabled + '>' + [5, 8, 12, 20].map(function (seconds) { return '<option value="' + seconds + '"' + (Number(draft.listen_seconds) === seconds ? " selected" : "") + '>' + seconds + ' seconds</option>'; }).join("") + '</select><span class="ayu-field-hint">How long to wait for you to start speaking.</span></div>'
            + '</div>'
            + assistantCheckbox("use_voice_training_clips", "Learn from Voice Training clips", (training.matching.length === 1 ? "1 clip says" : training.matching.length + " clips say") + " the word; " + (training.other_clips === 1 ? "1 other teaches" : training.other_clips + " others teach") + " it what to ignore.", draft, editable)
            + '</div></details>';
        var permissions = '<details class="ayu-assistant-more" open><summary>Where it listens and what devices may do</summary><div class="ayu-assistant-more-body"><div class="ayu-assistant-grid">' + assistantPermissionFields(draft, editable) + '</div></div></details>';
        var unavailable = status.available ? "" : '<p class="ayu-assistant-warning">Devices cannot use Assistant mode until call audio and AutoYou Agents for calls are on in Video &amp; Calls.</p>';
        var listening = Boolean(assistant.listen);
        var liveLine = [
            liveSessions ? liveSessions + " device" + (liveSessions === 1 ? " is" : "s are") + " listening for the wake word" : "",
            callSessions ? callSessions + " call" + (callSessions === 1 ? " is" : "s are") + " in Assistant mode" : ""
        ].filter(Boolean).join(" · ") || "No device is listening right now. Phones and computers listen when Assistant mode is on in their settings or during a call.";
        return '<section class="ayu-assistant-panel" aria-label="Assistant mode">'
            + '<div class="ayu-assistant-head"><div><h3>Assistant mode</h3><p>A wake word for ' + escapeHtml(status.assistant_name) + '. Say it from any connected phone, computer, Raspberry Pi, or this page, and the next thing you say goes to AutoYou. Safety Recording keeps recording as before.</p></div>'
            + '<div class="ayu-assistant-status">' + badge(status.enabled ? "On" : "Off", status.enabled ? "green" : "gray") + badge(status.ready ? "Ready" : "Needs setup", status.ready ? "green" : "amber") + (editable ? "" : badge("View only", "gray")) + '</div></div>'
            + assistantLockNote(status)
            + unavailable
            + (assistantSetupView ? assistantSpeakersMarkup() : "")
            + assistantFlowMarkup(status)
            + '<ol class="ayu-assistant-steps" aria-label="Set up the wake word">' + stepsMarkup + '</ol>'
            + permissions
            + assistantWebsiteMarkup(draft, editable)
            + (assistantSetupView ? "" : assistantSpeakersMarkup())
            + fineTune
            + (editable ? '<div class="ayu-assistant-actions">' + button("Save settings", "assistant-save", "primary", "save", "sm") + '</div>' : "")
            + '<div class="ayu-assistant-foot"><p class="ayu-assistant-note">' + escapeHtml(liveLine) + '</p>' + button(listening ? "Stop listening here" : "Listen in this browser", "assistant-listen-toggle", listening ? "primary" : "ghost", "wave", "sm") + '</div>'
            + '</section>';
    }

    // Permissions screen: the same settings, next to the other capture permissions.
    function assistantPermissionsPanel() {
        var assistant = assistantState();
        var status = assistant.status;
        var title = "Assistant mode (wake word)";
        var subtitle = "Whether the wake word works, and what connected devices may do with it.";
        if (!status) {
            if (!assistant.loading && !assistant.error) assistantLoadStatus(false);
            return panel(title, subtitle, '<div class="ayu-chat-history-loading"><div class="ayu-spinner"></div>' + escapeHtml(assistant.error || "Loading Assistant mode…") + '</div>');
        }
        var editable = assistantEditable(status);
        var draft = assistant.draft || assistantDraftFromStatus(status);
        var body = assistantLockNote(status)
            + assistantCheckbox("enabled", "Allow Assistant mode", "Connected devices and the admin page can wake AutoYou with the wake word. Nothing is transcribed before the word.", draft, editable)
            + assistantPermissionFields(draft, editable)
            + '<p class="ayu-assistant-note">Wake word: <strong>“' + escapeHtml(status.wake_phrase) + '”</strong> · ' + escapeHtml(status.ready ? "ready" : "needs setup") + '</p>'
            + '<div class="ayu-inline-actions">' + (editable ? button("Save Assistant mode permissions", "assistant-save", "primary", "save") : "") + button("Set up the wake word", "assistant-open-setup", "ghost", "mic") + '</div>';
        return panel(title, subtitle, body);
    }

    // A browser already listening restarts with the saved word, sensitivity and
    // listening time, as devices refetch their model when these change.
    async function assistantRefreshBrowserListener() {
        var assistant = assistantState();
        if (!assistant.listen) return;
        await assistantStopListening();
        try {
            await assistantStartListening();
        } catch (error) {
            setNotice("error", (error && error.message) || "Listening in this browser stopped.");
        }
    }

    async function handleAssistantAction(action) {
        var assistant = assistantState();
        if (action === "assistant-panel-toggle") {
            assistant.open = !assistant.open;
            renderApp();
            if (assistant.open) await assistantLoadStatus(true);
            return;
        }
        if (action === "assistant-open-setup") {
            window.open(assistantWebsitePath() + "?settings=server", "_blank", "noopener,noreferrer");
            return;
        }
        if (action === "assistant-call-toggle") { assistantToggleCallMode(); return; }
        if (action === "assistant-test") { await assistantTest(); return; }
        if (action.indexOf("assistant-speaker-") === 0) { await handleSpeakerAction(action); return; }
        if (action === "assistant-listen-toggle") {
            if (assistant.listen) await assistantStopListening();
            else await assistantStartListening();
            return;
        }
        if (!assistantEditable(assistant.status)) {
            setNotice("error", "Only an admin on this computer (localhost) can change Assistant mode.");
            return;
        }
        if (action === "assistant-save") {
            await assistantSaveSettings();
            setNotice("success", "Assistant mode saved.");
            await assistantRefreshBrowserListener();
            return;
        }
        if (action === "assistant-device-link") {
            var made = await postJson("/api/assistant-mode/device-link", {});
            var home = getByPath(state.bootstrap, "status.home_network", null);
            var bases = (home && Array.isArray(home.admin_urls)) ? home.admin_urls : [];
            var base = bases.length ? String(bases[0]).replace(/\/+$/, "") : window.location.origin;
            assistant.deviceLink = {
                url: base + made.path + "?" + encodeURIComponent(made.param) + "=" + encodeURIComponent(made.token),
                days: made.days,
                localOnly: !bases.length
            };
            renderApp({ passive: true });
            return;
        }
        if (action === "assistant-device-link-copy") {
            var copyLink = assistant.deviceLink && assistant.deviceLink.url;
            if (copyLink && navigator.clipboard) {
                await navigator.clipboard.writeText(copyLink);
                setNotice("success", "Device link copied.");
            }
            return;
        }
        if (action === "assistant-enable-toggle") {
            await assistantSaveSettings({ enabled: !(assistant.status && assistant.status.enabled) });
            setNotice("success", assistant.status.enabled ? "Assistant mode is on." : "Assistant mode is off.");
            if (!assistant.status.enabled) await assistantStopListening();
            else await assistantRefreshBrowserListener();
            return;
        }
        if (action === "assistant-record-sample") { await assistantRecordSample(); return; }
        if (action === "assistant-train") {
            await assistantSaveSettings();
            var trained = await postJson("/api/assistant-mode/train", {});
            assistant.status = trained.status || assistant.status;
            assistant.draft = assistantDraftFromStatus(assistant.status);
            var report = trained.report || {};
            var skipped = Array.isArray(report.rejected) ? report.rejected.length : 0;
            var similar = Array.isArray(report.warnings) && report.warnings.indexOf("similar_to_other_speech") >= 0;
            var trainNote = "Wake word trained from " + Number(report.templates || 0) + " recordings" + (report.voice_training_templates ? " and " + report.voice_training_templates + " Voice Training clips" : "") + ".";
            if (skipped) trainNote += " " + skipped + " recording" + (skipped === 1 ? " was" : "s were") + " not used. Use clear, consistent recordings.";
            if (similar) trainNote += " It resembles other speech; clearer recordings may help.";
            setNotice(skipped || similar ? "info" : "success", trainNote + " Now test it.");
            await assistantRefreshBrowserListener();
            return;
        }
        if (action === "assistant-clear-samples") {
            await requestJson("/api/assistant-mode/samples", { method: "DELETE" });
            await assistantLoadStatus(true);
            return;
        }
        if (action.indexOf("assistant-sample-delete:") === 0) {
            await requestJson("/api/assistant-mode/samples/" + encodeURIComponent(action.slice("assistant-sample-delete:".length)), { method: "DELETE" });
            await assistantLoadStatus(true);
        }
    }

    // ---- Assistant mode during the admin page's own voice call ----------------------
    // The call is a device like any other: it may switch itself to wake-word
    // answers (assistant_call_mode) when the server allows devices to.
    function chatCallAssistant() {
        var call = state.chat.call;
        if (!call.assistant) call.assistant = { offered: false, enabled: false, forced: false, phrase: "", state: "", reason: "" };
        return call.assistant;
    }

    function assistantToggleCallMode() {
        var assistant = chatCallAssistant();
        if (assistant.forced) {
            setNotice("info", "Every call answers only after the wake word. Change this in Permissions on this computer.");
            return;
        }
        if (!chatSendCallControl({ event: "assistant_call_mode", enabled: !assistant.enabled })) {
            setNotice("error", "The call is not connected yet.");
            return;
        }
        assistant.pending = true;
        renderApp({ passive: true });
    }

    function chatCallAssistantEvent(event, payload) {
        var assistant = chatCallAssistant();
        if (event === "server_capabilities") {
            var capability = (payload.capabilities || {}).assistant_mode || {};
            assistant.offered = Boolean(capability.call_toggle);
            assistant.forced = Boolean(capability.enabled && capability.call_mode_forced);
            assistant.phrase = String(capability.wake_phrase || assistant.phrase || "");
            if (assistant.forced) assistant.enabled = true;
            if (!capability.enabled) assistant.enabled = false;
            return true;
        }
        if (event === "assistant_call_mode") {
            assistant.pending = false;
            assistant.enabled = Boolean(payload.enabled);
            assistant.forced = Boolean(payload.forced);
            if (payload.wake_phrase) assistant.phrase = String(payload.wake_phrase);
            var reasons = {
                disabled: "Assistant mode is off on this server. An admin on this computer can turn it on in Chat & History.",
                not_allowed: "This server does not let calls switch to Assistant mode. An admin on this computer can allow it in Permissions."
            };
            if (payload.reason && reasons[payload.reason]) setNotice("error", reasons[payload.reason]);
            return true;
        }
        if (event === "assistant_state") {
            assistant.state = String(payload.state || "");
            return true;
        }
        return false;
    }

    function chatCallAssistantMarkup() {
        var assistant = chatCallAssistant();
        if (!assistant.offered && !assistant.forced) return "";
        var phrase = assistant.phrase || "the wake word";
        var line = !assistant.enabled
            ? "AutoYou answers everything you say. Turn on Assistant mode to answer only after “" + phrase + "”."
            : ({ listening: "Heard you — go ahead…", thinking: "Working on it…" }[assistant.state] || "Answers only after “" + phrase + "”. The call carries on as usual.");
        return '<div class="ayu-chat-call-assistant' + (assistant.enabled ? " on" : "") + '"><button type="button" class="ayu-chat-assistant-pill' + (assistant.enabled ? " on" : "") + '" data-action="assistant-call-toggle" aria-pressed="' + String(Boolean(assistant.enabled)) + '"' + (assistant.pending ? " disabled" : "") + ' title="' + (assistant.forced ? "Every call uses the wake word on this server" : "Answer only after the wake word in this call") + '"><span></span>Assistant mode' + (assistant.enabled ? " · on" : "") + '</button><small>' + escapeHtml(line) + '</small></div>';
    }

    function assistantFieldChanged(target) {
        var assistant = assistantState();
        if (!assistant.draft) return false;
        var field = target.getAttribute("data-assistant-field");
        if (!field) return false;
        if (target.type === "checkbox") assistant.draft[field] = target.checked;
        else if (target.type === "radio") { if (target.checked) assistant.draft[field] = target.value; }
        else if (field === "sensitivity" || field === "listen_seconds") assistant.draft[field] = Number(target.value);
        else assistant.draft[field] = target.value;
        return true;
    }

    function renderChatHistoryScreen() {
        var chat = state.chat;
        var serverName = firstNonBlank([
            getByPath(state.bootstrap, "admin.server_name", ""),
            getByPath(bootstrapConfig(), "server.name", "")
        ], "AutoYou-Server");
        var filters = ["all", "voice", "files", "training"].map(function (filter) {
            var label = { all: "All", voice: "Voice", files: "Files", training: "Training" }[filter];
            return '<button type="button" class="' + (chat.filter === filter ? "active" : "") + '" data-action="chat-filter:' + filter + '">' + label + '</button>';
        }).join("");
        var messageMarkup = chat.view === "training"
            ? chatTrainingLibraryMarkup()
            : (chat.loading && !chat.messages.length
                ? '<div class="ayu-chat-empty"><div class="ayu-spinner"></div><span>Opening conversation…</span></div>'
                : chatFilesPanelMarkup() + (chat.messages.length
                    ? chat.messages.map(chatMessageMarkup).join("")
                    : ""));
        var composerAttachmentMarkup = chat.attachments.map(function (attachment, index) { return chatAttachmentMarkup(attachment, index); }).join("");
        var recordingMarkup = chat.recording
            ? '<div class="ayu-chat-recording"><span class="ayu-chat-recording-dot"></span><strong>' + (chat.recording.phase === "stopping" ? "Saving voice note…" : "Recording voice note") + '</strong><span>' + Math.max(0, Math.round((Date.now() - chat.recording.startedAt) / 1000)) + 's</span></div>'
            : "";
        var inputValue = escapeHtml(chat.composer || "");
        var counterpart = chatThreadIdentity();
        // ↑ asks AutoYou inside this conversation; only "Send to" reaches the device itself.
        var deviceLive = !counterpart.is_self && chat.view !== "training" && Boolean(chat.selected && chat.selected.live);
        var replyContextMarkup = counterpart.is_self || chat.view === "training"
            ? ""
            : '<div class="ayu-chat-reply-context">' + chatFaceMarkup({ is_self: true }, "row") + '<span>You are in the conversation with <strong>' + escapeHtml(counterpart.name) + '</strong>. ↑ asks AutoYou here. '
                + (deviceLive ? '<em>Send to ' + escapeHtml(counterpart.name) + '</em> delivers your own words to that device.' : escapeHtml(counterpart.name) + ' is not connected, so your own words cannot reach it now.') + '</span></div>';
        var deviceReplyMarkup = deviceLive
            ? '<button type="button" class="ayu-chat-device-reply" data-action="chat-reply-device" title="Deliver this text to the device as your own message. AutoYou is not asked." ' + (isActionPending("chat-reply-device") ? "disabled" : "") + '>' + (isActionPending("chat-reply-device") ? "Sending…" : "Send to " + escapeHtml(counterpart.name)) + '</button>'
            : "";
        var agentOverview = getByPath(state.bootstrap, "agents.agent_overview", []);
        var mediaFactoryInstalled = Array.isArray(agentOverview) && agentOverview.some(function (agent) {
            return agent && agent.agent_name === "media_generation_agent" && agent.installed;
        });
        var mediaFactoryButton = mediaFactoryInstalled
            ? '<a class="ayu-btn ayu-btn-secondary ayu-btn-sm" href="/agent/media_generation_agent/" target="_blank" rel="noopener" title="Open Media Factory Studio for long-running videos and image editing">Media Factory</a>'
            : "";
        return '<div class="ayu-screen ayu-chat-screen"><div class="ayu-chat-heading"><div><span class="ayu-chat-eyebrow">AutoYou workspace</span><h1>Chat &amp; History</h1><p>One calm place for conversations, voice notes, files, and live calls with your server.</p></div><div class="ayu-chat-heading-actions"><button type="button" class="ayu-btn ayu-btn-secondary ayu-btn-sm ayu-chat-history-toggle" data-action="chat-history-toggle" aria-expanded="' + Boolean(chat.mobileHistoryOpen) + '">Conversations</button><span class="ayu-chat-server-pill"><span></span>Server connected</span>' + mediaFactoryButton + assistantHeadingButton()
            + button("New chat", "chat-new", "primary", "plus", "sm") + '</div></div><div class="ayu-chat-workspace' + (chat.mobileHistoryOpen ? ' history-open' : '') + '"><aside class="ayu-chat-history"><div class="ayu-chat-history-top"><div><span class="ayu-chat-eyebrow">Your workspace</span><h2>Conversations</h2></div>'
            + button("Refresh", "chat-refresh", "ghost", "refresh", "sm") + '</div><label class="ayu-chat-search"><span>⌕</span><input data-role="chat-search" type="search" value="' + escapeHtml(chat.search || "") + '" placeholder="Search messages and sessions" aria-label="Search conversations"></label><div class="ayu-chat-filters">' + filters + '</div><div class="ayu-chat-history-list">'
            + (chat.loading && !chat.sessions.length ? '<div class="ayu-chat-history-loading"><div class="ayu-spinner"></div>Loading history…</div>' : chatSessionListMarkup())
            + '</div>' + chatSelfCardMarkup() + '</aside><section class="ayu-chat-thread">' + chatThreadHeadMarkup(serverName) + '<div class="ayu-chat-transcript" data-keep-scroll="chat-transcript:' + escapeHtml(String(chat.userId || "") + "/" + String(chat.sessionId || "")) + '">'
            + renderChatCallCard() + '<div class="ayu-chat-message-list" data-role="chat-messages" aria-live="polite" aria-relevant="additions">' + messageMarkup + '</div>' + '</div><div class="ayu-chat-composer"' + (chat.view === "training" ? " hidden" : "") + '>' + replyContextMarkup + '<div class="ayu-chat-attachment-tray">' + composerAttachmentMarkup + recordingMarkup + assistantListeningMarkup() + '</div><textarea data-role="chat-input" rows="2" placeholder="Message ' + escapeHtml(serverName) + '…">' + inputValue + '</textarea><div class="ayu-chat-turn-controls" data-role="chat-turn-controls">' + chatTurnControlsMarkup() + '</div><div class="ayu-chat-composer-footer"><div class="ayu-chat-composer-tools"><button type="button" data-action="chat-file-select" aria-label="Attach file" title="Attach file">＋</button><button type="button" data-action="chat-record-toggle" class="' + (chat.recording ? "active" : "") + '" aria-label="Record voice note" title="Record voice note">♩</button><button type="button" data-action="chat-call-toggle" class="ayu-chat-call-tool" aria-label="Start voice call" title="Start voice call">◉</button><button type="button" data-action="assistant-listen-toggle" class="ayu-chat-assistant-tool' + (assistantState().listen ? " active" : "") + '" aria-label="Listen for the wake word" title="' + (assistantState().listen ? "Stop listening for the wake word" : "Listen for the wake word in this browser") + '">◎</button><input type="file" data-role="chat-file-input" multiple accept="image/*,video/*,audio/*,.pdf,.txt,.md,.csv,.json"></div><div class="ayu-chat-composer-hint">Enter to send · Shift+Enter for a new line</div>' + deviceReplyMarkup + '<button type="button" class="ayu-chat-send" data-action="chat-send" aria-label="Send message" title="Send message">↑</button></div></div></section></div></div>';
    }

    async function sendChatTurn() {
        var input = root && root.querySelector('[data-role="chat-input"]');
        if (input) state.chat.composer = input.value;
        var text = String(state.chat.composer || "").trim();
        var attachments = state.chat.attachments.slice();
        if (!text && !attachments.length) return;
        var metadata = state.bootstrap && state.bootstrap.metadata;
        if (!metadata || metadata.chat_ui_protocol !== 1) {
            setNotice("error", "Server restart required. Restart AutoYou Server, then reload this page. Your message has not been sent.");
            return;
        }
        state.chat.userId = state.chat.userId || chatDefaultUserId();
        state.chat.sessionId = state.chat.sessionId || chatUuid("admin-chat");
        if (chatConversationTurns(state.chat.userId, state.chat.sessionId).length >= 20) {
            setNotice("error", "There are already 20 pending messages in this conversation.");
            return;
        }
        var requestId = chatUuid("turn");
        var userMessage = {
            role: "user",
            author: "self",
            content: text || "Please process the attached file.",
            timestamp: Date.now(),
            attachments: attachments,
            pending: true,
            requestId: requestId,
            deliveryState: "queued"
        };
        state.chat.messages.push(userMessage);
        state.chat.composer = "";
        state.chat.attachments = [];
        var pendingTitle = state.chat.selected ? "" : String(state.chat.pendingTitle || "");
        state.chat.selected = state.chat.selected || {
            user_id: state.chat.userId,
            session_id: state.chat.sessionId,
            title: pendingTitle || text.slice(0, 96) || "Conversation",
            auto_title: text.slice(0, 96) || "Conversation",
            custom_title: Boolean(pendingTitle)
        };
        state.chat.pendingTitle = "";
        state.chat.mobileHistoryOpen = false;
        state.chat.turns.push({
            id: requestId, userId: state.chat.userId, sessionId: state.chat.sessionId,
            message: userMessage, messages: state.chat.messages, attachments: attachments,
            pendingTitle: pendingTitle, status: "queued", dispatched: false, accepted: false,
            cancelRequested: false
        });
        renderApp();
        chatPumpQueue(state.chat.userId, state.chat.sessionId);
    }

    var chatViewportFrame = 0, chatViewportBaseline = 0, chatViewportWidth = 0;

    function scheduleChatViewport() {
        if (chatViewportFrame) return;
        chatViewportFrame = window.requestAnimationFrame(function () {
            chatViewportFrame = 0;
            syncChatViewport();
        });
    }

    function syncChatViewport() {
        if (!root) return;
        var workspace = root.querySelector(".ayu-chat-workspace");
        if (!workspace || window.innerWidth > 720) {
            root.classList.remove("ayu-chat-keyboard-open");
            if (workspace) workspace.style.removeProperty("--ayu-chat-available-height");
            return;
        }
        var viewport = window.visualViewport;
        if (viewport && viewport.scale > 1.05) return;
        var height = viewport ? viewport.height : window.innerHeight;
        if (Math.abs(chatViewportWidth - window.innerWidth) > 40) chatViewportBaseline = height;
        chatViewportWidth = window.innerWidth;
        chatViewportBaseline = Math.max(chatViewportBaseline, height);
        var focused = document.activeElement && document.activeElement.getAttribute("data-role") === "chat-input";
        var keyboard = Boolean(focused && Math.max(chatViewportBaseline, window.innerHeight) - height > 120);
        root.classList.toggle("ayu-chat-keyboard-open", keyboard);
        var bottom = height + (viewport ? viewport.offsetTop : 0);
        var available = Math.max(170, bottom - workspace.getBoundingClientRect().top - 12);
        workspace.style.setProperty("--ayu-chat-available-height", Math.floor(available) + "px");
    }

    function chatConversationTurns(userId, sessionId) {
        return (state.chat.turns || []).filter(function (turn) {
            return turn.userId === userId && turn.sessionId === sessionId
                && ["completed", "stopped", "failed"].indexOf(turn.status) < 0;
        });
    }

    function chatTurnStatusMarkup(message) {
        if (!message.requestId) return "";
        var labels = { queued: "Queued", sending: "Sending", thinking: "Thinking", stopping: "Stopping", reconnecting: "Reconnecting", stopped: "Stopped", failed: "Could not complete", completed: "Sent" };
        var queued = (state.chat.turns || []).find(function (turn) { return turn.id === message.requestId; });
        var remove = message.deliveryState === "queued" && queued && !queued.dispatched
            ? '<button type="button" data-action="chat-remove-queued:' + escapeHtml(message.requestId) + '" aria-label="Remove queued message">Remove</button>' : "";
        return '<small class="ayu-chat-pending" data-chat-request-id="' + escapeHtml(message.requestId) + '" role="status">'
            + escapeHtml(labels[message.deliveryState] || "") + remove + '</small>';
    }

    function chatTurnControlsMarkup() {
        var turns = chatConversationTurns(state.chat.userId, state.chat.sessionId);
        var active = turns.find(function (turn) { return turn.dispatched; });
        var queued = turns.filter(function (turn) { return !turn.dispatched; }).length;
        var label = active ? ({ sending: "Sending", thinking: "Thinking", queued: "Waiting at server", stopping: "Stopping", reconnecting: "Reconnecting" }[active.status] || "Thinking") : "";
        return '<span role="status" aria-live="polite">' + escapeHtml([label, queued ? queued + " queued" : ""].filter(Boolean).join(" - ")) + '</span>'
            + (active ? button(active.status === "stopping" ? "Stopping" : "Stop", "chat-stop", "secondary", "stop", "sm", active.status === "stopping" ? "disabled" : "") : "");
    }

    function syncChatTurnControls() {
        if (!root) return;
        var controls = root.querySelector('[data-role="chat-turn-controls"]');
        if (controls) {
            var markup = chatTurnControlsMarkup();
            if (controls._chatMarkup !== markup) { controls.innerHTML = markup; controls._chatMarkup = markup; }
        }
        (state.chat.turns || []).forEach(function (turn) {
            var marker = root.querySelector('[data-chat-request-id="' + turn.id + '"]');
            if (marker) {
                var statusMarkup = chatTurnStatusMarkup(turn.message);
                if (marker.outerHTML !== statusMarkup) marker.outerHTML = statusMarkup;
            }
        });
        var send = root.querySelector('[data-action="chat-send"]');
        var input = root.querySelector('[data-role="chat-input"]');
        if (send) {
            var busy = chatConversationTurns(state.chat.userId, state.chat.sessionId).length > 0;
            send.setAttribute("aria-label", busy ? "Queue message" : "Send message");
            send.title = busy ? "Queue message" : "Send message";
            send.disabled = !String(input ? input.value : state.chat.composer).trim() && !state.chat.attachments.length;
        }
    }

    async function chatTurnRequest(url, payload) {
        var controller = new AbortController();
        var timer = setTimeout(function () { controller.abort(); }, payload ? 30000 : 10000);
        try {
            return await requestJson(url, payload ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload), signal: controller.signal } : { signal: controller.signal });
        } finally { clearTimeout(timer); }
    }

    function chatUpdateTurn(turn, status) {
        turn.status = status;
        turn.message.deliveryState = status;
        turn.message.pending = status === "queued" || status === "sending";
        syncChatTurnControls();
    }

    async function stopChatTurn() {
        var turn = chatConversationTurns(state.chat.userId, state.chat.sessionId).find(function (item) { return item.dispatched; });
        if (!turn) return;
        turn.cancelRequested = true;
        chatUpdateTurn(turn, "stopping");
        if (turn.accepted) {
            await chatTurnRequest("/api/chat/requests/" + encodeURIComponent(turn.id) + "/stop", {});
            turn.stopSent = true;
        }
    }

    function chatPumpQueue(userId, sessionId) {
        var turns = chatConversationTurns(userId, sessionId);
        if (turns.some(function (turn) { return turn.dispatched; })) return;
        var turn = turns.find(function (item) { return item.status === "queued"; });
        if (!turn) return;
        turn.dispatched = true;
        chatUpdateTurn(turn, "sending");
        runChatTurn(turn).finally(function () {
            state.chat.turns = state.chat.turns.filter(function (item) { return item !== turn; });
            syncChatTurnControls();
            chatPumpQueue(userId, sessionId);
        });
    }

    async function runChatTurn(turn) {
        try {
            var outboundAttachments = (turn.attachments || []).map(function (att) {
                if (!att || typeof att !== "object") return att;
                var copy = Object.assign({}, att);
                delete copy.previewUrl;
                return copy;
            });
            var payload = {
                async: true, request_id: turn.id, message: turn.message.content,
                user_id: turn.userId, session_id: turn.sessionId,
                context: outboundAttachments.length ? [{ source: "admin-web", attachments: outboundAttachments }] : [],
                metadata: { client: "admin-web", source: "admin_web", client_request_id: turn.id }
            };
            var response;
            try { response = await chatTurnRequest("/api/chat", payload); }
            catch (acceptError) {
                if (acceptError.status && acceptError.status < 500) throw acceptError;
                chatUpdateTurn(turn, "reconnecting");
                // The server may have accepted the message before the connection broke.
                // Recover by ID without submitting the words a second time.
                try { response = await chatTurnRequest("/api/chat/requests/" + encodeURIComponent(turn.id)); }
                catch (recoverError) { throw new Error("Unable to confirm this message. Check conversation history before retrying."); }
            }
            if (response.request_id) {
                turn.accepted = true;
                turn.message.pending = false;
                var pollAttempts = 0;
                while (["completed", "stopped", "failed"].indexOf(response.status) < 0) {
                    if (turn.cancelRequested && !turn.stopSent) {
                        try {
                            await chatTurnRequest("/api/chat/requests/" + encodeURIComponent(turn.id) + "/stop", {});
                            turn.stopSent = true;
                        } catch (stopError) {}
                    }
                    chatUpdateTurn(turn, turn.cancelRequested ? "stopping" : response.status);
                    var pollDelayMs = turn.cancelRequested
                        ? 400
                        : (document.hidden ? 2000 : (pollAttempts < 4 ? 400 : (pollAttempts < 12 ? 750 : 1500)));
                    pollAttempts += 1;
                    await new Promise(function (resolve) { setTimeout(resolve, pollDelayMs); });
                    try { response = await chatTurnRequest("/api/chat/requests/" + encodeURIComponent(turn.id)); }
                    catch (pollError) {
                        if (pollError.status === 404) throw new Error("The server no longer has this request. Check conversation history before retrying.");
                        if (pollError.status === 401 || pollError.status === 403) throw new Error("Sign in again to check this response.");
                        chatUpdateTurn(turn, "reconnecting");
                        await new Promise(function (resolve) { setTimeout(resolve, 1500); });
                    }
                }
                if (response.status === "stopped") { chatUpdateTurn(turn, "stopped"); return; }
                if (response.status === "failed") throw new Error(response.error || "Chat request failed.");
                response = response.response || {};
            }
            chatUpdateTurn(turn, "completed");
            var attachments = [];
            if (response.voice_reply_audio) attachments.push(Object.assign({ kind: "audio", meta: { kind: "audio" } }, response.voice_reply_audio));
            (response.media_reply_attachments || []).forEach(function (item) {
                attachments.push(Object.assign({ kind: chatKindForMime(item.mimetype) }, item));
            });
            var answer = { role: "assistant", content: response.response || "No response returned.", timestamp: response.timestamp || Date.now(), attachments: attachments };
            turn.messages.push(answer);
            if (state.chat.userId === turn.userId && state.chat.sessionId === turn.sessionId) {
                if (state.chat.messages !== turn.messages) state.chat.messages.push(answer);
                var transcript = root && root.querySelector('[data-role="chat-messages"]');
                if (transcript) {
                    var scroller = root.querySelector(".ayu-chat-transcript");
                    var atBottom = !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
                    transcript.insertAdjacentHTML("beforeend", chatMessageMarkup(answer));
                    if (scroller && atBottom) scroller.scrollTop = scroller.scrollHeight;
                }
                else renderApp({ passive: true });
            }
            if (turn.pendingTitle) {
                try { await postJson("/api/chat/session/title", { user_id: turn.userId, session_id: turn.sessionId, title: turn.pendingTitle }); }
                catch (titleError) { setNotice("error", "The message was sent, but the conversation name was not saved."); }
            }
            ensureChatData(true).catch(function () {});
        } catch (error) {
            turn.message.pending = false;
            turn.message.failed = true;
            chatUpdateTurn(turn, "failed");
            if (state.chat.userId === turn.userId && state.chat.sessionId === turn.sessionId) setNotice("error", error.message || "Chat request failed.");
        }
    }

    // The owner's own words, delivered to the device this conversation is with.
    // Nothing is asked of AutoYou, and an undelivered reply is not kept.
    async function sendChatDeviceReply() {
        var input = root && root.querySelector('[data-role="chat-input"]');
        if (input) state.chat.composer = input.value;
        var text = String(state.chat.composer || "").trim();
        var target = state.chat.selected;
        if (!text || !target || !target.user_id) return;
        if (state.chat.attachments.length) {
            setNotice("error", "A message to the device carries text only. Remove the attachment, or use ↑ to ask AutoYou with it.");
            return;
        }
        var response = await postJson("/api/chat/session/reply", { user_id: target.user_id, message: text.slice(0, 4000) });
        if (!response || response.delivered !== true) {
            setNotice("error", (response && response.reason) || "The reply was not delivered.");
            return;
        }
        state.chat.composer = "";
        await ensureChatData(true);
        // It lands in the device's current conversation, which may be newer than the one open.
        await loadChatSession(target.user_id, response.session_id || target.session_id);
    }

    async function refreshTelegramSenders(showNotice) {
        var result = await safeRequestJson("/api/telegram/senders");
        if (result.ok) {
            state.operations.telegramSenders = result.payload;
            delete state.operations.errors.telegramSenders;
            if (showNotice) {
                setNotice("success", "Telegram Bot sender list refreshed.");
            } else {
                renderApp({ passive: true });
            }
        } else {
            state.operations.errors.telegramSenders = result.error || "Unable to load Telegram Bot senders.";
            if (showNotice) {
                setNotice("error", state.operations.errors.telegramSenders);
            } else {
                renderApp({ passive: true });
            }
        }
    }

    function currentSetupStepId() {
        return getByPath(SETUP_WIZARD_STEPS[state.setup.activeStep || 0], "id", "");
    }

    function shouldPollTelegramSenders() {
        return state.screen === "messaging" || (state.screen === "setup" && (state.setup.mode === "guided" ? state.setup.guidedStep === 4 && currentSetupAnswers().network_scope === "telegram" : currentSetupStepId() === "messaging-partner"));
    }

    function syncTelegramSenderPolling() {
        if (!shouldPollTelegramSenders()) {
            if (liveIntervals.telegramSenders) {
                window.clearInterval(liveIntervals.telegramSenders);
                liveIntervals.telegramSenders = null;
            }
            return;
        }
        if (liveIntervals.telegramSenders) {
            return;
        }
        liveIntervals.telegramSenders = window.setInterval(function () {
            if (document.hidden) {
                return;
            }
            if (!shouldPollTelegramSenders()) {
                syncTelegramSenderPolling();
                return;
            }
            if (document.querySelector("input[data-telegram-sender-id]:checked")) {
                return;
            }
            refreshTelegramSenders(false).catch(function () {});
        }, 6500);
    }

    function syncSelectedAgentWorkbenchForms(detail) {
        var selected = detail || {};
        var draftInstruction = getByPath(selected, "draft_instruction", {});
        var draftManifest = getByPath(selected, "draft.frontend_manifest", {});
        var liveFrontend = getByPath(selected, "frontend", getByPath(selected, "frontend_manifest", {}));
        var manifestSource = Object.keys(draftManifest).length ? draftManifest : liveFrontend;
        var displayName = getByPath(selected, "display_name", getByPath(selected, "agent_name", "Agent"));
        setByPath(state.forms, "agentWorkbench.draft_description", getByPath(draftInstruction, "description", ""));
        setByPath(state.forms, "agentWorkbench.draft_instructions", getByPath(draftInstruction, "instructions", ""));
        setByPath(state.forms, "agentWorkbench.frontend_ui_purpose", getByPath(manifestSource, "description", getByPath(selected, "description", "")));
        setByPath(state.forms, "agentWorkbench.frontend_app_title", getByPath(manifestSource, "title", displayName + " Website"));
        setByPath(state.forms, "agentWorkbench.frontend_local_port", getByPath(manifestSource, "recommended_port", 8094));
        setByPath(state.forms, "agentWorkbench.frontend_title", getByPath(manifestSource, "title", ""));
        setByPath(state.forms, "agentWorkbench.frontend_description", getByPath(manifestSource, "description", ""));
        setByPath(state.forms, "agentWorkbench.frontend_entry_path", getByPath(manifestSource, "entry_path", "/"));
        setByPath(state.forms, "agentWorkbench.frontend_recommended_port", getByPath(manifestSource, "recommended_port", ""));
        setByPath(state.forms, "agentWorkbench.frontend_requires_proxy", getByPath(manifestSource, "requires_proxy_registration", true) !== false);
        setByPath(state.forms, "agentWorkbench.frontend_route_mode", getByPath(selected, "frontend_control.route_mode", getByPath(manifestSource, "route_mode", "path_proxy")));
        setByPath(state.forms, "agentWorkbench.frontend_stack", getByPath(manifestSource, "frontend_stack", "fastapi_static"));
        setByPath(state.forms, "agentWorkbench.backend_stack", getByPath(manifestSource, "backend_stack", "python_fastapi"));
    }

    function applyAgentWorkbenchResponse(response, successMessage) {
        var payload = getByPath(response, "payload", null);
        if (payload && state.bootstrap) {
            setByPath(state.bootstrap, "agents", payload);
            state.agentWorkbench.payload = payload;
        }
        if (response && response.agent_name) {
            state.selectedAgentName = response.agent_name;
        }
        if (response && response.detail) {
            state.agentWorkbench.detail = response.detail;
            syncSelectedAgentWorkbenchForms(response.detail);
        }
        if (response && response.draft_test && response.agent_name) {
            state.agentWorkbench.tests[response.agent_name] = response.draft_test;
        }
        if (getByPath(response, "requires_restart", false)) {
            state.agentWorkbench.aiRestartRequired = true;
            state.agentWorkbench.aiRestartMessage = String(
                getByPath(
                    response,
                    "message",
                    "The agent registry changed. Restart AutoYou AI to update chat routing and prompt filtering."
                ) || "The agent registry changed. Restart AutoYou AI to update chat routing and prompt filtering."
            );
        }
        state.agentWorkbench.stale = false;
        var noticeMessage = successMessage !== undefined
            ? String(successMessage || "")
            : String(getByPath(response, "message", "") || "");
        if (noticeMessage) {
            setNotice(getByPath(response, "requires_restart", false) ? "warning" : "success", noticeMessage);
        } else {
            renderApp();
        }
    }

    async function ensureAgentWorkbenchDetail(force, silent) {
        var agentName = state.selectedAgentName;
        if (!agentName) {
            return;
        }
        if (!force && state.agentWorkbench.detail && !state.agentWorkbench.stale && getByPath(state.agentWorkbench.detail, "agent_name", "") === agentName) {
            return;
        }
        state.agentWorkbench.loading = true;
        renderApp();
        try {
            var response = await requestJson("/api/agents/workbench/" + encodeURIComponent(agentName));
            applyAgentWorkbenchResponse(response, silent ? "" : response.message);
        } catch (error) {
            setNotice("error", error.message || String(error));
        } finally {
            state.agentWorkbench.loading = false;
            state.agentWorkbench.stale = false;
            renderApp();
        }
    }

    function desktopAssetAgentRecord(agentName) {
        var agents = getByPath(state.desktopAssets, "payload.agents", []);
        return (Array.isArray(agents) ? agents : []).find(function (item) {
            return String(item.agent_name || "") === String(agentName || "");
        }) || null;
    }

    function activateDesktopAssetAgent(agentName) {
        var record = desktopAssetAgentRecord(agentName);
        if (!record) {
            return null;
        }
        state.desktopAssets.selectedAgent = record.agent_name;
        setByPath(state.forms, "desktopAssets.agent_name", record.agent_name);
        if (state.desktopAssets.formAgent !== record.agent_name) {
            state.desktopAssets.formAgent = record.agent_name;
            setByPath(state.forms, "desktopAssets.platform", getByPath(state.desktopAssets, "payload.platform", "windows"));
            setByPath(state.forms, "desktopAssets.app_version", "");
            setByPath(state.forms, "desktopAssets.theme", getByPath(record, "preferences.theme", "auto"));
            setByPath(state.forms, "desktopAssets.display_scale", getByPath(record, "preferences.display_scale", "auto"));
        }
        return record;
    }

    async function ensureDesktopAssets(force) {
        if (state.desktopAssets.loading || (!force && state.desktopAssets.payload)) {
            return;
        }
        state.desktopAssets.loading = true;
        state.desktopAssets.error = "";
        renderApp({ passive: true });
        try {
            state.desktopAssets.payload = await requestJson("/api/admin/desktop-assets");
            var agents = getByPath(state.desktopAssets, "payload.agents", []);
            var selected = state.desktopAssets.selectedAgent || getByPath(state.forms, "desktopAssets.agent_name", "");
            if (!desktopAssetAgentRecord(selected) && Array.isArray(agents) && agents.length) {
                selected = agents[0].agent_name;
                state.desktopAssets.formAgent = "";
            }
            if (selected) {
                activateDesktopAssetAgent(selected);
            }
        } catch (error) {
            state.desktopAssets.error = error.message || String(error);
        } finally {
            state.desktopAssets.loading = false;
            renderApp({ passive: true });
        }
    }

    async function saveDesktopAssetPreferences() {
        var agentName = state.desktopAssets.selectedAgent;
        if (!agentName) {
            throw new Error("Choose a desktop agent first.");
        }
        var preferences = await postJson("/api/admin/desktop-assets/" + encodeURIComponent(agentName) + "/preferences", {
            theme: getByPath(state.forms, "desktopAssets.theme", "auto"),
            display_scale: getByPath(state.forms, "desktopAssets.display_scale", "auto")
        });
        var record = desktopAssetAgentRecord(agentName);
        if (record) {
            record.preferences = preferences.preferences || {};
        }
        setNotice("success", "Desktop asset preferences saved for " + (record ? record.title : agentName) + ".");
        renderApp();
    }

    async function generateDesktopAssetSetupPrompt() {
        var agentName = state.desktopAssets.selectedAgent;
        if (!agentName) {
            throw new Error("Choose a desktop agent first.");
        }
        var query = new URLSearchParams({
            platform: getByPath(state.forms, "desktopAssets.platform", getByPath(state.desktopAssets, "payload.platform", "windows")),
            app_version: getByPath(state.forms, "desktopAssets.app_version", ""),
            theme: getByPath(state.forms, "desktopAssets.theme", "auto"),
            display_scale: getByPath(state.forms, "desktopAssets.display_scale", "auto")
        });
        var payload = await requestJson("/api/admin/desktop-assets/" + encodeURIComponent(agentName) + "/setup-prompt?" + query.toString());
        var record = desktopAssetAgentRecord(agentName);
        setModal({
            title: (record ? record.title : agentName) + " setup prompt",
            description: "Copy this into your own Claude, ChatGPT, or Codex workspace. AutoYou does not send the prompt to another service.",
            text: payload.prompt,
            copyValue: payload.prompt
        });
    }

    async function importDesktopAssetBundle(file) {
        var agentName = state.desktopAssets.selectedAgent;
        if (!agentName || !file) {
            return;
        }
        var form = new FormData();
        form.append("bundle", file, file.name || "desktop-assets.zip");
        var result = await requestJson("/api/admin/desktop-assets/" + encodeURIComponent(agentName) + "/import", {
            method: "POST",
            body: form
        });
        var record = desktopAssetAgentRecord(agentName);
        if (record) {
            record.asset_packs = result.asset_packs || [];
        }
        setNotice("success", "Installed " + (result.installed_pack_ids || []).length + " local desktop asset pack(s). They are stored in private app data.");
        renderApp();
    }

    async function removeDesktopAssetPack(agentName, storageId) {
        if (!agentName || !storageId) {
            return;
        }
        var result = await requestJson("/api/admin/desktop-assets/" + encodeURIComponent(agentName) + "/" + encodeURIComponent(storageId), { method: "DELETE" });
        var record = desktopAssetAgentRecord(agentName);
        if (record) {
            record.asset_packs = result.asset_packs || [];
        }
        setNotice("success", "Desktop asset pack removed from this machine.");
        renderApp();
    }

    async function refreshInteract() {
        // Nothing to show while the tab is in the background; resume when it returns.
        if (state.screen !== "interact" || state.interact.loading || state.interact.saving || document.hidden) return;
        state.interact.loading = true;
        var revision = state.interact.revision;
        try {
            var payload = await requestJson("/api/screen-listen");
            if (state.screen !== "interact" || revision !== state.interact.revision) return;
            // Camera frame numbers change many times a second. Keep them out of the
            // page markup so new pictures never rebuild the page.
            var feeds = Array.isArray(payload.video_feeds) ? payload.video_feeds : [];
            delete payload.video_feeds;
            var feedList = function (list) { return list.map(function (feed) { return feed.id + "\u0000" + feed.name; }).join("\u0001"); };
            var feedsChanged = feedList(feeds) !== feedList(state.interact.feeds || []);
            state.interact.feeds = feeds;
            interactVideoSync();
            var changed = JSON.stringify(payload) !== JSON.stringify(state.interact.payload);
            state.interact.payload = payload;
            var hadError = !!state.interact.error;
            state.interact.error = "";
            if (changed || feedsChanged || hadError) renderApp({ passive: true });
        } catch (error) {
            if (state.screen === "interact" && revision === state.interact.revision && state.interact.error !== error.message) {
                state.interact.error = error.message;
                renderApp({ passive: true });
            }
        } finally {
            state.interact.loading = false;
        }
    }

    // Live camera video in Interact, ported from the Education agent's viewer
    // and kept light: off until asked for, one small picture per device at a
    // low rate, a faster rate only for the one picture you enlarge, nothing
    // while a picture is scrolled out of view or the tab is hidden, and no
    // download when a device has not sent a new frame. Pictures are the JPEG
    // frames the call already produces, so the server does no extra encoding.
    var INTERACT_VIDEO_RATES = { low: 1000, normal: 500 };
    var INTERACT_VIDEO_FOCUS_MS = 250;
    var interactVideo = { node: null, tiles: {}, timer: null, observer: null, on: null, rate: "low", focus: "" };

    function interactVideoPrefs() {
        if (interactVideo.on === null) {
            interactVideo.on = false;
            try {
                var saved = JSON.parse(localStorage.getItem("autoyou.interact.video") || "{}");
                interactVideo.on = Boolean(saved.on);
                if (INTERACT_VIDEO_RATES[saved.rate]) interactVideo.rate = saved.rate;
            } catch (error) {}
        }
        return interactVideo;
    }

    function saveInteractVideoPrefs() {
        try { localStorage.setItem("autoyou.interact.video", JSON.stringify({ on: interactVideo.on, rate: interactVideo.rate })); } catch (error) {}
    }

    function interactVideoActive() {
        return state.screen === "interact" && interactVideoPrefs().on;
    }

    function interactVideoNode() {
        if (interactVideo.node) return interactVideo.node;
        var node = document.createElement("div");
        node.className = "ayu-interact-video-grid";
        node.setAttribute("data-keep-scroll", "interact-video");
        node.addEventListener("click", function (event) {
            var tile = event.target.closest && event.target.closest("[data-feed-id]");
            if (!tile || !node.contains(tile)) return;
            var id = tile.getAttribute("data-feed-id");
            interactVideo.focus = interactVideo.focus === id ? "" : id;
            interactVideoSync();
        });
        node.addEventListener("keydown", function (event) {
            if ((event.key === "Enter" || event.key === " ") && event.target.hasAttribute && event.target.hasAttribute("data-feed-id")) {
                event.preventDefault();
                event.target.click();
            }
        });
        if (typeof IntersectionObserver === "function") {
            interactVideo.observer = new IntersectionObserver(function (entries) {
                entries.forEach(function (entry) {
                    var tile = interactVideo.tiles[entry.target.getAttribute("data-feed-id")];
                    if (tile) tile.visible = entry.isIntersecting;
                });
            });
        }
        interactVideo.node = node;
        return node;
    }

    function interactVideoTile(feed) {
        var element = document.createElement("figure");
        element.className = "ayu-interact-video-tile";
        element.setAttribute("data-feed-id", feed.id);
        element.setAttribute("tabindex", "0");
        element.setAttribute("role", "button");
        var image = document.createElement("img");
        image.alt = "";
        image.decoding = "async";
        var caption = document.createElement("figcaption");
        element.appendChild(image);
        element.appendChild(caption);
        var tile = { id: feed.id, element: element, image: image, caption: caption, url: "", sequence: 0, lastAt: 0, busy: false, visible: typeof IntersectionObserver !== "function" };
        image.addEventListener("load", function () {
            if (tile.previousUrl) { URL.revokeObjectURL(tile.previousUrl); tile.previousUrl = ""; }
            element.classList.add("has-frame");
        });
        if (interactVideo.observer) interactVideo.observer.observe(element);
        return tile;
    }

    function releaseInteractVideoTile(tile) {
        if (interactVideo.observer) interactVideo.observer.unobserve(tile.element);
        [tile.url, tile.previousUrl].forEach(function (url) { if (url) URL.revokeObjectURL(url); });
        tile.element.remove();
    }

    // Matches the tiles to the devices sending video, then mounts the grid in
    // the panel slot. The grid lives outside the page markup, so refreshes of
    // the rest of the page do not reload the pictures.
    function interactVideoSync() {
        var active = interactVideoActive();
        var node = interactVideoNode();
        var feeds = active ? (state.interact.feeds || []) : [];
        var wanted = {};
        feeds.forEach(function (feed) { wanted[feed.id] = feed; });
        Object.keys(interactVideo.tiles).forEach(function (id) {
            if (!wanted[id]) { releaseInteractVideoTile(interactVideo.tiles[id]); delete interactVideo.tiles[id]; }
        });
        if (interactVideo.focus && !wanted[interactVideo.focus]) interactVideo.focus = "";
        feeds.forEach(function (feed) {
            var tile = interactVideo.tiles[feed.id] || (interactVideo.tiles[feed.id] = interactVideoTile(feed));
            var focused = interactVideo.focus === feed.id;
            tile.element.classList.toggle("focused", focused);
            tile.element.setAttribute("aria-pressed", String(focused));
            tile.element.setAttribute("aria-label", (focused ? "Shrink " : "Enlarge ") + feed.name + " camera video");
            tile.image.alt = feed.name + " camera video";
            var detail = feed.name + (feed.width && feed.height ? " · " + feed.width + "×" + feed.height : "");
            if (tile.caption.textContent !== detail) tile.caption.textContent = detail;
            node.appendChild(tile.element);
        });
        var empty = node.querySelector(".ayu-empty");
        if (!feeds.length && !empty) {
            empty = document.createElement("div");
            empty.className = "ayu-empty";
            empty.textContent = "No connected device is sending camera video.";
            node.appendChild(empty);
        } else if (feeds.length && empty) {
            empty.remove();
        }
        var slot = root && root.querySelector("[data-interact-video-slot]");
        if (active && slot && node.parentElement !== slot) slot.appendChild(node);
        if (active && !interactVideo.timer) {
            interactVideo.timer = window.setInterval(interactVideoTick, INTERACT_VIDEO_FOCUS_MS);
        } else if (!active) {
            stopInteractVideo();
        }
    }

    function stopInteractVideo() {
        if (interactVideo.timer) { window.clearInterval(interactVideo.timer); interactVideo.timer = null; }
        Object.keys(interactVideo.tiles).forEach(function (id) { releaseInteractVideoTile(interactVideo.tiles[id]); });
        interactVideo.tiles = {};
        if (interactVideo.node) interactVideo.node.remove();
    }

    function interactVideoTick() {
        if (!interactVideoActive()) { stopInteractVideo(); return; }
        if (document.hidden) return;
        var now = Date.now();
        Object.keys(interactVideo.tiles).forEach(function (id) {
            var tile = interactVideo.tiles[id];
            var every = interactVideo.focus === id ? INTERACT_VIDEO_FOCUS_MS : INTERACT_VIDEO_RATES[interactVideo.rate];
            // While one picture is enlarged, the small ones slow down further.
            if (interactVideo.focus && interactVideo.focus !== id) every = Math.max(every, 2000);
            if (tile.busy || !tile.visible || now - tile.lastAt < every) return;
            tile.busy = true;
            tile.lastAt = now;
            fetch("/api/screen-listen/frame.jpg?id=" + encodeURIComponent(id) + "&after=" + tile.sequence, { cache: "no-store" }).then(function (response) {
                if (response.status !== 200) return null;
                tile.sequence = Number(response.headers.get("X-AutoYou-Frame-Sequence")) || tile.sequence;
                return response.blob();
            }).then(function (blob) {
                if (!blob || interactVideo.tiles[id] !== tile) return;
                if (tile.previousUrl) URL.revokeObjectURL(tile.previousUrl);
                tile.previousUrl = tile.url;
                tile.url = URL.createObjectURL(blob);
                tile.image.src = tile.url;
            }).catch(function () {}).then(function () { tile.busy = false; });
        });
    }

    function renderInteractVideoPanel() {
        var prefs = interactVideoPrefs();
        var count = (state.interact.feeds || []).length;
        var controls = "<div class=\"ayu-inline-actions\">" + button(prefs.on ? "Hide cameras" : "Show cameras", "interact-video-toggle", prefs.on ? "secondary" : "primary", prefs.on ? "eyeOff" : "camera", "sm")
            + (prefs.on ? button("1 picture a second", "interact-video-rate:low", prefs.rate === "low" ? "primary" : "ghost", "", "sm", "aria-pressed=\"" + String(prefs.rate === "low") + "\"") + button("2 pictures a second", "interact-video-rate:normal", prefs.rate === "normal" ? "primary" : "ghost", "", "sm", "aria-pressed=\"" + String(prefs.rate === "normal") + "\"") : "") + "</div>";
        var body = controls + (prefs.on
            ? "<p class=\"ayu-hint\">Select a picture to enlarge it and update it four times a second. Video pauses while it is out of view or this tab is hidden. Nothing is recorded here.</p><div data-interact-video-slot></div>"
            : "<p class=\"ayu-hint\">" + escapeHtml(count ? count + (count === 1 ? " device is" : " devices are") + " sending camera video. " : "") + "Shows camera video from connected devices on this computer only. It stays off until you turn it on.</p>");
        return panel("Participant cameras", "View cameras that participants turn on from their devices.", body);
    }

    function setScreen(screen, options) {
        options = options || {};
        if (options.section && (SETTINGS_SECTIONS[screen] || []).some(function (group) { return group[0] === options.section; })) {
            state.sections[screen] = options.section;
        }
        if (interactTimer) { clearInterval(interactTimer); interactTimer = null; }
        if (screen !== "interact") stopInteractVideo();
        if (state.screen === "guides" && screen !== "guides" && bootSweepState.running) {
            stopBootSweep({ report: false }).catch(function () {});
        }
        if (!options.keepSetupLink && (screen === "setup" || state.setup.linkedScreen !== screen)) {
            clearSetupLinkedScreen();
        }
        state.screen = screen;
        state.navOpen = false;
        state.profileMenuOpen = false;
        renderApp();
        scrollShellToTop();
        if (options.section && root) {
            var sectionTab = root.querySelector(".ayu-section-nav .ayu-tab.active");
            if (sectionTab) sectionTab.focus({ preventScroll: true });
        }
        if (screen === "overview" || screen === "live") {
            ensureLocalPairInfo(false);
        }
        if (screen === "interact") {
            refreshInteract();
            interactTimer = window.setInterval(refreshInteract, 750);
        }
        if (screen === "setup") {
            ensureSetupData(false);
            ensureSetupStepData(getByPath(SETUP_WIZARD_STEPS[state.setup.activeStep || 0], "id", "security-basics"));
            if (state.setup.mode === "guided" && state.setup.guidedStep === 4) ensureOperationsData(false, { passive: true });
        } else if (screen === "ai") {
            ensureAiData(false);
            if (!state.aiLibrary.catalog && !state.aiLibrary.catalogLoading) {
                loadModelCatalog(false);
            }
        } else if (screen === "chat") {
            ensureChatData(false);
        } else if (screen === "agents") {
            ensureInstructions(false);
            ensureAgentWorkbenchDetail(false, true);
            ensureDesktopAssets(false);
        } else if (screen === "live" || screen === "messaging" || screen === "video" || screen === "connectivity") {
            ensureOperationsData(false, { passive: true });
            if (screen === "video") {
                ensureMediaDeviceData(false, { passive: true });
            }
        } else if (screen === "speech") {
            ensureSpeechData(false);
        } else if (screen === "security") {
            ensureSecurityData(false);
        } else if (screen === "guides") {
            ensureBootSweepScores(false).catch(function () {});
            ensureDefaultGuide();
        }
    }

    function renderStatusRows(rows) {
        return "<div class=\"ayu-status-list\">" + rows.map(function (row) {
            return "<div class=\"ayu-status-row\"><div><strong>" + escapeHtml(row.label) + "</strong>" + (row.help ? "<small>" + escapeHtml(row.help) + "</small>" : "") + "</div><div class=\"ayu-hint" + (row.mono ? " ayu-mono" : "") + "\">" + escapeHtml(row.value) + "</div></div>";
        }).join("") + "</div>";
    }

    function renderReadonlyTextarea(value, rows) {
        return "<textarea class=\"ayu-textarea ayu-mono\" rows=\"" + escapeHtml(rows || 8) + "\" readonly disabled>" + escapeHtml(value || "") + "</textarea>";
    }

    function renderSetupLinkedBanner(screen) {
        if (!screen || screen === "setup" || state.setup.linkedScreen !== screen) {
            return "";
        }
        var steps = state.setup.linkedMode === "guided" ? GUIDED_SETUP_STEPS : SETUP_WIZARD_STEPS;
        var linkedStepIndex = Math.max(0, Math.min(Number(state.setup.linkedStep) || 0, steps.length - 1));
        var linkedStep = steps[linkedStepIndex] || null;
        var stepSummary = linkedStep
            ? ("Opened from Setup & Boot step " + (linkedStepIndex + 1) + ": " + linkedStep.label + ". Return to the checklist when this screen is done.")
            : "Opened from Setup & Boot. Return to the checklist when this screen is done.";
        return "<div class=\"ayu-note ayu-note-green\"><strong>Setup handoff:</strong> " + escapeHtml(stepSummary) + "<div class=\"ayu-inline-actions\">" + button("Return to Setup & Boot", "setup-return", "secondary", "bolt", "sm") + "</div></div>";
    }

    function injectScreenBanner(markup, bannerMarkup) {
        if (!bannerMarkup) {
            return markup;
        }
        return markup.replace("<div class=\"ayu-screen\">", "<div class=\"ayu-screen\">" + bannerMarkup);
    }

    function agentFrontendLaunchUrl(detail) {
        var frontend = getByPath(detail, "frontend", getByPath(detail, "frontend_manifest", null));
        var control = getByPath(detail, "frontend_control", {});
        var routeMode = String(getByPath(control, "route_mode", getByPath(detail, "frontend_route_mode", getByPath(frontend, "route_mode", ""))) || "").toLowerCase();
        if (frontend && routeMode === "path_proxy") {
            var explicit = String(getByPath(frontend, "path_proxy_url", getByPath(control, "path_proxy_url", "")) || "").trim();
            if (explicit) {
                return explicit;
            }
            var proxyPath = String(frontend.proxy_path || frontend.launch_path || getByPath(control, "browser_path", "") || getByPath(control, "proxy_path", "") || "").trim();
            if (proxyPath) {
                return joinBrowserBaseAndPath(browserPageServiceBaseUrl(), proxyPath);
            }
        }
        return frontend ? (frontend.open_url || frontend.launch_url || frontend.launch_path || "") : "";
    }

    function agentFrontendCopyPath(detail) {
        var frontend = getByPath(detail, "frontend", getByPath(detail, "frontend_manifest", null));
        return frontend ? (frontend.proxy_path || frontend.launch_path || frontend.open_url || "") : "";
    }

    function promptBuilderLaunchTarget() {
        var agentsPayload = state.agentWorkbench.payload || getByPath(state.bootstrap, "agents", {});
        var detail = getByPath(agentsPayload, "agent_details.build_prompt_agent", {});
        var control = getByPath(detail, "frontend_control", {});
        if (!getByPath(detail, "installed", false)) {
            return { url: "", message: "Install Prompt Builder before opening it." };
        }
        if (!getByPath(detail, "has_frontend", false)) {
            return { url: "", message: "Prompt Builder does not have an available website in this runtime." };
        }
        if (!getByPath(control, "enabled", getByPath(detail, "frontend_enabled", false))) {
            return { url: "", message: "Enable the Prompt Builder website in Agents before opening it." };
        }
        var url = String(agentFrontendLaunchUrl(detail) || "").trim();
        if (!url) {
            var frontends = getByPath(agentsPayload, "frontends", []);
            var frontend = Array.isArray(frontends)
                ? frontends.find(function (entry) { return getByPath(entry, "agent_name", "") === "build_prompt_agent"; })
                : null;
            if (frontend) {
                url = String(frontend.path_proxy_url || frontend.open_url || frontend.launch_url || frontend.proxy_path || "").trim();
                if (url && url.charAt(0) === "/") {
                    url = joinBrowserBaseAndPath(browserPageServiceBaseUrl(), url);
                }
            }
        }
        return url
            ? { url: url, message: "" }
            : { url: "", message: "Prompt Builder is enabled, but its website route is not ready yet. Restart Websites & Browser, then try again." };
    }

    function agentWebsiteRouteModeOptions(control) {
        var modes = getByPath(control, "route_modes", []);
        if (!Array.isArray(modes) || !modes.length) {
            modes = [
                { value: "path_proxy", label: "Primary browser path" },
                { value: "direct_forward", label: "Direct same-port" }
            ];
        }
        return modes.map(function (item) {
            return {
                value: item.value,
                label: item.label || prettyLabel(item.value || ""),
                disabled: Boolean(item.disabled)
            };
        });
    }

    function agentWebsiteFrontendStackOptions() {
        var choices = getByPath(state.bootstrap, "metadata.agent_website_stacks", []);
        if (!Array.isArray(choices) || !choices.length) {
            choices = [
                { id: "fastapi_static", label: "HTML + JavaScript", description: "Small static frontend with no package install or build step." },
                { id: "react_typescript", label: "React + TypeScript", description: "Vite starter for richer browser apps, served after the build step." },
                { id: "angular_typescript", label: "Angular + TypeScript", description: "Angular CLI starter, served after the build step." }
            ];
        }
        return choices.map(function (item) {
            return {
                value: item.id || item.value,
                label: item.label || item.short_label || prettyLabel(item.id || item.value || "")
            };
        });
    }

    function agentWebsiteBackendStackOptions() {
        var choices = getByPath(state.bootstrap, "metadata.agent_website_backend_stacks", []);
        if (!Array.isArray(choices) || !choices.length) {
            choices = [
                { id: "python_fastapi", label: "Python + FastAPI", description: "AutoYou-native backend with the shared per-agent session boundary." },
                { id: "node_typescript", label: "Node + TypeScript", description: "Small Node HTTP server compiled from TypeScript." },
                { id: "go_http", label: "Go HTTP", description: "Small net/http backend for lightweight compiled deployments." },
                { id: "rust_axum", label: "Rust + Axum", description: "Axum/Tokio backend for Rust service deployments." }
            ];
        }
        return choices.map(function (item) {
            return {
                value: item.id || item.value,
                label: item.label || item.short_label || prettyLabel(item.id || item.value || "")
            };
        });
    }

    function agentWebsiteFrontendStackDescription(stack) {
        var current = String(stack || "fastapi_static");
        var choices = getByPath(state.bootstrap, "metadata.agent_website_stacks", []);
        var match = Array.isArray(choices)
            ? choices.find(function (item) { return String(item.id || item.value || "") === current; })
            : null;
        if (match && match.description) {
            return match.description;
        }
        if (current === "react_typescript") {
            return "Creates a React starter. AutoYou serves the built site from the same website route.";
        }
        if (current === "angular_typescript") {
            return "Creates an Angular starter. Build before serving it from the website route.";
        }
        return "Recommended. Creates a small website that works without extra frontend setup or an AI model.";
    }

    function agentWebsiteBackendStackDescription(stack) {
        var current = String(stack || "python_fastapi");
        var choices = getByPath(state.bootstrap, "metadata.agent_website_backend_stacks", []);
        var match = Array.isArray(choices)
            ? choices.find(function (item) { return String(item.id || item.value || "") === current; })
            : null;
        if (match && match.description) {
            return match.description;
        }
        if (current === "go_http") return "Creates a Go net/http backend starter.";
        if (current === "rust_axum") return "Creates a Rust Axum backend starter.";
        if (current === "node_typescript") return "Creates a Node backend compiled from TypeScript.";
        return "Recommended. Uses AutoYou's Python/FastAPI website boundary.";
    }

    function agentWebsiteRouteModeLabel(mode) {
        return String(mode || "") === "direct_forward" ? "Direct same-port" : "Primary browser path";
    }

    function renderAgentOwnerCard(label, owner) {
        var ownerStatus = getByPath(owner, "status", "");
        var summary = getByPath(owner, "summary", getByPath(owner, "message", getByPath(owner, "updated_at", "")));
        if (!ownerStatus || ownerStatus === "idle") {
            return "<div class=\"ayu-note ayu-note-gray\"><strong>" + escapeHtml(label) + "</strong><div class=\"ayu-hint\">Status not tracked</div></div>";
        }
        return "<div class=\"ayu-note ayu-note-" + escapeHtml(statusTone(ownerStatus)) + "\"><strong>" + escapeHtml(label) + "</strong><div class=\"ayu-hint\">" + escapeHtml(prettyLabel(ownerStatus)) + "</div>" + (summary ? "<div class=\"ayu-hint\">" + escapeHtml(shortText(summary, 140)) + "</div>" : "") + "</div>";
    }

    function agentStatusBadges(agent) {
        var tone = agent.state_tone === "installed" ? "green"
            : (agent.state_tone === "blocked" ? "red"
                : (agent.state_tone === "draft" ? "amber" : "blue"));
        var html = badge(agent.state_label || (agent.installed ? "Installed" : "Available"), tone);
        if (agent.builder_status && agent.builder_status !== "idle") { html += badge(prettyLabel(agent.builder_status), statusTone(agent.builder_status)); }
        if (agent.coding_status && agent.coding_status !== "idle") { html += badge(prettyLabel(agent.coding_status), statusTone(agent.coding_status)); }
        if (agent.frontend_status && agent.frontend_status !== "idle") { html += badge(prettyLabel(agent.frontend_status), statusTone(agent.frontend_status)); }
        if (agent.frontend_route_mode) { html += badge(agentWebsiteRouteModeLabel(agent.frontend_route_mode), agent.frontend_route_mode === "direct_forward" ? "purple" : "blue"); }
        if (agent.agent_name) { html += badge(agentCategoryLabel(agent), "gray"); }
        return html;
    }

    function renderAgentRuntimeBanner(listingPayload) {
        var packaged = Boolean(getByPath(listingPayload, "packaged_runtime", false));
        var agentsRoot = getByPath(listingPayload, "workspace_agents_root", "");
        var draftsRoot = getByPath(listingPayload, "workspace_drafts_root", "");
        var workspaceOnly = getByPath(listingPayload, "workspace_only_agents", []);
        var rootsRow = (agentsRoot || draftsRoot) ? "<div class=\"ayu-status-list\">"
            + (agentsRoot ? "<div class=\"ayu-status-row\"><div><strong>Agents root</strong></div><div class=\"ayu-hint ayu-mono\">" + escapeHtml(agentsRoot) + "</div></div>" : "")
            + (draftsRoot ? "<div class=\"ayu-status-row\"><div><strong>Drafts root</strong></div><div class=\"ayu-hint ayu-mono\">" + escapeHtml(draftsRoot) + "</div></div>" : "")
            + "</div>" : "";
        if (packaged) {
            var blockedList = Array.isArray(workspaceOnly) && workspaceOnly.length
                ? "<p style=\"margin:8px 0 0\">Workspace-only drafts that cannot run in this packaged build: <strong>" + workspaceOnly.map(escapeHtml).join(", ") + "</strong></p>"
                : "";
            return "<div class=\"ayu-note ayu-note-amber\"><strong>Installed app</strong>"
                + "<p style=\"margin:6px 0 0\">This app includes a fixed set of built-in agents. You can still create and edit <strong>Workspace Drafts</strong>, but publishing and live testing are disabled here.</p>"
                + "<p style=\"margin:6px 0 0\">To ship a custom agent: move its draft into an editable workspace, test it locally, then rebuild the app. The root prompt can still be customized with <strong>Prompt Override</strong> below.</p>"
                + blockedList + rootsRow + "</div>";
        }
        return "<div class=\"ayu-note ayu-note-gray\"><strong>Editable workspace</strong>"
            + "<p style=\"margin:6px 0 0\">Create or clone an agent as a <strong>Workspace Draft</strong>, edit safely, then <strong>Publish</strong> it when it is ready.</p>"
            + rootsRow + "</div>";
    }

    function renderAgentRestartNotice() {
        if (!getByPath(state.agentWorkbench, "aiRestartRequired", false)) {
            return "";
        }
        var message = getByPath(
            state.agentWorkbench,
            "aiRestartMessage",
            "The agent registry changed. Restart AutoYou AI to update chat routing and prompt filtering."
        );
        return "<div class=\"ayu-note ayu-note-amber\"><strong>AI restart required</strong>"
            + "<p style=\"margin:6px 0 0\">" + escapeHtml(message) + "</p>"
            + "<p style=\"margin:6px 0 0\">The registry and website state are already updated. The running chat process keeps its previous agent graph until it is restarted.</p>"
            + "<div class=\"ayu-inline-actions\">" + button("Restart AutoYou AI", "service:ai:restart", "primary", "refresh", "sm") + "</div></div>";
    }

    function renderAgentPromptRuntimeControl(instructionPayload) {
        if (!instructionPayload) {
            return "";
        }
        var compiled = Boolean(getByPath(instructionPayload, "is_compiled", false));
        var jailbreakActive = Boolean(getByPath(instructionPayload, "jailbreak_active", false));
        var notice = getByPath(instructionPayload, "read_only_notice", "");
        var customPromptWarning = "";
        if (getByPath(instructionPayload, "custom_prompt_active", false)) {
            var unavailableAgents = getByPath(instructionPayload, "custom_prompt_unavailable_agents", []);
            var unavailableText = Array.isArray(unavailableAgents) && unavailableAgents.length
                ? "Unavailable agent references: " + unavailableAgents.map(function (name) { return String(name || ""); }).join(", ") + ". "
                : "";
            customPromptWarning = "<div class=\"ayu-note ayu-note-amber\"><strong>Custom root prompt active</strong>"
                + "<p style=\"margin:6px 0 0\">" + escapeHtml(unavailableText + "Custom prompt text is preserved. Runtime install filtering applies automatically to the factory routing sections, but custom routing text should be updated manually after agent changes.") + "</p></div>";
        }
        if (jailbreakActive) {
            // Active in compiled OR source: the override wins; both editors round-trip into it.
            return customPromptWarning + "<div class=\"ayu-note ayu-note-green\"><strong>Prompt Override active</strong><p style=\"margin:6px 0 0\">" + escapeHtml(notice || "Prompt Override takes precedence over the base prompt. Raw and per-section edits both round-trip into it and apply on the next AI restart.") + "</p><div class=\"ayu-inline-actions\">" + button("Deactivate override", "jailbreak-deactivate", "secondary", "bolt", "sm") + "</div></div>";
        }
        if (compiled) {
            return customPromptWarning + "<div class=\"ayu-note ayu-note-amber\"><strong>Root prompt editing is locked</strong><p style=\"margin:6px 0 0\">" + escapeHtml(notice || "Prompt editing is locked in this runtime. Enable Prompt Override to edit it locally.") + "</p><div class=\"ayu-inline-actions\">" + button("Enable Prompt Override", "jailbreak-activate", "primary", "bolt", "sm") + "</div></div>";
        }
        // Editable runtime with Prompt Override inactive: edits apply directly to prompt.py.
        return customPromptWarning + "<div class=\"ayu-note ayu-note-gray\"><strong>Editable runtime</strong><p style=\"margin:6px 0 0\">" + escapeHtml(notice || "Edits save locally and apply on the next AI restart. Prompt Override is only needed when direct editing is locked.") + "</p></div>";
    }

    function formatAgentDraftTestOutput(result) {
        if (!result) {
            return "No draft structural check has been run yet.";
        }
        var lines = [];
        lines.push("Draft check: " + (result.runtime_loadable_estimate ? "ready to publish" : "issues found"));
        lines.push("prompt.py valid: " + (result.prompt_valid ? "yes" : "no"));
        lines.push("agent.py valid: " + (result.agent_valid ? "yes" : "no"));
        lines.push("factory found: " + (result.factory_found ? "yes" : "no"));
        lines.push("frontend manifest valid: " + (result.frontend_manifest_valid ? "yes" : "no"));
        if (Array.isArray(result.errors) && result.errors.length) {
            lines.push("");
            lines.push("Errors:");
            result.errors.forEach(function (item) {
                lines.push("- " + item);
            });
        }
        return lines.join("\n");
    }

    function renderAgentBuilderWorkbenchPane(detail, listingPayload) {
        var runtimePolicy = getByPath(listingPayload, "runtime_policy_note", "Workspace drafts stay isolated until you publish them.");
        var liveMarkup = detail.live_exists
            ? renderStatusRows([
                { label: "Source kind", value: getByPath(detail, "live_source.source_kind", "unknown") },
                { label: "Prompt path", value: getByPath(detail, "live_instruction.prompt_path", "Built in"), mono: true },
                { label: "Agent path", value: getByPath(detail, "live_source.agent_path", "Built in"), mono: true }
            ]) + (getByPath(detail, "live_instruction.immutable_reason", "") ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(getByPath(detail, "live_instruction.immutable_reason", "")) + "</div>" : "")
            : "<div class=\"ayu-empty\">No installed copy exists yet. Publish the draft when you are ready.</div>";
        var draftExists = Boolean(getByPath(detail, "draft.exists", false));
        var draftMarkup = draftExists
            ? renderStatusRows([
                { label: "Draft kind", value: getByPath(detail, "draft.metadata.draft_kind", "workspace_draft") },
                { label: "Draft dir", value: getByPath(detail, "draft.draft_dir", ""), mono: true },
                { label: "Source code", value: getByPath(detail, "draft.has_source_code", false) ? "Available in draft" : "Prompt/frontend only" },
                { label: "Source note", value: getByPath(detail, "draft.source_unavailable_note", "No source gaps reported."), mono: false }
            ])
            : "<div class=\"ayu-empty\">No workspace draft exists yet. Clone the live agent or start a fresh draft from the builder scaffold.</div>";
        var lastTest = state.agentWorkbench.tests[detail.agent_name];
        return "<div class=\"ayu-note\">" + escapeHtml(detail.packaged_runtime ? "Installed AutoYou keeps workspace drafts editable, but publishing and live testing stay disabled here." : runtimePolicy) + "</div><div class=\"ayu-grid-2\">" + panel("Installed agent", "Published files and prompt metadata.", liveMarkup) + panel("Workspace draft", "Editable draft files that stay local until you publish them.", draftMarkup) + "</div><div class=\"ayu-grid-3\">" + [
            renderAgentOwnerCard("Agent Builder", getByPath(detail, "builder_owner", {})),
            renderAgentOwnerCard("Coding Agent", getByPath(detail, "coding_owner", {})),
            renderAgentOwnerCard("Website Agent", getByPath(detail, "frontend_owner", {}))
        ].join("") + "</div>" + (draftExists && !detail.packaged_runtime ? checkbox("agentWorkbench.install_after_publish", "Install after publish", "Install the just-published draft the next time AutoYou AI restarts.") : "") + "<div class=\"ayu-inline-actions\">" + button("Clone to workspace draft", "agent-workbench-clone", "secondary", "copy", "sm", detail.can_clone_draft ? "" : "disabled") + button("Run draft check", "agent-workbench-test", "ghost", "refresh", "sm", detail.can_test_draft ? "" : "disabled") + button("Publish draft", "agent-workbench-publish", "primary", "save", "sm", detail.can_publish_draft ? "" : "disabled") + button("Discard draft", "agent-workbench-discard", "danger", "trash", "sm", detail.can_discard_draft ? "" : "disabled") + button("Reload detail", "agent-workbench-reload", "secondary", "refresh", "sm") + "</div>" + ((!detail.can_publish_draft && getByPath(detail, "publish_block_reason", "")) || (!detail.can_test_draft && getByPath(detail, "test_block_reason", "")) ? "<div class=\"ayu-note ayu-note-amber\">" + [(!detail.can_publish_draft && getByPath(detail, "publish_block_reason", "") ? "Publish disabled: " + escapeHtml(getByPath(detail, "publish_block_reason", "")) : ""), (!detail.can_test_draft && getByPath(detail, "test_block_reason", "") ? "Draft check disabled: " + escapeHtml(getByPath(detail, "test_block_reason", "")) : "")].filter(Boolean).join("<br>") + "</div>" : "") + (lastTest ? "<pre class=\"ayu-note ayu-mono\">" + escapeHtml(formatAgentDraftTestOutput(lastTest)) + "</pre>" : "<div class=\"ayu-empty\">Run Draft Check to verify the draft before publishing.</div>");
    }

    function renderAgentCodingWorkbenchPane(detail) {
        var canEdit = Boolean(getByPath(detail, "can_edit_draft_instructions", false));
        var liveInstruction = getByPath(detail, "live_instruction", {});
        var draftExists = Boolean(getByPath(detail, "draft.exists", false));
        var draftNote = canEdit
            ? "Editing the workspace draft only. The installed agent stays read-only until you publish from a development workspace."
            : (draftExists ? (getByPath(detail, "draft_instruction.error", "This draft does not have editable instructions yet.")) : "No workspace draft exists yet. Clone the live agent or create a new draft first.");
        return "<div class=\"ayu-note\">" + escapeHtml(getByPath(detail, "coding_agent_installed", false) ? "coding_agent is installed, and this draft metadata tracks its latest instruction edits." : "coding_agent is not currently installed, but you can still prepare draft instructions here.") + "</div><div class=\"ayu-grid-2\">" + panel("Live prompt", "Read-only runtime prompt preview.", renderStatusRows([
            { label: "Prompt path", value: getByPath(liveInstruction, "prompt_path", "Built in"), mono: true },
            { label: "Source kind", value: getByPath(liveInstruction, "source_kind", "unknown") },
            { label: "Access", value: getByPath(liveInstruction, "immutable_reason", getByPath(liveInstruction, "error", "Live prompt preview")) }
        ]) + renderReadonlyTextarea(getByPath(liveInstruction, "instructions", ""), 12)) + panel("Draft instructions", "Editable workspace prompt content and short description.", field("Draft description", input("agentWorkbench.draft_description", { placeholder: "Brief draft summary", extraAttrs: canEdit ? "" : "disabled" })) + field("Draft instructions", textarea("agentWorkbench.draft_instructions", { rows: 14, extraClass: "ayu-mono", extraAttrs: canEdit ? "" : "disabled" }), draftNote) + "<div class=\"ayu-inline-actions\">" + button("Save draft instructions", "agent-workbench-save-instructions", "primary", "save", "sm", canEdit ? "" : "disabled") + button("Reload detail", "agent-workbench-reload", "secondary", "refresh", "sm") + button("Clone to draft", "agent-workbench-clone", "ghost", "copy", "sm", detail.can_clone_draft ? "" : "disabled") + "</div>") + "</div>";
    }

    function renderAgentFrontendWorkbenchPane(detail) {
        var liveFrontend = getByPath(detail, "frontend", getByPath(detail, "frontend_manifest", null));
        var frontendControl = getByPath(detail, "frontend_control", null);
        var draftExists = Boolean(getByPath(detail, "draft.exists", false));
        var websiteFiles = getByPath(detail, "draft.website_files", []);
        var selectedStack = getByPath(state.forms, "agentWorkbench.frontend_stack", getByPath(liveFrontend, "frontend_stack", "fastapi_static"));
        var selectedBackendStack = getByPath(state.forms, "agentWorkbench.backend_stack", getByPath(liveFrontend, "backend_stack", "python_fastapi"));
        var liveStack = getByPath(liveFrontend, "frontend_stack", "fastapi_static");
        var liveBackendStack = getByPath(liveFrontend, "backend_stack", "python_fastapi");
        var liveStackLabel = agentWebsiteFrontendStackOptions().reduce(function (label, item) {
            return String(item.value) === String(liveStack) ? item.label : label;
        }, liveStack === "react_typescript" ? "React + TypeScript" : (liveStack === "angular_typescript" ? "Angular + TypeScript" : "HTML + JavaScript"));
        var liveBackendStackLabel = agentWebsiteBackendStackOptions().reduce(function (label, item) {
            return String(item.value) === String(liveBackendStack) ? item.label : label;
        }, liveBackendStack === "go_http" ? "Go HTTP" : (liveBackendStack === "rust_axum" ? "Rust + Axum" : (liveBackendStack === "node_typescript" ? "Node + TypeScript" : "Python + FastAPI")));
        var liveActions = [];
        if (frontendControl) {
            liveActions.push(button(frontendControl.enabled ? "Disable website" : "Enable website", "agent-frontend:" + escapeHtml(detail.agent_name), frontendControl.enabled ? "ghost" : "primary", "bolt", "sm", detail.runtime_blocked ? "disabled" : ""));
        }
        if (agentFrontendLaunchUrl(detail) && !detail.runtime_blocked) {
            liveActions.push("<a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"" + escapeHtml(agentFrontendLaunchUrl(detail)) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open website</span></a>");
        }
        if (agentFrontendCopyPath(detail)) {
            liveActions.push(button("Copy path", "agent-workbench-copy-path", "ghost", "copy", "sm"));
        }
        var routeModeMarkup = frontendControl
            ? "<div class=\"ayu-soft-divider\"></div>" + field("Website route", select("agentWorkbench.frontend_route_mode", agentWebsiteRouteModeOptions(frontendControl)), getByPath(frontendControl, "route_mode", "path_proxy") === "direct_forward" ? "Direct same-port asks paired clients to mirror this website on its own localhost port." : "Primary browser path keeps the website under /agent/name on the main browser port.") + "<div class=\"ayu-inline-actions\">" + button("Save route mode", "agent-frontend-route", "secondary", "save", "sm", detail.runtime_blocked ? "disabled" : "") + "</div>"
            : "";
        var draftIntro = "<div class=\"ayu-note ayu-note-blue\"><strong>Website builder</strong><p style=\"margin:6px 0 0\">Choose a starter, add a title, and create the website files. This step does not need an AI model.</p></div>";
        var draftBody = draftIntro
            + field("Backend", select("agentWorkbench.backend_stack", agentWebsiteBackendStackOptions(), draftExists ? "" : "disabled"), agentWebsiteBackendStackDescription(selectedBackendStack))
            + field("Frontend", select("agentWorkbench.frontend_stack", agentWebsiteFrontendStackOptions(), draftExists ? "" : "disabled"), agentWebsiteFrontendStackDescription(selectedStack))
            + field("Website purpose", input("agentWorkbench.frontend_ui_purpose", { placeholder: "What should this website help people do?", extraAttrs: draftExists ? "" : "disabled" }))
            + field("App title", input("agentWorkbench.frontend_app_title", { placeholder: "Agent website", extraAttrs: draftExists ? "" : "disabled" }))
            + field("Local website port", input("agentWorkbench.frontend_local_port", { type: "number", extraAttrs: draftExists ? "" : "disabled" }), draftExists ? "AutoYou uses this port when opening the website locally." : "Clone or create a draft before scaffolding website assets.")
            + "<div class=\"ayu-inline-actions\">" + button("Scaffold website", "agent-workbench-scaffold-frontend", "primary", "plus", "sm", draftExists ? "" : "disabled") + button("Reload detail", "agent-workbench-reload", "secondary", "refresh", "sm") + "</div><div class=\"ayu-soft-divider\"></div>"
            + field("Manifest title", input("agentWorkbench.frontend_title", { placeholder: "Visible browser title", extraAttrs: draftExists ? "" : "disabled" }))
            + field("Manifest description", textarea("agentWorkbench.frontend_description", { rows: 5, extraAttrs: draftExists ? "" : "disabled" }))
            + "<div class=\"ayu-grid-2\">" + field("Entry path", input("agentWorkbench.frontend_entry_path", { placeholder: "/", extraAttrs: draftExists ? "" : "disabled" })) + field("Recommended port", input("agentWorkbench.frontend_recommended_port", { type: "number", extraAttrs: draftExists ? "" : "disabled" })) + "</div>"
            + checkbox("agentWorkbench.frontend_requires_proxy", "Run this website from AutoYou", "Lets connected browsers open the website through AutoYou.", draftExists ? "" : "disabled")
            + "<div class=\"ayu-inline-actions\">" + button("Save website details", "agent-workbench-save-manifest", "secondary", "save", "sm", draftExists ? "" : "disabled") + "</div>"
            + (Array.isArray(websiteFiles) && websiteFiles.length ? "<div class=\"ayu-chip-list\">" + websiteFiles.map(function (item) {
                return "<span class=\"ayu-chip ayu-mono\">" + escapeHtml(item) + "</span>";
            }).join("") + "</div>" : "<div class=\"ayu-empty\">No draft website files exist yet.</div>");
        return "<div class=\"ayu-note\">" + escapeHtml(getByPath(detail, "website_agent_installed", false) ? "Website Builder is installed. You can create simple website files here, then publish when ready." : "Website Builder is not installed, but you can still scaffold and edit draft website assets here.") + "</div><div class=\"ayu-grid-2\">" + panel("Live website", "Current route and launch status.", (liveFrontend ? renderStatusRows([
            { label: "Proxy path", value: liveFrontend.proxy_path || liveFrontend.launch_path || liveFrontend.entry_path || "/", mono: true },
            { label: "Open URL", value: agentFrontendLaunchUrl(detail) || liveFrontend.open_url || liveFrontend.launch_url || liveFrontend.local_url || "", mono: true },
            { label: "Backend", value: liveBackendStackLabel },
            { label: "Website type", value: liveStackLabel },
            { label: "Route mode", value: getByPath(frontendControl, "route_mode_label", agentWebsiteRouteModeLabel(getByPath(frontendControl, "route_mode", ""))) },
            { label: "Control", value: getByPath(frontendControl, "label", getByPath(frontendControl, "kind", "Website control")) }
        ]) : "<div class=\"ayu-empty\">No live website manifest is registered for this agent yet.</div>") + routeModeMarkup + (liveActions.length ? "<div class=\"ayu-inline-actions\">" + liveActions.join("") + "</div>" : "")) + panel("Draft website", "Create simple website files and keep the details aligned before you publish.", draftBody) + "</div>";
    }

    function currentTitle() {
        var entry = NAV.find(function (item) {
            return item.id === state.screen;
        });
        return entry ? entry.label : "Admin";
    }

    function renderProfileMenu(avatarUrl) {
        var photoActions = avatarUrl
            ? button("Change photo", "profile-image-select", "secondary", "plus", "sm") + button("Remove photo", "profile-image-remove", "danger", "trash", "sm")
            : button("Add photo", "profile-image-select", "secondary", "plus", "sm");
        var runtimeActions = button("Refresh Snapshot", "refresh-bootstrap", "secondary", "refresh", "sm")
            + button("Live View", "nav:live", "ghost", "eye", "sm")
            + "<a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/logout\">" + icon("logout") + "<span>Logout</span></a>"
            + "<form method=\"post\" action=\"/shutdown\"><button class=\"ayu-form-btn ayu-btn ayu-btn-danger ayu-btn-sm\" type=\"submit\">" + icon("power") + "<span>Shutdown Server</span></button></form>";
        return "<div class=\"ayu-profile-menu\">" + photoActions + "<div class=\"ayu-profile-menu-divider\" role=\"presentation\"></div>" + runtimeActions + "</div>";
    }

    function renderSidebar() {
        var admin = getByPath(state.bootstrap, "admin", {});
        var serverName = getByPath(admin, "server_name", "AutoYou-Server");
        var nameFontSize = Math.max(11, Math.min(17, 250 / Math.max(String(serverName).length, 14))).toFixed(1) + "px";
        var avatarUserID = String(getByPath(admin, "avatar_user_id", getByPath(admin, "server_id", "")) || "");
        var avatarUrl = String(getByPath(admin, "avatar_url", "") || "");
        var displayAvatarUrl = adminProfileImageUrl(avatarUserID, avatarUrl);
        var avatarUploading = isActionPending("profile-image-upload");
        var avatarMarkup = avatarUploading
            ? "<button type=\"button\" class=\"ayu-avatar ayu-avatar-button\" disabled aria-busy=\"true\"><span class=\"ayu-btn-spinner\" aria-hidden=\"true\"></span></button>"
            : (displayAvatarUrl
                ? "<button type=\"button\" class=\"ayu-avatar ayu-avatar-button has-image\" data-profile-user-id=\"" + escapeHtml(avatarUserID) + "\" data-action=\"profile-image-select\" aria-label=\"Change profile image\" title=\"Change profile image\"><img data-admin-profile-image src=\"" + escapeHtml(displayAvatarUrl) + "\" alt=\"" + escapeHtml(serverName) + " avatar\"></button>"
                : "<button type=\"button\" class=\"ayu-avatar ayu-avatar-button\" data-profile-user-id=\"" + escapeHtml(avatarUserID) + "\" data-action=\"profile-image-select\" aria-label=\"Upload profile image\" title=\"Upload profile image\"><span>" + escapeHtml(avatarText(serverName)) + "</span></button>");
        var profileMenu = state.profileMenuOpen ? renderProfileMenu(avatarUrl) : "";
        var updateStatus = state.softwareUpdate.payload || getByPath(state.bootstrap, "status.software_update", {});
        var updateMarkup = getByPath(updateStatus, "update_available", false)
            ? "<button type=\"button\" class=\"ayu-sidebar-update\" data-action=\"software-update-open\"><span class=\"ayu-sidebar-update-icon\">" + icon("bolt") + "</span><span><strong>Update ready</strong><small>Version " + escapeHtml(getByPath(updateStatus, "latest_version", "")) + "</small></span></button>"
            : "";
        return "<aside class=\"ayu-sidebar\"><div class=\"ayu-sidebar-header\"><div class=\"ayu-logo-wrap\"><img src=\"" + escapeHtml(adminAssetUrl(getByPath(admin, "logo_url", "/assets/logo.png"))) + "\" alt=\"AutoYou logo\"></div><div class=\"ayu-sidebar-header-copy\"><div class=\"ayu-brand-title\" style=\"font-size:" + nameFontSize + "\" title=\"" + escapeHtml(serverName) + "\">" + escapeHtml(serverName) + "</div><div class=\"ayu-brand-subtitle\">Server Admin</div></div></div><nav class=\"ayu-nav\">" + NAV.map(function (item) {
            var heading = { overview: "Workspace", setup: "Set up", ai: "Capabilities", permissions: "Administration" }[item.id];
            return (heading ? "<div class=\"ayu-nav-group\">" + heading + "</div>" : "") + "<button type=\"button\" class=\"ayu-nav-btn" + (item.id === state.screen ? " active" : "") + "\" data-action=\"nav:" + escapeHtml(item.id) + "\">" + icon(item.icon) + "<span class=\"ayu-nav-label\">" + escapeHtml(item.label) + "</span></button>";
        }).join("") + "</nav>" + updateMarkup + "<div class=\"ayu-sidebar-footer\"><div class=\"ayu-sidebar-profile\"><div class=\"ayu-sidebar-server\"><div class=\"ayu-sidebar-server-main\">" + avatarMarkup + "<div class=\"ayu-sidebar-server-copy\"><strong style=\"font-size:" + nameFontSize + "\" title=\"" + escapeHtml(serverName) + "\">" + escapeHtml(serverName) + "</strong><div class=\"ayu-hint\">Admin port " + escapeHtml(getByPath(admin, "admin_port", "")) + "</div></div></div>" + iconButton("toggle-profile-menu", "Profile image and server actions", "more", "", "aria-expanded=\"" + escapeHtml(String(Boolean(state.profileMenuOpen))) + "\"") + "</div><input class=\"ayu-file-input\" type=\"file\" accept=\"image/*\" data-role=\"profile-image-input\">" + profileMenu + "</div></div></aside>";
    }

    function renderMobileBar() {
        return "<div class=\"ayu-mobilebar\"><button type=\"button\" class=\"ayu-btn ayu-btn-secondary ayu-btn-sm\" data-action=\"toggle-nav\">" + icon(state.navOpen ? "close" : "menu") + "<span>Menu</span></button><div class=\"ayu-mobilebar-title\">" + escapeHtml(currentTitle()) + "</div><button type=\"button\" class=\"ayu-btn ayu-btn-secondary ayu-btn-sm\" data-action=\"refresh-bootstrap\">" + icon("refresh") + "<span>Refresh</span></button></div>";
    }

    function normalizeOverviewBindHost(value) {
        var normalized = String(value || "").trim().toLowerCase();
        return normalized === "0.0.0.0" || normalized === "::" ? "0.0.0.0" : "127.0.0.1";
    }

    function bindHostAccessLabel(value) {
        return normalizeOverviewBindHost(value) === "0.0.0.0" ? "Accessible to home network" : "Local only";
    }

    function bindHostTone(value) {
        return normalizeOverviewBindHost(value) === "0.0.0.0" ? "amber" : "green";
    }

    function remoteAccessRoleOptions() {
        return [
            { id: "admin", value: "admin", label: "Admin - view, add, edit, delete" },
            { id: "editor", value: "editor", label: "Editor - view, add, edit" },
            { id: "viewer", value: "viewer", label: "Viewer - view only" }
        ];
    }

    function normalizeRemoteAccessRole(value) {
        var role = String(value || "viewer").trim().toLowerCase();
        return role === "viewer" || role === "editor" || role === "admin" ? role : "viewer";
    }

    function remoteAccessRoleLabel(role) {
        var option = findOption(remoteAccessRoleOptions(), normalizeRemoteAccessRole(role), "viewer");
        return option ? option.label.split(" - ")[0] : "Viewer";
    }

    function remoteAccessRoleHelp(role) {
        role = normalizeRemoteAccessRole(role);
        if (role === "viewer") {
            return "Paired clients, partner-connected browsers and browsers on your home network can open pages and read data, but cannot save changes.";
        }
        if (role === "editor") {
            return "Paired clients, partner-connected browsers and browsers on your home network can add or update data, but cannot delete.";
        }
        return "Paired clients, partner-connected browsers and browsers on your home network have full access, including delete and live app connections (WebSocket upgrades).";
    }

    function normalizeHomeNetworkWebsitesMode(value) {
        return String(value || "") === "direct_forward" ? "direct_forward" : "path_proxy";
    }

    function homeNetworkWebsitesLabel(mode) {
        return normalizeHomeNetworkWebsitesMode(mode) === "direct_forward" ? "Direct, with a device pass" : "Only through the admin sign-in";
    }

    function homeNetworkWebsitesHelp(mode) {
        return normalizeHomeNetworkWebsitesMode(mode) === "direct_forward"
            ? "Phones paired with Local Pair open website apps straight from this computer over HTTPS, checked against its key - much faster. Any other device needs a device pass: a browser gets one by signing in here."
            : "Website apps stay on this computer and open on the admin page after signing in. Paired phones keep using their connection.";
    }

    function renderHomeNetworkSecurity(home, exposed, httpsNextBoot) {
        var remoteAccessRole = getByPath(state.forms, "page.remote_access_role", "editor");
        var parts = [];
        if (exposed && !httpsNextBoot) {
            parts.push("<div class=\"ayu-note ayu-note-red ayu-network-alert\"><strong>Home network without HTTPS</strong><p>Other devices on your network would open pages, notes and the sign-in page over plain HTTP, readable by anyone on the same Wi-Fi. HTTPS is the default whenever home network access is on.</p><div class=\"ayu-inline-actions\">" + button("Turn on HTTPS (recommended)", "overview-https:enable", "primary", "shield", "sm") + "</div></div>");
        }
        if (!asBoolean(getByPath(home, "enabled", false), false)) {
            return parts.join("");
        }
        var liveHttps = asBoolean(getByPath(home, "https", false), false);
        var links = [].concat(getByPath(home, "websites_urls", []) || [], getByPath(home, "admin_urls", []) || []).map(function (url) {
            return "<li><code>" + escapeHtml(url) + "</code></li>";
        }).join("");
        if (links) {
            parts.push("<div class=\"ayu-note ayu-network-note ayu-note-" + (liveHttps ? "blue" : "amber") + "\"><strong>From a browser on another device</strong><ul class=\"ayu-network-urls\">" + links + "</ul>"
                + "<p>Sign in there, then choose Website apps; that browser gets a device pass with the " + escapeHtml(remoteAccessRoleLabel(remoteAccessRole).toLowerCase()) + " role. Paired AutoYou apps need none of this.</p>"
                + (liveHttps ? "<p>To skip the certificate warning, install this server's certificate once on that device: <a href=\"/ca.crt\" download>Download CA certificate</a>.</p>" : "")
                + "</div>");
        }
        return parts.join("");
    }

    function serviceStatusIsRunning(value) {
        var text = String(value || "").trim().toLowerCase();
        if (!text || text === "unknown") {
            return false;
        }
        if (text.indexOf("stopped") !== -1 || text.indexOf("disabled") !== -1 || text.indexOf("error") !== -1 || text.indexOf("failed") !== -1 || text.indexOf("not running") !== -1) {
            return false;
        }
        return text.indexOf("running") !== -1 || text.indexOf("connected") !== -1 || text.indexOf("active") !== -1 || text.indexOf("healthy") !== -1 || text.indexOf("ready") !== -1;
    }

    function renderOverviewServiceRow(label, copy, actionPrefix, statusValue, options) {
        options = options || {};
        var running = serviceStatusIsRunning(statusValue);
        var actionMarkup = running
            ? button("Stop", actionPrefix + ":stop", "secondary", "stop", "sm")
            : button("Start", actionPrefix + ":start", "green", "play", "sm");
        actionMarkup += options.refreshOnly
            ? button("Refresh", actionPrefix + ":refresh", "ghost", "refresh", "sm")
            : button("Restart", actionPrefix + ":restart", "ghost", "refresh", "sm");
        return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(label) + "</strong><p>" + escapeHtml(copy) + "</p></div><div class=\"ayu-inline-actions\">" + badge(running ? "Running" : "Stopped", running ? "green" : "gray") + actionMarkup + "</div></div>";
    }

    function renderOverviewQuickControls() {
        var status = getByPath(state.bootstrap, "status", {});
        var aiStatus = getByPath(status, "ai_agent.status", "Unknown");
        var pageStatus = getByPath(status, "autoyou_page.status", "Unknown");
        var tunnelStatus = getByPath(status, "tunnelmole.status", getByPath(status, "cloud.status", "Unknown"));
        return "<div class=\"ayu-list\">"
            + renderOverviewServiceRow("AutoYou AI", "Restart after provider changes, prompt updates, or agent installs.", "service:ai", aiStatus)
            + renderOverviewServiceRow("Browser & Page", "Manage the local browser/page host without leaving the shell.", "service:page", pageStatus)
            + renderOverviewServiceRow("Public proxy", "Start or stop the public proxy, then refresh the issued URL status.", "service:tunnelmole", tunnelStatus, { refreshOnly: true })
            + "</div>";
    }

    function bindHostSourceLabel(source) {
        if (source === "desktop_app") {
            return "the AutoYou desktop app's local network switch";
        }
        if (source === "launcher") {
            return "the command that started AutoYou (--host or AUTOYOU_BIND_HOST)";
        }
        return "";
    }

    function bindHostShortLabel(host) {
        return normalizeOverviewBindHost(host) === "0.0.0.0" ? "home network access" : "local-only access";
    }

    function renderOverviewAccessPanel() {
        var cfg = bootstrapConfig();
        var status = getByPath(state.bootstrap, "status", {});
        var serverName = getByPath(state.bootstrap, "admin.server_name", getByPath(cfg, "server.name", "AutoYou-Server"));
        var securityMode = String(getByPath(cfg, "security.mode", "secure") || "secure");
        // Every row shows what is running now. The server reports what the
        // next start will do; that is shown only when it differs, which is
        // what a "... after restart" button leaves behind.
        var home = getByPath(status, "home_network", null);
        var homeReported = Boolean(home && typeof home.https_next_boot === "boolean");
        var liveHost = getByPath(status, "instance.bind_host", "");
        var liveHostKnown = hasValue(liveHost);
        var savedHost = normalizeOverviewBindHost(getByPath(cfg, "server.bind_host", "127.0.0.1"));
        var liveAccess = liveHostKnown ? normalizeOverviewBindHost(liveHost) : savedHost;
        // A launcher that passed its own host passes it again on the next
        // start, so the saved choice only decides when this process followed it.
        var bindHostSource = String(getByPath(home, "bind_host_source", "config") || "config");
        var hostFollowsSaved = bindHostSource === "config";
        var nextHost = hostFollowsSaved ? savedHost : liveAccess;
        var hostPending = liveHostKnown && nextHost !== liveAccess;
        var homeLive = homeReported ? asBoolean(getByPath(home, "enabled", false), false) : (liveHostKnown && liveAccess === "0.0.0.0");
        var httpsExplicit = getByPath(cfg, "server.https_enabled", null);
        var httpsNext = homeReported
            ? home.https_next_boot
            : ((httpsExplicit === null || httpsExplicit === undefined)
                ? (securityMode === "secure_professional_maximus" || nextHost === "0.0.0.0")
                : asBoolean(httpsExplicit, false));
        var httpsLive = asBoolean(getByPath(home, "https_listener", getByPath(home, "https", false)), false);
        var httpsFromEnv = getByPath(home, "https_source", "") === "environment";
        var httpsPending = homeReported && httpsNext !== httpsLive;
        var nativeUnlockEnabled = asBoolean(getByPath(cfg, "security.native_unlock_enabled", true), true);
        var websitesMode = normalizeHomeNetworkWebsitesMode(getByPath(home, "websites_mode_next_boot", getByPath(cfg, "server.home_network_websites", nextHost === "0.0.0.0" ? "path_proxy" : "direct_forward")));
        var discoveryEnabled = asBoolean(getByPath(home, "discovery_enabled", getByPath(cfg, "server.discovery_enabled", true)), true);
        var discoveryLive = asBoolean(getByPath(home, "discovery", false), false);
        var vpnEnabled = asBoolean(getByPath(cfg, "server.vpn_addresses", getByPath(home, "vpn_addresses", false)), false);
        var vpnAddresses = getByPath(home, "vpn_address_list", []) || [];
        var bluetoothEnabled = asBoolean(getByPath(state.forms, "connectivity.bluetoothPairing.enabled", getByPath(cfg, "bluetooth_pairing.enabled", false)), false);
        var bluetoothRuntime = getByPath(status, "bluetooth_pairing", {});
        var bluetoothRunning = Boolean(getByPath(bluetoothRuntime, "running", false));
        var adminFrontendEnabled = asBoolean(getByPath(state.forms, "page.admin_frontend_enabled", getByPath(cfg, "agent_frontends.admin_agent", false)), false);
        // Network admin permissions are read on every request: a save applies at once.
        var remotePermsOn = asBoolean(getByPath(state.bootstrap, "metadata.allow_remote_admin_permissions", getByPath(home, "allow_remote_admin_permissions", false)), false);
        var remotePermsFromEnv = getByPath(home, "allow_remote_admin_permissions_source", "") === "environment";

        var accessHelp = liveHostKnown
            ? (liveAccess === "0.0.0.0" ? "This process listens on every network address (0.0.0.0), so devices on your home network can reach " + serverName + "." : "This process listens on this computer only (127.0.0.1).")
            : "Runtime bind host is not reported in this snapshot.";
        if (!hostFollowsSaved) {
            accessHelp += " Chosen by " + bindHostSourceLabel(bindHostSource) + ", which sets it again on the next start.";
            if (savedHost !== liveAccess) {
                accessHelp += " The saved choice here (" + bindHostShortLabel(savedHost) + ") applies only when AutoYou starts without it.";
            }
        }
        if (hostPending) {
            accessHelp += " Saved: switches to " + bindHostShortLabel(nextHost) + (nextHost === "0.0.0.0" ? " with HTTPS" : "") + " when AutoYou restarts.";
        }
        var httpsHelp = httpsLive
            ? "Admin and Websites & Browser are also served over TLS; home-network browsers are moved to it. Install this server's certificate on each device so it is trusted."
            : (homeLive ? "Home network devices use plain HTTP. Turn HTTPS on." : "Services are served over plain HTTP on this computer only.");
        if (httpsPending) {
            httpsHelp += httpsNext ? " Saved: HTTPS starts when AutoYou restarts." : " Saved: HTTPS stops when AutoYou restarts.";
        }
        if (httpsFromEnv) {
            httpsHelp += " Set by AUTOYOU_HTTPS_ENABLED.";
        }
        var rows = renderStatusRows([
            {
                label: "Home network access",
                value: liveHostKnown
                    ? bindHostAccessLabel(liveAccess) + (hostPending ? " · " + (nextHost === "0.0.0.0" ? "home network" : "local only") + " after restart" : "")
                    : "Unknown",
                help: accessHelp
            },
            {
                label: "Local HTTPS",
                value: (httpsLive ? "On" : "Off") + (httpsPending ? " · " + (httpsNext ? "on" : "off") + " after restart" : ""),
                help: httpsHelp
            },
            {
                label: "System credential unlock",
                value: nativeUnlockEnabled ? "On" : "Off",
                help: nativeUnlockEnabled ? "The sign-in page can unlock with the OS Keychain/Credential Manager instead of the password." : "Signing in always needs the password."
            },
            {
                label: "Website apps on the home network",
                value: homeNetworkWebsitesLabel(websitesMode),
                help: homeNetworkWebsitesHelp(websitesMode)
            },
            {
                label: "VPN addresses (Tailscale)",
                value: vpnEnabled ? (vpnAddresses.length ? "On · " + vpnAddresses.join(", ") : "On") : "Off",
                help: vpnEnabled
                    ? "Devices on your VPN can use Local Pair and open website apps directly; the HTTPS certificate covers these addresses after restart."
                    : "Only home-network addresses are served. Turn on to also reach this computer over Tailscale."
            },
            {
                label: "Nearby discovery",
                value: discoveryEnabled ? (discoveryLive ? "Announcing now" : (homeLive ? "On, not announcing" : "On while on the home network")) : "Off",
                help: discoveryEnabled
                    ? "AutoYou apps on the same network can find " + serverName + " without typing its address."
                    : "Nearby AutoYou apps will not find this computer; connect by address instead."
            },
            {
                label: "Nearby Computer",
                value: bluetoothEnabled ? (bluetoothRunning ? "Listening" : "Enabled") : "Disabled",
                help: bluetoothEnabled ? "Bluetooth Pair can advertise when the runtime is available." : "Bluetooth Pair is off."
            },
            {
                label: "Admin website exposure",
                value: adminFrontendEnabled ? "Advertised" : "Not advertised",
                help: adminFrontendEnabled ? "The admin shell can be surfaced through Websites & Browser." : "The admin shell is not registered as an agent website."
            },
            {
                label: "Network admin permissions (WSL / Docker / LAN)",
                value: remotePermsOn ? "Allowed" : "This computer only",
                help: (remotePermsOn
                    ? "Admins signed in over HTTPS from WSL, Docker, or the home network can change hardware permissions and capture settings."
                    : "Hardware permissions can only be changed from this computer (127.0.0.1).")
                    + (remotePermsFromEnv ? " Set by AUTOYOU_ALLOW_REMOTE_ADMIN_PERMISSIONS." : "")
            }
        ]);
        var accessAction = "";
        if (hostFollowsSaved) {
            if (hostPending) {
                accessAction = button("Keep " + bindHostShortLabel(liveAccess) + " after restart", "overview-bind-keep", "secondary", "refresh", "sm");
            } else if (liveAccess === "0.0.0.0") {
                accessAction = button("Change to local-only access after restart", "overview-bind-local", "secondary", "shield", "sm");
            } else {
                accessAction = button("Turn on the home network with HTTPS after restart", "overview-bind-home", "secondary", "wifi", "sm");
            }
        }
        var websitesActions = websitesMode === "direct_forward"
            ? button("Only through the admin sign-in", "overview-home-websites:path_proxy", "ghost", "shield", "sm")
            : button("Let paired devices open them directly", "overview-home-websites:direct_forward", "secondary", "page", "sm");
        var vpnAction = vpnEnabled
            ? button("Stop serving VPN addresses", "overview-vpn:disable", "ghost", "shield", "sm")
            : button("Also serve VPN addresses", "overview-vpn:enable", "ghost", "wifi", "sm");
        var discoveryAction = discoveryEnabled
            ? button("Stop nearby discovery", "overview-discovery:disable", "ghost", "eye", "sm")
            : button("Turn on nearby discovery", "overview-discovery:enable", "secondary", "wifi", "sm");
        var unlockAction = nativeUnlockEnabled
            ? button("Turn off system credential unlock", "overview-native-unlock:disable", "ghost", "shield", "sm")
            : button("Turn on system credential unlock", "overview-native-unlock:enable", "secondary", "key", "sm");
        var httpsAction = "";
        if (!httpsFromEnv) {
            if (httpsPending) {
                httpsAction = button("Keep HTTPS " + (httpsLive ? "on" : "off") + " after restart", "overview-https:" + (httpsLive ? "enable" : "disable"), "ghost", "refresh", "sm");
            } else {
                httpsAction = httpsNext
                    ? button("Turn off HTTPS after restart", "overview-https:disable", "ghost", "shield", "sm")
                    : button("Turn on HTTPS after restart", "overview-https:enable", "secondary", "shield", "sm");
            }
        }
        var remotePermsAction = remotePermsFromEnv
            ? ""
            : (remotePermsOn
                ? button("Turn off network admin permissions", "overview-remote-permissions:disable", "ghost", "shield", "sm")
                : button("Allow network admin permissions", "overview-remote-permissions:enable", "secondary", "shield", "sm"));
        // The home network block already links the certificate while it is live.
        var httpsNote = (httpsPending && httpsNext) || (httpsLive && !homeLive)
            ? "<div class=\"ayu-note ayu-note-blue\"><strong>Local HTTPS:</strong> " + (httpsLive ? "" : "After restart, Admin and Websites & Browser are also reachable over https://. ") + "To make it trusted (no browser warnings), each device installs this server's certificate one time: <a href=\"/ca.crt\" download>Download CA certificate</a>. Safari, iOS and Android never trust a private certificate automatically  -  this one-time install is expected.</div>"
            : "";
        var pendingChanges = [];
        if (hostPending) {
            pendingChanges.push(bindHostShortLabel(nextHost) + (nextHost === "0.0.0.0" ? (httpsNext ? " with HTTPS" : " without HTTPS") : ""));
        }
        if (httpsPending && !(hostPending && nextHost === "0.0.0.0")) {
            pendingChanges.push("HTTPS " + (httpsNext ? "on" : "off"));
        }
        var restartNote = pendingChanges.length
            ? "<div class=\"ayu-note ayu-note-amber\"><strong>Restart AutoYou to apply.</strong> Saved for the next start: " + escapeHtml(pendingChanges.join(", ")) + ".</div>"
            : "<div class=\"ayu-note ayu-note-gray\">Network access and HTTPS are read when AutoYou starts; the other settings here apply right away.</div>";
        var credentialNote = "<div class=\"ayu-note ayu-note-gray\"><strong>Credentials stay on this computer.</strong> Connected devices can sign in and see settings their role allows, but passwords, two-factor, security mode and network exposure only change here or in an HTTPS admin session opened directly on this computer.</div>";
        var homeNetworkNote = "<div class=\"ayu-note ayu-note-blue ayu-network-note\"><strong>Home network:</strong> " + escapeHtml(homeNetworkWebsitesHelp(websitesMode)) + "<p>Website apps and nearby discovery change right away; sharing on the network, HTTPS and VPN addresses apply after a restart.</p></div><div class=\"ayu-inline-actions\">" + websitesActions + vpnAction + discoveryAction + "</div>";
        var wslDockerNote = "<div class=\"ayu-note ayu-note-blue ayu-network-note\"><strong>WSL, Docker, and Virtual IP Access:</strong> If hosting inside WSL or Docker and connecting via IP (e.g. <code>172.x.x.x</code>):<p>1. <strong>Login requires HTTPS:</strong> Connect over <code>https://&lt;ip&gt;:8443/</code> (or behind a trusted TLS proxy with <code>AUTOYOU_TRUSTED_HTTPS_PROXY=1</code>).</p><p>2. <strong>Permissions modification:</strong> Choose <em>Allow network admin permissions</em> above (or set <code>AUTOYOU_ALLOW_REMOTE_ADMIN_PERMISSIONS=1</code>) so your admin login over the virtual IP can change hardware permissions. It applies right away. Public tunnels remain blocked.</p></div>";
        return rows
            + renderHomeNetworkSecurity(home, homeLive || nextHost === "0.0.0.0", httpsNext)
            + homeNetworkNote
            + wslDockerNote
            + "<div class=\"ayu-inline-actions\">" + button("Manage permissions", "nav:permissions", "secondary", "shield") + "</div>"
            + credentialNote
            + restartNote
            + "<div class=\"ayu-inline-actions\">" + accessAction + httpsAction + unlockAction + remotePermsAction + "</div>" + httpsNote;
    }

    function renderOverviewMediaPanel() {
        var cfg = bootstrapConfig();
        var video = getByPath(state.forms, "videoCall", getByPath(cfg, "video_call", {}));
        var speech = getByPath(state.forms, "speech", {});
        var videoEnabled = asBoolean(getByPath(video, "enabled", true), true);
        var audioEnabled = asBoolean(getByPath(video, "audio_enabled", true), true);
        var audioSourceLabels = [];
        if (asBoolean(getByPath(video, "audio_microphone", false), false)) {
            audioSourceLabels.push("Microphone");
        }
        if (asBoolean(getByPath(video, "audio_speaker_loopback", false), false)) {
            audioSourceLabels.push("Computer sound");
        }
        var videoSourceLabels = [];
        if (asBoolean(getByPath(video, "outbound_remote_desktop", false), false)) {
            videoSourceLabels.push("Screen");
        }
        if (asBoolean(getByPath(video, "outbound_api", false), false)) {
            videoSourceLabels.push("Realtime API frames");
        }
        if (asBoolean(getByPath(video, "outbound_video_file", false), false)) {
            videoSourceLabels.push("Video file");
        }
        if (asBoolean(getByPath(video, "outbound_camera", false), false)) {
            videoSourceLabels.push("Webcam");
        }
        var remoteDesktopEnabled = asBoolean(getByPath(video, "remote_desktop.enabled", true), true);
        var remoteDesktopSending = asBoolean(getByPath(video, "remote_desktop.send_screen", true), true);
        var videoSourceLabel = videoEnabled ? (videoSourceLabels.length ? videoSourceLabels.join(" + ") : "None") : "Disabled";
        var videoSourceHelp = "Remote Desktop " + (remoteDesktopEnabled && remoteDesktopSending ? "can send the screen" : "is not sending the screen") + "; selected sources are stitched into one phone video feed.";
        var ttsProvider = getByPath(speech, "tts_provider", getByPath(cfg, "speech.tts.provider", "auto"));
        var sttModel = getByPath(speech, "stt_model", getByPath(cfg, "speech.stt.model", "base"));
        return renderStatusRows([
            { label: "Video sharing", value: videoSourceLabel, help: videoEnabled ? videoSourceHelp : "Video calls and screen/camera sharing are off." },
            {
                label: "Audio input/playback",
                value: audioEnabled ? (audioSourceLabels.length ? audioSourceLabels.join(" + ") : "None") : "Off",
                help: audioSourceLabels.length ? ("Microphone source: " + getByPath(video, "input_audio_source", "default")) : "No computer audio is selected."
            },
            { label: "AI voice playback", value: asBoolean(getByPath(video, "ai_audio_replies_enabled", true), true) ? (prettyLabel(sttModel) + " / " + prettyLabel(ttsProvider)) : "Text only", help: "Speech recognition model and response TTS provider." },
            {
                label: "Safety recording",
                value: asBoolean(getByPath(video, "silent_recording_enabled", false), false) ? "Recording audio" : "Off",
                help: asBoolean(getByPath(video, "silent_recording_enabled", false), false)
                    ? "Safety Recording writes phone microphone audio to files on this server; it is separate from Background Mode and may show iOS's microphone indicator."
                    : (asBoolean(getByPath(video, "background_mode_enabled", false), false)
                        ? "Background Mode keeps the phone connected with its microphone off. It does not capture audio."
                        : "Safety Recording is off. Background Mode does not capture audio unless the phone starts a voice call.")
            },
            {
                label: "Call video recording",
                value: asBoolean(getByPath(video, "record_my_video", false), false) ? prettyLabel(getByPath(video, "recording_mode", "video")) : "Off",
                help: "Detailed capture folders and image interval live under Video & Calls."
            }
        ]) + "<div class=\"ayu-inline-actions\">" + button("Open Permissions", "nav:permissions", "secondary", "shield", "sm") + button("Open Video & Calls", "nav:video", "ghost", "video", "sm") + button("Open Speech", "nav:speech", "ghost", "mic", "sm") + "</div>";
    }

    function renderOverview() {
        var cfg = bootstrapConfig();
        var status = getByPath(state.bootstrap, "status", {});
        var complete = onboardingCompleted();
        var identity = "<div class=\"ayu-identity-band\"><div><div class=\"ayu-kicker\">Your local server</div><h1>Overview</h1><p>Server identity, appearance, and current status.</p></div><div class=\"ayu-identity-fields\">" + field("Server name", input("overview.serverName", { placeholder: "My AutoYou" })) + field("Appearance", select("overview.adminTheme", [{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }])) + button("Save", "save-overview", "primary", "save") + "</div></div>";
        var summaries = [
            { screen: "ai", label: "Responses", value: getByPath(status, "ai_agent.status", "Unknown"), icon: "cpu" },
            { screen: "agents", label: "Agents", value: String((getByPath(state.bootstrap, "agents.agent_overview", []) || []).filter(function (agent) { return agent.installed; }).length) + " installed", icon: "agents" },
            { screen: "connectivity", label: "Reachability", value: bindHostAccessLabel(getByPath(status, "server.bind_host", getByPath(cfg, "server.bind_host", "127.0.0.1"))), icon: "shield" },
            { screen: "messaging", label: "Telegram", value: telegramApprovedSenderIds().length ? "Sender approved" : "Needs pairing", icon: "msg" }
        ];
        var cards = "<div class=\"ayu-overview-stats\">" + summaries.map(function (item) {
            return "<button type=\"button\" class=\"ayu-summary-card\" data-action=\"nav:" + item.screen + "\"><span class=\"ayu-summary-icon\">" + icon(item.icon) + "</span><span><small>" + escapeHtml(item.label) + "</small><strong>" + escapeHtml(item.value) + "</strong></span>" + icon("arrowRight") + "</button>";
        }).join("") + "</div>";
        var next = complete
            ? panel("Quick actions", "Open a conversation or see which devices are connected.", "<div class=\"ayu-inline-actions\">" + button("Open chat", "nav:chat", "primary", "msg") + button("Live View", "nav:live", "secondary", "eye") + button("Revisit setup", "nav:setup", "ghost", "bolt") + "</div>")
            : "<div class=\"ayu-start-banner\"><span class=\"ayu-start-icon\">" + icon("bolt") + "</span><div><strong>Complete server setup</strong><p>Choose your uses, local AI, permissions, and a private connection in one guided flow.</p></div>" + button("Set up AutoYou", "nav:setup", "primary", "arrowRight") + "</div>";
        return "<div class=\"ayu-screen ayu-overview\">" + identity + renderLocalAiCard("overview") + next + cards + "<div class=\"ayu-grid-2\">" + panel("Service controls", "Start, stop, or restart your local services.", renderOverviewQuickControls()) + panel("Find the right setting", "Each page has one job.", "<div class=\"ayu-destination-list\">" + [
            ["permissions", "Permissions", "Microphone, webcam, screen, recording and memory", "shield"],
            ["connectivity", "Connectivity", "This computer, home network and remote access", "wifi"],
            ["video", "Video & Calls", "Playback, sharing sources and recording folders", "video"],
            ["setup", "Setup & Boot", "Guided setup, startup checks and software updates", "bolt"]
        ].map(function (item) { return "<button type=\"button\" data-action=\"nav:" + item[0] + "\">" + icon(item[3]) + "<span><strong>" + item[1] + "</strong><small>" + item[2] + "</small></span>" + icon("arrowRight") + "</button>"; }).join("") + "</div>") + "</div></div>";
    }

    function renderSoftwareUpdatePanel() {
        var local = getByPath(state.bootstrap, "status.software_update", {});
        var update = state.softwareUpdate.payload || local;
        var enabled = asBoolean(getByPath(update, "enabled", getByPath(local, "enabled", true)), true);
        var signedIn = asBoolean(getByPath(update, "signed_in", getByPath(local, "signed_in", false)), false);
        var managed = asBoolean(getByPath(local, "managed_by_environment", false), false);
        var available = asBoolean(getByPath(update, "update_available", false), false);
        var updateError = String(getByPath(update, "error", "") || "");
        var latest = String(getByPath(update, "latest_version", "") || "");
        var current = String(getByPath(update, "current_version", getByPath(local, "current_version", "")) || "");
        var storeManaged = asBoolean(getByPath(update, "store_managed", false), false);
        if (storeManaged) {
            var storeBody = renderStatusRows([{ label: "Installed version", value: current || "Unknown", mono: true }])
                + "<p>Updates are managed by the app store. Open it to check for updates.</p>"
                + (updateError ? "<div role=\"alert\" class=\"ayu-note ayu-note-amber\">" + escapeHtml(updateError) + "</div>" : "")
                + button("Open app store", "software-update-apply", "primary", "external", "sm", state.softwareUpdate.loading ? "disabled" : "");
            return "<div id=\"ayu-software-update\" class=\"ayu-update-panel\">" + panel("Software updates", "", storeBody) + "</div>";
        }
        var canApply = available && (storeManaged || getByPath(update, "install_kind", "source") !== "packaged" || getByPath(update, "artifact_available", false));
        // A published release with no build for this platform is a real state
        // (source-only releases). Say so instead of promising an install that
        // this install path cannot run.
        var availableHeadline = canApply
            ? "Version " + latest + " is ready"
            : "Version " + latest + " has no download for this platform yet";
        var headline = !enabled ? "Checks disabled" : (!signedIn ? "AutoYou account required" : (state.softwareUpdate.loading ? "Checking…" : (updateError ? "Update check unavailable" : (available ? availableHeadline : (state.softwareUpdate.checked ? "AutoYou is up to date" : "Ready to check")))));
        var tone = updateError ? "yellow" : (canApply ? "purple" : (available ? "yellow" : (enabled && signedIn ? "green" : "gray")));
        var controls = checkbox("overview.softwareUpdatesEnabled", "Allow software update checks", "When off, AutoYou makes zero requests to the AutoYou update service.", managed ? "disabled" : "")
            + (managed ? "<div class=\"ayu-note ayu-note-blue\">This setting is managed by AUTOYOU_SOFTWARE_UPDATES_ENABLED for this process.</div>" : "")
            + "<div class=\"ayu-inline-actions\">"
            + button("Save preference", "software-update-save", "secondary", "save", "sm", managed ? "disabled" : "")
            + button("Check now", "software-update-check", "ghost", "refresh", "sm", (!enabled || !signedIn) ? "disabled" : "")
            + (canApply ? button(storeManaged ? "Open platform Store" : (getByPath(update, "install_kind", "") === "docker" ? "Show Docker update command" : "Install update"), "software-update-apply", "primary", "bolt", "sm") : "")
            + (!signedIn && enabled ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-primary ayu-btn-sm\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Connect AutoYou account</span></a>" : "")
            + "</div>";
        var rows = renderStatusRows([
            { label: "Status", value: headline },
            { label: "Installed version", value: current || "Unknown", mono: true },
            { label: "Update channel", value: getByPath(update, "channel", "stable") },
            { label: "Install path", value: prettyLabel(getByPath(update, "install_kind", "Not checked")) }
        ]);
        var message = String(getByPath(update, "error", getByPath(update, "message", "Signed manifests and downloaded artifacts are verified before installation.")) || "");
        return "<div id=\"ayu-software-update\" class=\"ayu-update-panel ayu-tone-" + escapeHtml(tone) + "\">" + panel("Software updates", "OAuth-gated checks through app.autoyou.me. iOS and Android continue to use their app stores.", "<div class=\"ayu-grid-2\"><div>" + rows + "<div class=\"ayu-note ayu-note-blue\">" + escapeHtml(message) + "</div></div><div>" + controls + "</div></div>") + "</div>";
    }

    function renderSetupCloudLinkNote(connected) {
        var copy = connected
            ? "This server is linked to AutoYou Cloud - the easiest hosted pairing path for phones and desktops."
            : "Link this server to AutoYou Cloud for hosted pairing - the simplest way for phones and desktops to reach it without your own public URL.";
        var action = connected
            ? button("Manage on Connectivity", "setup-open-screen:connectivity", "secondary", "wifi", "sm")
            : "<a class=\"ayu-link-btn ayu-btn ayu-btn-primary ayu-btn-sm\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Link to AutoYou Cloud</span></a>";
        return "<div class=\"ayu-note ayu-note-blue\"><strong>AutoYou Cloud (recommended)</strong><p style=\"margin:6px 0 0\">" + escapeHtml(copy) + "</p><div class=\"ayu-inline-actions\">" + action + "</div></div>";
    }

    function renderSetupProfileCards(answers) {
        var profiles = setupProfileTemplates();
        if (!profiles.length) {
            return "<div class=\"ayu-note ayu-note-amber\">Setup profile metadata is not available yet. Refresh setup after the server finishes booting.</div>";
        }
        return "<div class=\"ayu-setup-profile-grid\">" + profiles.map(function (profile) {
            var active = getByPath(answers, "profile_id", "private_starter") === profile.id;
            return "<button type=\"button\" class=\"ayu-setup-profile-card" + (active ? " active" : "") + "\" data-action=\"setup-profile:" + escapeHtml(profile.id) + "\"><div class=\"ayu-choice-card-top\"><div><div class=\"ayu-choice-card-eyebrow\">" + escapeHtml(profile.eyebrow || "Recipe") + "</div><div class=\"ayu-choice-card-title\">" + escapeHtml(profile.label || profile.id) + "</div></div>" + badge(profile.badge_label || "Setup", profile.badge_tone || "gray") + "</div><p>" + escapeHtml(profile.description || "") + "</p></button>";
        }).join("") + "</div>";
    }

    function renderSetupDecisionBranches(answers) {
        var branches = setupDecisionTree().filter(function (branch) { return branch.id !== "profile_id"; });
        if (!branches.length) {
            return "";
        }
        return "<div id=\"ayu-setup-decision-tree\" class=\"ayu-setup-tree\">" + branches.map(function (branch) {
            var options = Array.isArray(branch.options) ? branch.options : [];
            var isMulti = branch.type === "multi";
            var selectedList = isMulti ? (Array.isArray(answers[branch.id]) ? answers[branch.id] : []) : [];
            var optionsMarkup = options.map(function (option) {
                var selected = isMulti ? selectedList.indexOf(option.id) !== -1 : answers[branch.id] === option.id;
                return "<button type=\"button\" class=\"ayu-setup-tree-option" + (selected ? " active" : "") + "\" data-action=\"setup-answer:" + escapeHtml(branch.id) + ":" + escapeHtml(option.id) + "\" aria-pressed=\"" + (selected ? "true" : "false") + "\"><strong>" + escapeHtml(option.label || option.id) + "</strong><span>" + escapeHtml(option.description || "") + "</span></button>";
            }).join("");
            return "<section class=\"ayu-setup-tree-branch\"><div class=\"ayu-setup-tree-head\"><div><h3>" + escapeHtml(branch.label || "") + "</h3><p>" + escapeHtml(branch.prompt || "") + "</p></div>" + badge(isMulti ? "Mix any" : "Choose one", isMulti ? "purple" : "blue") + "</div><div class=\"ayu-setup-tree-options\">" + optionsMarkup + "</div></section>";
        }).join("") + "</div>";
    }

    function renderSetupCoverage(payload) {
        var coverage = getByPath(payload, "coverage", {});
        var apiLabel = getByPath(coverage, "api_route_count_label", "Unavailable");
        var featureCount = getByPath(coverage, "feature_group_count", 0) || "Unavailable";
        var agentCount = getByPath(coverage, "agent_count", 0) || "Unavailable";
        var suggestedAgents = getByPath(coverage, "suggested_agent_count", getByPath(coverage, "release_ready_agent_count", 0)) || "Unavailable";
        return "<div class=\"ayu-setup-coverage\"><div><strong>" + escapeHtml(apiLabel) + "</strong><span>live server actions found</span></div><div><strong>" + escapeHtml(featureCount) + "</strong><span>setup groups</span></div><div><strong>" + escapeHtml(agentCount) + "</strong><span>agents found</span></div><div><strong>" + escapeHtml(suggestedAgents) + "</strong><span>agents suggested by default</span></div></div>";
    }

    function renderSetupRecipePreview(payload, answers) {
        var recipe = state.setup.recipe || null;
        var selectedProfile = setupProfileById(getByPath(answers, "profile_id", "private_starter")) || {};
        if (!recipe) {
            return "<section id=\"ayu-setup-recipe\" class=\"ayu-setup-recipe-card\"><div class=\"ayu-setup-recipe-head\"><div><h3>" + escapeHtml(selectedProfile.label || "Setup plan") + "</h3><p>" + escapeHtml(selectedProfile.description || "Preview the current choices to see exact settings, warnings, and next actions.") + "</p></div>" + badge("Preview", "blue") + "</div>" + renderSetupCoverage(payload) + "<div class=\"ayu-note ayu-note-blue\">All choices configure this local AutoYou server. The preview is deterministic and does not use AI.</div><div class=\"ayu-inline-actions\">" + button("Preview plan", "setup-preview-recipe", "primary", "search") + button("Open Security", "setup-open-screen:security", "secondary", "shield") + button("Open AI & Models", "setup-open-screen:ai", "ghost", "cpu") + "</div></section>";
        }

        var warnings = getByPath(recipe, "warnings", []);
        var warningMarkup = warnings.length ? "<div class=\"ayu-setup-warning-list\">" + warnings.map(function (warning) {
            var tone = setupRiskTone(warning.severity || "medium");
            return "<div class=\"ayu-note ayu-note-" + escapeHtml(tone) + "\"><strong>" + escapeHtml(warning.title || "Setup warning") + "</strong><p>" + escapeHtml(warning.body || "") + "</p>" + (warning.action ? "<small>" + escapeHtml(warning.action) + "</small>" : "") + "</div>";
        }).join("") + "</div>" : "<div class=\"ayu-note ayu-note-green\">No elevated network exposure is included in this setup plan.</div>";

        var restartItems = getByPath(recipe, "restart_required", []);
        var restartMarkup = restartItems.length ? "<div class=\"ayu-setup-restart\"><h4>Applies after restart</h4>" + restartItems.map(function (item) {
            var commands = (getByPath(item, "command_examples", []) || []).map(function (command) { return "<code>" + escapeHtml(command) + "</code>"; }).join(" ");
            var services = (getByPath(item, "services", []) || []).join(", ");
            return "<div class=\"ayu-note ayu-note-amber\"><strong>" + escapeHtml(item.label || "Restart required") + "</strong><p>" + commands + "</p><small>" + escapeHtml(services) + "</small></div>";
        }).join("") + "</div>" : "";

        var sections = getByPath(recipe, "sections", []);
        var sectionMarkup = sections.length ? "<div class=\"ayu-setup-section-grid\">" + sections.map(function (section) {
            return "<div class=\"ayu-setup-section-card\"><div>" + badge(prettyLabel(section.status || "ready"), section.status === "restart_required" || section.status === "guarded" ? "amber" : "blue") + "</div><strong>" + escapeHtml(section.label || "") + "</strong><p>" + escapeHtml(section.description || "") + "</p></div>";
        }).join("") + "</div>" : "";

        var agents = getByPath(recipe, "recommended_agents", []);
        var agentMarkup = agents.length ? "<div class=\"ayu-setup-agent-strip\">" + agents.slice(0, 12).map(function (agent) {
            return "<span title=\"" + escapeHtml(agent.rationale || "") + "\">" + escapeHtml(agent.label || agent.name) + "</span>";
        }).join("") + "</div>" : "<div class=\"ayu-note\">No agent suggestions yet. Choose one or more feature branches.</div>";

        var nextActions = getByPath(recipe, "next_actions", []);
        var nextMarkup = nextActions.length ? "<ol class=\"ayu-setup-next-actions\">" + nextActions.map(function (item) {
            return "<li>" + escapeHtml(item) + "</li>";
        }).join("") + "</ol>" : "";

        var hasGuarded = Object.keys(getByPath(recipe, "guarded_config_patch", {}) || {}).length > 0;
        var guardedButton = hasGuarded ? button("Apply guarded network settings", "setup-apply-guarded-recipe", "danger", "shield") : "";
        var tooltip = getByPath(recipe, "tooltips.model_picker_agent", "Choose a local or hosted model in AI & Models.");

        return "<section id=\"ayu-setup-recipe\" class=\"ayu-setup-recipe-card\"><div class=\"ayu-setup-recipe-head\"><div><h3>" + escapeHtml(recipe.title || "Setup plan") + "</h3><p>" + escapeHtml(recipe.summary || "") + "</p></div>" + badge(prettyLabel(recipe.risk_level || "low") + " risk", setupRiskTone(recipe.risk_level || "low")) + "</div>" + renderSetupCoverage(payload) + warningMarkup + restartMarkup + sectionMarkup + "<div class=\"ayu-soft-divider\"></div><div class=\"ayu-setup-recipe-block\"><h4>Recommended agents</h4>" + agentMarkup + "</div><div class=\"ayu-note ayu-note-blue\"><strong>Model choice:</strong> " + escapeHtml(tooltip) + "</div>" + nextMarkup + "<div class=\"ayu-inline-actions\">" + button("Refresh preview", "setup-preview-recipe", "secondary", "refresh") + button("Apply safe settings", "setup-apply-recipe", "primary", "save") + guardedButton + button("Open Websites & Browser", "setup-open-screen:page", "ghost", "page") + button("Open Video & Calls", "setup-open-screen:video", "ghost", "video") + "</div></section>";
    }

    function renderSetupGuidedMap() {
        var payload = setupProfilesPayload();
        var answers = currentSetupAnswers();
        return "<div class=\"ayu-setup-map\"><div class=\"ayu-setup-map-head\"><div><h2>Guided setup map</h2><p>Choose how this server should run. AutoYou builds a plain setup plan from the current server, Websites & Browser, AI, memory, speech, messaging, and agent settings.</p></div>" + badge("Local config", "green") + "</div><div class=\"ayu-note ayu-note-blue\">Loopback-only AutoPair remains the safe default. LAN access and public proxy links are opt-in choices with warnings and separate apply steps.</div>" + renderSetupProfileCards(answers) + renderSetupDecisionBranches(answers) + renderSetupRecipePreview(payload, answers) + "</div>";
    }

    function telegramApprovedSenderIds() {
        var discovered = getByPath(state.operations, "telegramSenders.approved_sender_ids", []);
        var values = splitListValue(getByPath(state.forms, "messaging.telegram.acl_sender_ids", ""));
        if (Array.isArray(discovered)) {
            values = values.concat(discovered);
        }
        var seen = {};
        return values.map(function (value) {
            return String(value || "").trim();
        }).filter(function (value) {
            if (!value || seen[value]) {
                return false;
            }
            seen[value] = true;
            return true;
        });
    }

    function telegramSenderSelection() {
        var selected = [];
        var seen = {};
        Array.prototype.forEach.call(document.querySelectorAll("input[data-telegram-sender-id]:checked"), function (checkboxEl) {
            if (checkboxEl.disabled) {
                return;
            }
            var senderId = String(checkboxEl.getAttribute("data-telegram-sender-id") || "").trim();
            if (senderId && !seen[senderId]) {
                selected.push(senderId);
                seen[senderId] = true;
            }
        });
        return selected;
    }

    function renderTelegramDiscoveredSenders(payload) {
        payload = payload || {};
        var error = getByPath(state.operations, "errors.telegramSenders", "");
        var senders = Array.isArray(getByPath(payload, "senders", [])) ? getByPath(payload, "senders", []) : [];
        var errorMarkup = error ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(error) + "</div>" : "";
        if (!senders.length) {
            var emptyCopy = getByPath(payload, "configured", false)
                ? "No Telegram Bot senders have been observed yet. Send any message to the saved bot, then refresh this list."
                : "Save the Telegram Bot token first, then send any message to the bot to reveal the sender ID here.";
            return errorMarkup + "<div class=\"ayu-empty\">" + escapeHtml(emptyCopy) + "</div>";
        }
        return errorMarkup + "<div class=\"ayu-telegram-sender-list ayu-list\">" + senders.map(function (sender) {
            var senderId = String(getByPath(sender, "sender_id", "") || "").trim();
            var usernameLabel = String(getByPath(sender, "username_label", "") || "").trim();
            var chatId = String(getByPath(sender, "chat_id", "") || "").trim();
            var senderKey = String(getByPath(sender, "sender_key", "") || "").trim();
            var messageCount = Number(getByPath(sender, "message_count", 0)) || 0;
            var lastSeen = Number(getByPath(sender, "last_seen_at_s", 0)) || 0;
            var approved = Boolean(getByPath(sender, "approved", false));
            var authorized = Boolean(getByPath(sender, "authorized_now", false));
            var label = firstMeaningfulText(usernameLabel, senderId, chatId, senderKey, "Telegram Bot sender");
            var detailParts = [];
            if (senderId) {
                detailParts.push("ID " + senderId);
            }
            if (chatId && chatId !== senderId) {
                detailParts.push("Chat " + chatId);
            }
            if (getByPath(sender, "chat_type", "")) {
                detailParts.push(prettyLabel(getByPath(sender, "chat_type", "")));
            }
            detailParts.push(String(messageCount) + (messageCount === 1 ? " message" : " messages"));
            if (lastSeen) {
                detailParts.push("Last seen " + formatTimestamp(lastSeen));
            }
            if (getByPath(sender, "last_message_kind", "")) {
                detailParts.push("Last event " + prettyLabel(getByPath(sender, "last_message_kind", "")));
            }
            var selector = senderId && !approved
                ? "<label class=\"ayu-telegram-sender-check\"><input type=\"checkbox\" data-telegram-sender-id=\"" + escapeHtml(senderId) + "\"><span>Select</span></label>"
                : "<span class=\"ayu-hint\">" + escapeHtml(approved ? "Approved" : "No user ID") + "</span>";
            return "<div class=\"ayu-list-row ayu-telegram-sender-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(label) + "</strong><p>" + escapeHtml(detailParts.join(" | ")) + "</p></div><div class=\"ayu-inline-actions\">" + (approved ? badge("Approved", "green") : (authorized ? badge("Open", "blue") : badge("Pending", "amber"))) + selector + "</div></div>";
        }).join("") + "</div>";
    }

    function renderTelegramOnboardingBody(options) {
        options = options || {};
        var payload = state.operations.telegramSenders || {};
        var status = getByPath(state.bootstrap, "status", {});
        var telegramStatus = getByPath(status, "telegram.status", "Unknown");
        var botLabel = firstMeaningfulText(getByPath(status, "telegram.name", ""), getByPath(bootstrapConfig(), "telegram.bot_username", ""), getByPath(payload, "configured", false) ? "Configured" : "No Telegram Bot token saved");
        var senderCount = Number(getByPath(payload, "count", 0)) || 0;
        var approvedIds = telegramApprovedSenderIds();
        var approvedUsernames = splitListValue(getByPath(state.forms, "messaging.telegram.acl_usernames", ""));
        var actionSize = options.compact ? "sm" : "";
        return "<div class=\"ayu-telegram-onboarding\">" + renderStatusRows([
            { label: "Telegram Bot status", value: prettyLabel(telegramStatus), help: botLabel },
            { label: "Discovered Telegram Bot senders", value: String(senderCount), help: getByPath(payload, "updated_at_s", 0) ? ("Last refreshed " + formatTimestamp(getByPath(payload, "updated_at_s", 0))) : "Waiting for a sender refresh." },
            { label: "Approved Telegram Bot sender IDs", value: String(approvedIds.length), help: approvedIds.length ? joinList(approvedIds) : "No user ID is approved yet." },
            { label: "Approved usernames", value: String(approvedUsernames.length), help: approvedUsernames.length ? approvedUsernames.map(function (name) { return name.charAt(0) === "@" ? name : "@" + name; }).join(", ") : "Optional fallback when Telegram username is stable." }
        ]) + "<div class=\"ayu-note ayu-note-blue\">Save the Telegram Bot token, send any message to the bot, then approve the discovered sender ID. Discovery stores sender metadata only, not message text.</div><div class=\"ayu-grid-2\">" + field("Telegram Bot token", input("messaging.telegram.bot_token", { placeholder: "1234:abcd", type: "password" }), "Leave empty only if you want Telegram Bot disabled.") + field("Approved Telegram Bot sender IDs", input("messaging.telegram.acl_sender_ids", { placeholder: "123456789, 987654321" }), "Used when contact listening is off. Otherwise manage access in Contacts & access.") + "</div>" + field("Approved usernames", input("messaging.telegram.acl_usernames", { placeholder: "alice, bob" }), "Optional. Sender IDs are preferred because usernames can change.") + checkbox("messaging.telegram.access_gate_enabled", "Use numeric sender IDs only", "When contact listening is off, approved IDs take precedence over usernames.") + checkbox("messaging.telegram.silent_unapproved_messages", "Silently ignore unapproved senders") + "<div class=\"ayu-inline-actions\">" + button("Save Telegram Bot", "save-telegram", "primary", "save", actionSize) + button("Start discovery", "telegram-start-discovery", "secondary", "play", actionSize) + button("Refresh senders", "telegram-refresh-senders", "ghost", "refresh", actionSize) + button("Approve selected", "telegram-approve-selected", "green", "check", actionSize) + button("Generate allow code", "telegram-allow-code", "secondary", "key", actionSize) + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Discovered Telegram Bot senders</h3>" + renderTelegramDiscoveredSenders(payload) + renderTelegramLinkPanel(options) + "</div>";
    }

    function renderTelegramLinkPanel(options) {
        options = options || {};
        var link = state.operations.telegramLink || {};
        var actionSize = options.compact ? "sm" : "";
        var error = getByPath(state.operations, "errors.telegramLink", "");
        var errorMarkup = error ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(error) + "</div>" : "";
        var heading = "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Background connect for AutoYou apps (Telegram Link)</h3>";
        if (!getByPath(link, "bot_configured", false)) {
            return heading + errorMarkup + "<div class=\"ayu-empty\">Save this computer's Telegram Bot token first. AutoYou apps can then connect through their own bots without opening Telegram.</div>";
        }
        var enabled = Boolean(getByPath(link, "enabled", false));
        var allowNew = Boolean(getByPath(link, "allow_new_devices", true));
        var botToBot = String(getByPath(link, "bot_to_bot.state", "unknown") || "unknown");
        var botToBotLabel = { enabled: "On", off: "Off", failed: "Could not turn on", unknown: "Not checked yet" }[botToBot] || prettyLabel(botToBot);
        var botToBotHelp = botToBot === "failed"
            ? "Open @BotFather, choose this bot, and turn on Bot-to-Bot Communication Mode. " + String(getByPath(link, "bot_to_bot.error", "") || "")
            : "Telegram delivers other bots' messages only while this is on.";
        var devices = Array.isArray(getByPath(link, "devices", [])) ? getByPath(link, "devices", []) : [];
        var botName = String(getByPath(link, "bot_username", "") || "");
        var rows = renderStatusRows([
            { label: "Telegram Link", value: enabled ? "On" : "Off", help: enabled ? (allowNew ? "New device bots can pair with your pairing password." : "Only the device bots below can pair.") : "Device bots are ignored." },
            { label: "Bot-to-Bot Communication Mode", value: botToBotLabel, help: botToBotHelp },
            { label: "Computer bot", value: botName ? "@" + botName : "Saved", help: "Enter this username in each AutoYou app's Telegram Link setup." },
            { label: "Device bots", value: String(devices.length), help: devices.length ? "Paired at least once." : "None has paired yet." }
        ]);
        var note = "<div class=\"ayu-note ayu-note-blue\">Each phone, tablet, browser or computer creates its own bot in @BotFather and enters that bot's token once in its AutoYou app. When you connect, that bot sends the usual AutoPair request to this computer's bot in the background, and the reply comes back the same way. In Secure and Secure Professional modes the request and reply are encrypted with your pairing password, so Telegram only carries ciphertext. Telegram Serverless is not used: its endpoints only answer Mini Apps opened inside Telegram.</div>";
        var actions = "<div class=\"ayu-inline-actions\">" + button(enabled ? "Turn off Telegram Link" : "Turn on Telegram Link", "telegram-link-toggle", enabled ? "ghost" : "primary", enabled ? "x" : "check", actionSize) + (enabled ? button(allowNew ? "Only allow these devices" : "Accept new devices", "telegram-link-allow-new", "secondary", allowNew ? "key" : "plus", actionSize) : "") + button("Refresh", "telegram-link-refresh", "ghost", "refresh", actionSize) + "</div>";
        var list = devices.length ? "<div class=\"ayu-list\">" + devices.map(function (device) {
            var id = String(getByPath(device, "bot_id", "") || "");
            var name = String(getByPath(device, "username", "") || "");
            var details = [];
            if (getByPath(device, "last_paired_at", 0)) {
                details.push("Last paired " + formatTimestamp(getByPath(device, "last_paired_at", 0)));
            }
            details.push(String(Number(getByPath(device, "pair_count", 0)) || 0) + " pairings");
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(name ? "@" + name : "Device bot " + id) + "</strong><p>" + escapeHtml(details.join(" | ")) + "</p></div><div class=\"ayu-inline-actions\">" + button("Forget", "telegram-link-forget:" + id, "ghost", "trash", "sm") + "</div></div>";
        }).join("") + "</div>" : "";
        return heading + errorMarkup + rows + note + actions + list;
    }

    async function updateTelegramLink(payload, fallbackMessage) {
        var response = await postJson("/api/telegram/link", payload);
        state.operations.telegramLink = response;
        delete state.operations.errors.telegramLink;
        setNotice("success", getByPath(response, "message", fallbackMessage));
    }

    function telegramUserConfigPayload() {
        var source = getByPath(state.forms, "messaging.telegramUser", {});
        var payload = {
            enabled: Boolean(source.enabled),
            api_id: String(source.api_id || "").trim(),
            training_export_consent: Boolean(source.training_export_consent),
            prompt_builder: {
                enabled: Boolean(source.prompt_builder_enabled),
                application_agent: String(source.prompt_builder_agent || "codex_desktop_agent").trim()
            }
        };
        var appKey = String(source.api_hash || "").trim();
        if (appKey) {
            payload.api_hash = appKey;
        }
        return payload;
    }

    function renderTelegramUserMessages() {
        var payload = state.operations.telegramUserMessages || {};
        var messages = getByPath(payload, "messages", []);
        var error = getByPath(state.operations, "errors.telegramUserMessages", "");
        if (error) {
            return "<div class=\"ayu-note ayu-note-amber\">Saved Messages activity is unavailable right now. Try Refresh status.</div>";
        }
        if (!Array.isArray(messages) || !messages.length) {
            return "<div class=\"ayu-empty\">No Saved Messages activity is available yet.</div>";
        }
        return "<div class=\"ayu-list\">" + messages.map(function (message) {
            var direction = firstMeaningfulText(getByPath(message, "direction", ""), getByPath(message, "role", ""), "Saved Message");
            var kind = firstMeaningfulText(getByPath(message, "kind", ""), getByPath(message, "message_type", ""), getByPath(message, "media_type", ""), getByPath(message, "type", ""), "Message");
            var timestamp = getByPath(message, "timestamp", getByPath(message, "created_at", getByPath(message, "received_at", "")));
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(prettyLabel(direction)) + "</strong><p>" + escapeHtml(prettyLabel(kind)) + "</p><small>" + escapeHtml(hasValue(timestamp) ? formatTimestamp(timestamp) : "Timestamp unavailable") + "</small></div></div>";
        }).join("") + "</div>";
    }

    function renderTelegramUserManagementBody() {
        var summary = buildTelegramUserStatusSummary();
        var statusError = getByPath(state.operations, "errors.telegramUserStatus", "");
        return (statusError ? "<div class=\"ayu-note ayu-note-amber\">Telegram User status is unavailable right now. Try Refresh status.</div>" : "") + renderStatusRows([
            { label: "Status", value: prettyLabel(summary.displayStatus), help: summary.connected ? "Connected to your Saved Messages." : "Connect your own Telegram account to use Saved Messages." },
            { label: "Connected", value: summary.connected ? "Yes" : "No" },
            { label: "Your chat", value: "Saved Messages" }
        ]) + "<div class=\"ayu-note ayu-note-blue\">Connect only a Telegram account you own. Saved Messages stays separate from approved direct contacts.</div>" + checkbox("messaging.telegramUser.enabled", "Enable Telegram User") + "<div class=\"ayu-grid-2\">" + field("Telegram app ID", input("messaging.telegramUser.api_id", { placeholder: "Telegram app ID", type: "text" }), "Get this once from your Telegram developer settings.") + field("Telegram app key", input("messaging.telegramUser.api_hash", { placeholder: "Leave blank to keep the saved key", type: "password" }), "Leave this blank unless you need to change it.") + "</div>" + checkbox("messaging.telegramUser.prompt_builder_enabled", "Enable Telegram Prompt Builder mode", "When enabled, Saved Messages are appended exactly to the selected desktop composer until you send exit confirm.") + field("Prompt Builder desktop agent", select("messaging.telegramUser.prompt_builder_agent", [{ value: "codex_desktop_agent", label: "Codex Desktop" }, { value: "claude_desktop_agent", label: "Claude Desktop" }, { value: "antigravity_agent", label: "Antigravity" }]), "The website and Telegram mode use this same selected desktop application.") + checkbox("messaging.telegramUser.training_export_consent", "Allow local training tools to use Saved Messages", "Choose this only if you want this account's Saved Messages available to local training tools.") + "<div class=\"ayu-inline-actions\">" + button("Save Telegram User", "save-telegram-user", "primary", "save") + button("Open Prompt Builder", "open-prompt-builder", "secondary", "external", "sm") + button("Connect", "telegram-user-connect", "green", "qr", "sm") + button("Restart", "telegram-user-restart", "secondary", "refresh", "sm") + button("Disconnect", "telegram-user-disconnect", "danger", "trash", "sm") + "</div>";
    }

    var GUIDED_SETUP_STEPS = [
        { id: "welcome", label: "Identity", title: "Server identity and preset", copy: "Set the server name and choose a configuration preset." },
        { id: "uses", label: "Choose uses", title: "What would you like to do?", copy: "Pick the things you need. Permission to record or control your computer is a separate choice." },
        { id: "responses", label: "Responses", title: "What should power responses?", copy: "Local models are the recommended starting point. Hosted providers and other runtimes are optional." },
        { id: "privacy", label: "Privacy", title: "What can AutoYou access?", copy: "You decide what is shared, recorded, and saved. These choices apply when you save your plan." },
        { id: "connect", label: "Connect", title: "Where should this server be reachable?", copy: "Keep the server on this computer and use Telegram for personal access, or choose another connection." },
        { id: "review", label: "Review & boot", title: "Review configuration", copy: "Check the exact changes, save your plan, then start the local services you chose." }
    ];

    var GUIDED_PERMISSION_COPY = [
        ["save_conversations", "Save conversations on this computer?", "Stores AutoYou chat history in the local database.", "msg"],
        ["local_memory", "Enable local memory?", "Lets the Memory Agent save and recall facts locally. Turning it off disables the agent; existing data is kept.", "cpu"],
        ["record_audio_calls", "Record incoming audio calls?", "Saves received audio-only calls to this server. Tell other participants before recording.", "mic"],
        ["record_video_calls", "Record incoming video calls?", "Saves received call video locally. Storage folders live in Video & Calls.", "video"],
        ["share_screen", "Allow screen sharing?", "Lets paired clients receive your screen during a session.", "page"],
        ["share_microphone", "Allow the computer microphone?", "Lets calls capture and share sound from this computer's microphone.", "mic"],
        ["share_computer_audio", "Allow computer sound?", "Lets calls share speaker output. Audio playback itself does not need this.", "wave"],
        ["share_webcam", "Allow the webcam?", "Lets paired clients receive this computer's camera during a session.", "camera"],
        ["desktop_control", "Allow desktop control?", "Allows the Desktop Automation agent and paired remote controls to act on this computer. Enable the use case first.", "agents"],
        ["game_mode", "Allow game mode?", "Streams this computer's screen and sound to players and accepts their game controls. Turns on screen sending and Remote Desktop input. Choose Games first.", "play"]
    ];

    // A permission that only applies once its use case is chosen.
    var GUIDED_PERMISSION_INTENTS = { desktop_control: "desktop_automation", game_mode: "games" };

    function guidedPermissionBlocked(key, answers) {
        var intent = GUIDED_PERMISSION_INTENTS[key];
        return Boolean(intent) && (answers || currentSetupAnswers()).intents.indexOf(intent) === -1;
    }

    function guidedPermissions() {
        var answers = currentSetupAnswers();
        if (!answers.permissions) {
            answers.permissions = { save_conversations: true, local_memory: true, record_audio_calls: false, record_video_calls: false, share_screen: false, share_microphone: false, share_computer_audio: false, share_webcam: false, desktop_control: false, game_mode: false };
        }
        return answers.permissions;
    }

    function setupQuestion(id) {
        return setupDecisionTree().find(function (question) { return question.id === id; }) || { options: [] };
    }

    function guidedChoice(question, option, selected, iconName) {
        return "<button type=\"button\" class=\"ayu-guided-choice" + (selected ? " selected" : "") + "\" data-action=\"setup-answer:" + question + ":" + escapeHtml(option.id) + "\" aria-pressed=\"" + String(selected) + "\"><span class=\"ayu-guided-choice-icon\">" + icon(iconName || "check") + "</span><span><strong>" + escapeHtml(option.label) + "</strong><small>" + escapeHtml(option.description) + "</small></span><span class=\"ayu-choice-indicator\" aria-hidden=\"true\">" + (selected ? icon("check") : "") + "</span></button>";
    }

    function renderSetupPlanSummary() {
        var answers = currentSetupAnswers();
        var permissions = guidedPermissions();
        var capture = [permissions.share_screen ? "Screen" : "", permissions.share_microphone ? "Microphone" : "", permissions.share_webcam ? "Webcam" : ""].filter(Boolean);
        var ai = (setupQuestion("ai_path").options || []).find(function (option) { return option.id === answers.ai_path; });
        var network = (setupQuestion("network_scope").options || []).find(function (option) { return option.id === answers.network_scope; });
        return "<aside class=\"ayu-plan-summary\" aria-label=\"Your setup plan\"><div class=\"ayu-kicker\">Your setup plan</div><h3>Setup summary</h3><p>Choices here are a draft until you apply them.</p><dl><div><dt>Responses</dt><dd>" + escapeHtml(ai ? ai.label : prettyLabel(answers.ai_path)) + "</dd></div><div><dt>Connection</dt><dd>" + escapeHtml(network ? network.label : prettyLabel(answers.network_scope)) + "</dd></div><div><dt>Use cases</dt><dd>" + answers.intents.length + " selected</dd></div><div><dt>Conversations</dt><dd>" + (permissions.save_conversations ? "Saved locally" : "History off") + "</dd></div><div><dt>Memory</dt><dd>" + (permissions.local_memory ? "Local memory on" : "Memory agent off") + "</dd></div><div><dt>Sharing</dt><dd>" + escapeHtml(capture.length ? capture.join(", ") : "Screen, mic and camera off") + "</dd></div><div><dt>Call recording</dt><dd>" + (permissions.record_audio_calls || permissions.record_video_calls ? "Enabled by your choice" : "Off") + "</dd></div><div><dt>Hands-free</dt><dd>" + (answers.intents.indexOf("assistant_mode") !== -1 ? "Wake word after setup" : "Off") + "</dd></div><div><dt>Game mode</dt><dd>" + (permissions.game_mode && answers.intents.indexOf("games") !== -1 ? "Streams to players" : "Off") + "</dd></div></dl><div class=\"ayu-plan-footnote\">Coding agents are installed only when you choose Coding helpers. Existing installed agents stay installed unless this plan explicitly disables them.</div></aside>";
    }

    function renderGuidedTelegram() {
        var approved = telegramApprovedSenderIds().length;
        var payload = state.operations.telegramSenders || {};
        return "<div class=\"ayu-pairing-journey\"><div class=\"ayu-pairing-step\"><span>1</span><div><h3>Create your bot</h3><p>Open BotFather in Telegram, send <code>/newbot</code>, and copy the bot token it gives you.</p><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"https://t.me/BotFather\" target=\"_blank\" rel=\"noopener noreferrer\">Open BotFather</a></div></div><div class=\"ayu-pairing-step\"><span>2</span><div><h3>Save the token</h3>" + field("Telegram Bot token", input("messaging.telegram.bot_token", { type: "password", placeholder: "Paste your bot token", autocomplete: "off" }), "Saved on this server. A bot token is different from your sender ID.") + button("Save token & discover", "setup-telegram-discover", "primary", "msg", "sm") + "</div></div><div class=\"ayu-pairing-step\"><span>3</span><div><h3>Send your bot a message</h3><p>Open the bot you just created, press Start, and send it a message. Your sender ID appears below.</p>" + button("Refresh senders", "telegram-refresh-senders", "secondary", "refresh", "sm") + renderTelegramDiscoveredSenders(payload) + button("Approve my selected ID", "telegram-approve-selected", "green", "check", "sm") + disclosure("setup-manual-sender", "Enter your sender ID manually", "Use this if discovery is unavailable.", field("Approved sender IDs", input("messaging.telegram.acl_sender_ids", { placeholder: "Your numeric Telegram sender ID" })) + button("Save approved IDs", "setup-telegram-save-ids", "secondary", "save", "sm")) + "</div></div></div><div class=\"ayu-note ayu-note-" + (approved ? "green" : "blue") + "\">" + (approved ? String(approved) + " sender ID(s) approved. Check that every ID belongs to you." : "Unknown senders cannot use your bot. Approve only your own sender ID.") + " Telegram carries bot messages through its servers. This does not make your local admin page publicly reachable.</div>";
    }

    function guidedReadiness() {
        var cfg = bootstrapConfig();
        var answers = currentSetupAnswers();
        var setup = state.setup.payload || {};
        var currentModel = String(getByPath(cfg, "ollama.model", ""));
        var selectedModel = guidedLocalModelName();
        var installedModel = matchingLocalModels(selectedModel);
        var configuredModel = matchingLocalModels(currentModel);
        var modelReady = !state.setup.modelCheckError && installedModel.length === 1 && configuredModel.length === 1 && configuredModel[0] === installedModel[0];
        var localPath = guidedUsesLocalModel();
        var providerReady = localPath
            ? modelReady && getByPath(cfg, "ai_provider.provider", "") === (answers.ai_path === "native_ollama_gateway" ? "ollama_gateway" : "ollama")
            : getByPath(cfg, "ai_provider.provider", "") === ({ cloud_provider: "litellm", google_gemini: "google", hermes: "hermes", openclaw: "openclaw", odysseus: "odysseus", pi: "pi", custom: "custom" }[answers.ai_path]);
        var passwordReady = Boolean(getByPath(setup, "password_changed", false)) || getByPath(setup, "using_default_password", true) === false;
        return [
            { label: "Custom password", ready: passwordReady && getByPath(cfg, "security.mode", "normal") !== "normal", action: "setup-guided-step:4", copy: "Save a custom password and Secure Mode on Connect." },
            { label: "Response provider", ready: providerReady, action: "setup-guided-step:2", copy: "Select an installed local model or save your provider configuration." },
            { label: "Personal connection", ready: answers.network_scope !== "telegram" || telegramApprovedSenderIds().length > 0, action: "setup-guided-step:4", copy: "Save your bot token and approve your own sender ID." },
            { label: "Applied setup plan", ready: state.setup.applied, action: "setup-guided-apply", copy: "Apply the reviewed settings and agent choices below." }
        ];
    }

    function guidedUsesLocalModel() {
        return ["local_ollama", "native_ollama_gateway", "model_picker"].indexOf(currentSetupAnswers().ai_path) !== -1;
    }

    function guidedLocalModelName() {
        return normalizeLocalModelName(getByPath(state.forms, "aiProvider.ollama_model", "") || getByPath(bootstrapConfig(), "ollama.model", "") || localModelNames()[0] || "");
    }

    function guidedModelDownload() {
        var reference = guidedLocalModelName().toLowerCase();
        return activeJobList(state.aiLibrary.downloads).find(function (job) {
            return normalizeLocalModelName(job.reference || job.title).toLowerCase() === reference && ["queued", "running"].indexOf(String(job.status || "").toLowerCase()) !== -1;
        });
    }

    function renderGuidedLocalModel() {
        var name = guidedLocalModelName();
        setByPath(state.forms, "aiProvider.ollama_model", name);
        var matches = matchingLocalModels(name);
        var known = Array.isArray(getByPath(state.aiLibrary.local, "models", getByPath(state.setup.payload, "ollama.local_models", null)));
        var options = buildSimpleOptions(localModelNames(), name, function (value) {
            var variants = matchingLocalModels(value);
            return value + (variants.length === 1 ? " (installed)" : (variants.length > 1 ? " (choose an exact tag)" : (known ? " (not installed)" : "")));
        });
        if (!options.length) options = [{ value: "", label: "Choose a model from the model library" }];
        var status;
        if (state.setup.modelCheckError) {
            status = "<strong>Could not check installed models.</strong><p>" + escapeHtml(state.setup.modelCheckError) + "</p>" + button("Retry model check", "setup-check-local-model", "secondary", "refresh", "sm");
        } else if (matches.length === 1) {
            status = "<strong>" + escapeHtml(matches[0]) + " is installed.</strong><p>Continue keeps this model and saves a changed selection. You do not need to press Save local model first.</p>";
        } else if (matches.length > 1) {
            status = "<strong>Choose an exact installed model tag.</strong><p>More than one installed version matches " + escapeHtml(name) + ". Select the version you want above.</p>";
        } else if (!known || state.aiLibrary.localLoading) {
            status = "<strong>Checking installed models...</strong><p>Your current selection is kept while AutoYou checks the local library.</p>";
        } else if (guidedModelDownload()) {
            var job = guidedModelDownload();
            status = "<strong>Downloading " + escapeHtml(name) + ".</strong><p>" + escapeHtml(job.message || job.status || "Download in progress") + " You can continue setup while this finishes. AutoYou will select the model when it is ready.</p>" + renderProgressTrack(Number(job.progress_percent) || 0);
        } else {
            status = "<strong>" + escapeHtml(name ? name + " is not installed on this computer." : "No local model is installed or selected.") + "</strong><p>" + (name ? "Install this model, choose an installed model above, or finish the other setup choices first. Model files can require several GB of download and disk space." : "Open the model library to choose and download a model, then return to this step.") + "</p>" + (name ? button("Install model & continue", "setup-install-local-model", "primary", "download", "sm") : "");
        }
        var localAiCard = renderLocalAiCard("ai");
        if (localAiCard && getByPath(localAiStatus(), "state", "") !== "ready") {
            // Nothing installed yet: one consent sets it all up; the choices below can wait.
            return localAiCard + "<div class=\"ayu-inline-actions\">" + button("Set up the rest first", "setup-model-later", "ghost", "arrowRight", "sm") + "</div>";
        }
        return field("Local model", select("aiProvider.ollama_model", options), "Continue uses this selection. Models that need downloading are marked above.")
            + "<div id=\"ayu-setup-model-status\" class=\"ayu-note ayu-note-" + (matches.length === 1 && !state.setup.modelCheckError ? "green" : "amber") + "\" role=\"status\" tabindex=\"-1\">" + status + (matches.length !== 1 ? "<div class=\"ayu-inline-actions\">" + button("Set up the rest first", "setup-model-later", "ghost", "arrowRight", "sm") + "</div>" : "") + "</div>"
            + "<div class=\"ayu-inline-actions\">" + button("Save local model", "setup-save-local-model", "secondary", "save", "sm") + button("Download or manage models", "setup-open-screen:ai:models", "secondary", "download", "sm") + "</div>";
    }

    function setGuidedSetupStep(index) {
        state.setup.guidedStep = Math.max(0, Math.min(Number(index) || 0, GUIDED_SETUP_STEPS.length - 1));
        state.setup.mode = "guided";
        renderApp();
        var heading = root && root.querySelector("[data-setup-heading]");
        if (heading) heading.focus({ preventScroll: true });
        scrollIntoViewIfPresent("#ayu-setup-current");
        if (state.setup.guidedStep === 2) ensureAiData(false);
        if (state.setup.guidedStep === 4) ensureOperationsData(false, { passive: true });
    }

    async function refreshGuidedLocalModels() {
        state.setup.modelCheckError = "";
        try {
            state.aiLibrary.local = await requestJson("/api/model-library/local");
            if (!Array.isArray(getByPath(state.aiLibrary.local, "models", null))) throw new Error("The local model inventory was not returned. Retry or open the model library.");
            return true;
        } catch (error) {
            state.setup.modelCheckError = error.message || String(error);
            renderApp();
            return false;
        }
    }

    async function saveGuidedLocalModel(options) {
        options = options || {};
        var name = guidedLocalModelName();
        if (!await refreshGuidedLocalModels()) return false;
        name = name || guidedLocalModelName();
        setByPath(state.forms, "aiProvider.ollama_model", name);
        var matches = matchingLocalModels(name);
        if (matches.length !== 1) {
            if (options.install && name && matches.length === 0 && !guidedModelDownload()) {
                await startModelDownload({ source: "ollama", reference: name, title: name }, { model: name, reference: name, setupPath: currentSetupAnswers().ai_path });
                setNotice("success", "Model download started. Continue setup while it finishes.");
                return true;
            }
            if (guidedModelDownload()) return true;
            renderApp();
            var prompt = root && root.querySelector("#ayu-setup-model-status");
            if (prompt) { prompt.focus({ preventScroll: true }); prompt.scrollIntoView({ block: "nearest" }); }
            return false;
        }
        var cfg = bootstrapConfig();
        var provider = currentSetupAnswers().ai_path === "native_ollama_gateway" ? "ollama_gateway" : "ollama";
        if (normalizeLocalModelName(getByPath(cfg, "ollama.model", "")) !== matches[0] || getByPath(cfg, "ai_provider.provider", "") !== provider || getByPath(cfg, "ollama.enabled", true) === false || getByPath(cfg, "ollama.use_google_api", false)) {
            await patchConfig({ ollama: { enabled: true, model: matches[0], model_explicit: true, use_google_api: false }, ai_provider: { provider: provider } });
            state.setup.recipe = null;
            state.setup.applied = false;
        }
        setByPath(state.forms, "aiProvider.ollama_model", matches[0]);
        return true;
    }

    function renderGuidedSetupBody(step) {
        var answers = currentSetupAnswers();
        var cfg = bootstrapConfig();
        if (step.id === "welcome") {
            var recommended = setupProfileById("easy_private");
            var preset = recommended || setupProfileTemplates()[0];
            return "<div class=\"ayu-grid-2\">" + field("Give your server a name", input("overview.serverName", { placeholder: "My AutoYou" }), "The name your connected devices will see.") + field("Choose your appearance", select("overview.adminTheme", [{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }])) + "</div><div class=\"ayu-inline-actions\">" + button("Save name & theme", "save-overview", "secondary", "save", "sm") + "</div><div class=\"ayu-preset-card\"><div class=\"ayu-preset-title\">" + icon("shield") + "<span><small>Recommended combination</small><strong>Easy & private</strong></span>" + badge("Local first", "green") + "</div><p>Local AI, personal Telegram access, notes, tasks, audio, media and learning. No coding agents, public link, recording or computer capture is enabled by this preset.</p><div class=\"ayu-inline-actions\">" + button(answers.profile_id === getByPath(preset, "id", "") ? "Preset selected" : "Use this combination", "setup-profile:" + getByPath(preset, "id", "private_starter"), "primary", "check") + button("Customize uses", "setup-guided-step:1", "secondary", "agents") + "</div></div>" + disclosure("setup-presets", "More starting points", "Phone companion, creator, home network, incognito and other existing recipes.", renderSetupProfileCards(answers)) + "<div class=\"ayu-note ayu-note-blue\">You can complete setup on this computer without an AutoYou account. A free account for signed updates and optional paid Cloud Pair lives in Boot & maintenance.</div>";
        }
        if (step.id === "uses") {
            var icons = { assistant_mode: "mic", games: "play", coding: "edit", productivity: "check", messaging: "msg", media_center: "video", audio_player: "wave", genai: "bolt", desktop_automation: "page", learning: "book", file_library: "file", video_calls: "video", speech: "mic", background_connection: "wifi", agent_websites: "page", creator: "camera", api_integrations: "key", safety_recording: "mic", incognito: "eyeOff", commerce_review: "shield" };
            var commonIds = ["productivity", "assistant_mode", "messaging", "media_center", "audio_player", "games", "genai", "desktop_automation", "learning", "file_library", "video_calls", "speech"];
            var usecaseOptions = setupQuestion("intents").options || [];
            var tile = function (option) {
                return guidedChoice("intents", option, answers.intents.indexOf(option.id) !== -1, icons[option.id]);
            };
            return "<div class=\"ayu-usecase-grid\">" + usecaseOptions.filter(function (option) { return commonIds.indexOf(option.id) !== -1; }).map(tile).join("") + "</div>" + disclosure("setup-extra-uses", "More use cases", "Coding helpers, background phone link, websites, integrations, incognito and other specialist choices.", "<div class=\"ayu-usecase-grid\">" + usecaseOptions.filter(function (option) { return commonIds.indexOf(option.id) === -1; }).map(tile).join("") + "</div>") + "<div class=\"ayu-note\">GenAI may need model downloads. Desktop Automation and game mode each need their own permission on the next steps. A hands-free assistant needs your wake word, which you record after setup. Selecting a feature does not approve recording or capture.</div>";
        }
        if (step.id === "responses") {
            var options = setupQuestion("ai_path").options || [];
            var local = options.filter(function (option) { return option.id === "local_ollama" || option.id === "cloud_provider" || option.id === "google_gemini"; });
            var extra = options.filter(function (option) { return local.indexOf(option) === -1; });
            var optionsMarkup = function (items) { return "<div class=\"ayu-usecase-grid\">" + items.map(function (option) { return guidedChoice("ai_path", option, option.id === answers.ai_path, option.id === "local_ollama" ? "cpu" : "cloud"); }).join("") + "</div>"; };
            var localPath = guidedUsesLocalModel();
            return optionsMarkup(local) + disclosure("setup-other-runtimes", "Other response runtimes", "Native Ollama gateway, Hermes, OpenClaw and model guidance.", optionsMarkup(extra)) + "<div class=\"ayu-note ayu-note-" + (localPath ? "green" : "amber") + "\">" + (localPath ? "Local Ollama inference runs on this computer. Telegram and optional online tools still use their services." : "Hosted providers receive prompts and conversation context. Local history storage does not make hosted inference private to this computer.") + "</div>" + (localPath ? renderGuidedLocalModel() : "<div class=\"ayu-inline-actions\">" + button("Configure this provider", "setup-open-screen:ai:responses", "primary", "key") + "</div>");
        }
        if (step.id === "privacy") {
            var permissions = guidedPermissions();
            return "<div class=\"ayu-permission-questions\">" + GUIDED_PERMISSION_COPY.map(function (item) {
                var blocked = guidedPermissionBlocked(item[0], answers);
                var incognito = answers.intents.indexOf("incognito") !== -1 && ["save_conversations", "local_memory", "record_audio_calls", "record_video_calls"].indexOf(item[0]) !== -1;
                var enabled = Boolean(permissions[item[0]]) && !blocked && !incognito;
                return "<button type=\"button\" role=\"switch\" aria-checked=\"" + String(enabled) + "\" class=\"ayu-permission-question\" data-action=\"setup-permission:" + item[0] + "\"" + (blocked || incognito ? " disabled" : "") + ">" + icon(item[3]) + "<span><strong>" + escapeHtml(item[1]) + "</strong><small>" + escapeHtml(incognito ? "Off while Incognito is selected." : item[2]) + "</small></span><span class=\"ayu-switch\" aria-hidden=\"true\"><span></span></span><span class=\"ayu-switch-label\">" + (enabled ? "Yes" : "No") + "</span></button>";
            }).join("") + "</div><div class=\"ayu-note ayu-note-blue\">AutoYou stores selected history, memory and recordings on this server. Telegram, cloud models, cloud speech and enabled online tools can send data to their providers. Turning storage off does not delete earlier records.</div>";
        }
        if (step.id === "connect") {
            var networkOptions = setupQuestion("network_scope").options || [];
            var networkChoice = function (option) { return guidedChoice("network_scope", option, option.id === answers.network_scope, option.id === "telegram" ? "msg" : "wifi"); };
            var network = "<div class=\"ayu-usecase-grid\">" + networkOptions.filter(function (option) { return ["loopback", "telegram"].indexOf(option.id) !== -1; }).map(networkChoice).join("") + "</div>" + disclosure("setup-network-alternatives", "Other ways to connect", "Trusted LAN, paid Cloud Pair or a guarded temporary public link.", "<div class=\"ayu-usecase-grid\">" + networkOptions.filter(function (option) { return ["loopback", "telegram"].indexOf(option.id) === -1; }).map(networkChoice).join("") + "</div>");
            var secure = "<div class=\"ayu-setup-security\"><h3>Protect your server</h3><p>Use your own password before connecting a phone or another device.</p>" + renderPasswordDraftFields() + field("Security mode", select("security.mode", [{ value: "secure", label: "Password encryption (recommended)" }, { value: "secure_professional", label: "Password + shared authenticator" }, { value: "secure_professional_maximus", label: "Password + authenticator + local encryption" }])) + "<div class=\"ayu-inline-actions\">" + button("Save password & security", "security-save-baseline", "primary", "shield") + button("Manage authenticator", "setup-open-screen:security:pairing", "ghost", "key", "sm") + "</div></div>";
            var connection = answers.network_scope === "telegram" ? renderGuidedTelegram() : (answers.network_scope === "loopback" ? "<div class=\"ayu-note ayu-note-green\">The saved plan keeps the server at <code>127.0.0.1</code> and turns off public links. Use Chat on this computer. Existing messaging and cloud connections are managed separately.</div>" : "<div class=\"ayu-note ayu-note-amber\">" + (answers.network_scope === "cloud_pair" ? "Cloud Pair uses an optional paid service. Link your account on Connectivity, then return here." : "This choice widens reachability. Review the network warning and apply it separately on the final step. LAN changes take effect after restarting AutoYou.") + "</div><div class=\"ayu-inline-actions\">" + button("Open connection options", "setup-open-screen:connectivity", "secondary", "wifi") + button("Other messaging partners", "setup-open-screen:messaging:partners", "ghost", "msg") + "</div>");
            return network + secure + connection;
        }
        var ready = guidedReadiness();
        var readiness = "<div class=\"ayu-readiness-list\">" + ready.map(function (item) { return "<div><span class=\"ayu-readiness-icon " + (item.ready ? "ready" : "") + "\">" + icon(item.ready ? "check" : "info") + "</span><span><strong>" + escapeHtml(item.label) + "</strong><small>" + escapeHtml(item.ready ? "Ready" : item.copy) + "</small></span>" + (!item.ready && item.label !== "Applied setup plan" ? button("Review", item.action, "ghost", "arrowRight", "sm") : "") + "</div>"; }).join("") + "</div>";
        var recipe = state.setup.recipe;
        var recipeMarkup = recipe ? renderSetupRecipePreview(setupProfilesPayload(), answers).replace(button("Apply safe settings", "setup-apply-recipe", "primary", "save"), "") + "<h3>Agent changes</h3><div class=\"ayu-note\"><strong>Enable:</strong> " + escapeHtml(getByPath(recipe, "agent_choices.enable", []).join(", ")) + "<br><strong>Disable:</strong> " + escapeHtml(getByPath(recipe, "agent_choices.disable", []).join(", ") || "None") + "</div>" + disclosure("setup-config-patch", "Configuration changes", "The validated configuration patch this plan saves.", "<pre class=\"ayu-note ayu-mono\">" + escapeHtml(JSON.stringify(recipe.safe_config_patch || {}, null, 2)) + "</pre>") : "<div class=\"ayu-note\">Preview your plan to see the exact settings, agent choices, network warnings and restart notes.</div>";
        var followUps = "";
        if (answers.intents.indexOf("assistant_mode") !== -1) {
            followUps += "<div class=\"ayu-note ayu-note-blue\"><strong>Hands-free assistant</strong><p>After you apply the plan, record and train your wake word, test it, then turn Assistant mode on. Nothing is transcribed before the wake word.</p><div class=\"ayu-inline-actions\">" + button("Set up the wake word", "assistant-open-setup", "secondary", "mic", "sm") + button("Assistant permissions", "setup-open-screen:permissions:assistant", "ghost", "shield", "sm") + "</div></div>";
        }
        if (answers.intents.indexOf("games") !== -1) {
            followUps += "<div class=\"ayu-note ayu-note-blue\"><strong>Games</strong><p>" + escapeHtml(guidedPermissions().game_mode ? "Game mode streams this computer's screen and sound to players. Interact shows what each player presses and, when you turn it on, their camera video." : "Game Studio builds offline games for connected devices. Turn on game mode in Privacy to stream a game from this computer.") + "</p><div class=\"ayu-inline-actions\">" + button("Open Interact", "setup-open-screen:interact", "ghost", "agents", "sm") + "</div></div>";
        }
        return readiness + followUps + (state.setup.progress ? "<div class=\"ayu-note ayu-note-blue\" role=\"status\">" + escapeHtml(state.setup.progress) + "</div>" : "") + (state.setup.applyError ? "<div class=\"ayu-note ayu-note-red\" role=\"alert\">" + escapeHtml(state.setup.applyError) + "</div>" : "") + "<div class=\"ayu-inline-actions\">" + button("Preview my plan", "setup-preview-recipe", "secondary", "search", "", state.setup.applying ? "disabled" : "") + button(state.setup.applied ? "Apply again" : "Apply settings & agents", "setup-guided-apply", "primary", "save", "", state.setup.applying ? "disabled" : "") + button("Start services & finish", "setup-guided-boot", "green", "power", "", !ready.every(function (item) { return item.ready; }) || state.setup.applying ? "disabled" : "") + "</div>" + disclosure("setup-exact-plan", "Exact plan & network changes", "See validated settings and apply any guarded network changes separately.", recipeMarkup) + "<div class=\"ayu-note\">Applying saves configuration and updates the selected agent registry. Starting services restarts the AI runtime to load those agents. GenAI models and media libraries still need their own setup.</div>";
    }

    // Everything that starts or reconnects by itself when AutoYou opens, with a
    // link to the screen that owns each setting.
    function renderBootStartupSummary() {
        var cfg = bootstrapConfig();
        var assistant = assistantState().status;
        var rows = [
            ["Public link", getByPath(cfg, "tunnelmole.auto_start_on_boot", false) ? "Reconnects on startup" : "Starts only when you open it", "setup-open-screen:connectivity:remote", "wifi"],
            ["Hosted website link", getByPath(state.forms, "page.websiteHosting.auto_start_on_boot", false) ? "Reconnects on startup" : "Off", "setup-open-screen:page:websites", "page"],
            ["Hands-free assistant", assistant ? (assistant.enabled ? "On - answers after \u201c" + (assistant.wake_phrase || "the wake word") + "\u201d" : "Off") : "Set up in Chat & History", "assistant-open-setup", "mic"],
            ["Game mode", getByPath(cfg, "video_call.remote_desktop.game_enabled", false) ? "Players can stream games from this computer" : "Off", "setup-open-screen:permissions:desktop", "play"],
            ["Remote Desktop input", getByPath(cfg, "video_call.remote_desktop.control_enabled", false) ? "Allowed for paired devices" : "Off", "setup-open-screen:permissions:desktop", "agents"]
        ];
        return "<div class=\"ayu-list\">" + rows.map(function (row) {
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(row[0]) + "</strong><p>" + escapeHtml(row[1]) + "</p></div><div class=\"ayu-inline-actions\">" + button("Manage", row[2], "ghost", row[3], "sm") + "</div></div>";
        }).join("") + "</div>";
    }

    function renderBootMaintenanceScreen() {
        var startup = checkbox("aiAgent.auto_start", "Start AutoYou AI on server boot")
            + checkbox("page.auto_start", "Start Websites & Browser on server boot")
            + field("Keep this computer awake", select("videoCall.remote_desktop.keep_awake", [
                { value: "off", label: "Off - follow this computer's sleep and lock settings" },
                { value: "in_use", label: "While the screen is shared or controlled" },
                { value: "always", label: "Always, while AutoYou Server is running" }
            ]), "Windows and macOS. Stops the display sleeping so remote sessions and game streams are not cut off by an idle lock.")
            + "<div class=\"ayu-inline-actions\">" + button("Save startup choices", "setup-save-startup", "primary", "save") + "</div>";
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Boot & maintenance</h1><p>What starts with AutoYou, the services running now, software updates, and the manual bootstrap reference.</p></div>" + button("Back to guided setup", "setup-mode:guided", "secondary", "arrowLeft") + "</div>"
            + "<div class=\"ayu-grid-2\">" + panel("Startup services", "Saved startup choices for your local services.", startup) + panel("Running now", "Start, stop or restart each local service.", renderOverviewQuickControls()) + "</div>"
            + panel("Also starts with AutoYou", "Links, modes and helpers that reconnect or stay on after a restart. Each is changed on its own screen.", renderBootStartupSummary())
            + renderSoftwareUpdatePanel()
            + disclosure("setup-manual-bootstrap", "Manual bootstrap reference", "The command-line path and troubleshooting guide for the same setup.", "<p>The guided flow covers identity, use cases, responses, privacy, connection and startup. Use the bootstrap guide for command-line installation or recovery.</p><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary\" href=\"/guides/bootstrap\" target=\"_blank\" rel=\"noopener noreferrer\">Open Bootstrap Guide</a>" + button("Open detailed setup", "setup-mode:advanced", "ghost", "bolt"))
            + "</div>";
    }

    function renderSetupScreen() {
        if (state.setup.mode === "guided" && Number(getByPath(setupProfilesPayload(), "version", 0)) < 3) {
            return "<div class=\"ayu-screen\"><div class=\"ayu-note ayu-note-amber\"><strong>Restart AutoYou to load guided setup.</strong><p>The new setup catalog needs the updated server runtime. Existing detailed setup remains available until then.</p><div class=\"ayu-inline-actions\">" + button("Open detailed setup", "setup-mode:advanced", "secondary", "bolt") + button("Refresh after restart", "setup-refresh", "ghost", "refresh") + "</div></div></div>";
        }
        if (state.setup.mode === "advanced") {
            return "<div class=\"ayu-setup-modebar\">" + button("Back to guided setup", "setup-mode:guided", "secondary", "arrowLeft") + "<span>Detailed setup and existing recipes</span></div>" + renderAdvancedSetupScreen();
        }
        if (state.setup.mode === "boot") {
            return renderBootMaintenanceScreen();
        }
        var index = Math.max(0, Math.min(Number(state.setup.guidedStep) || 0, GUIDED_SETUP_STEPS.length - 1));
        var step = GUIDED_SETUP_STEPS[index];
        var progress = Math.round(index / (GUIDED_SETUP_STEPS.length - 1) * 100);
        return "<div class=\"ayu-screen ayu-guided-setup\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><div class=\"ayu-kicker\">Setup & Boot</div><h1>Guided setup</h1><p>Configure use cases, responses, permissions, connectivity, and startup.</p></div><div class=\"ayu-inline-actions\">" + button("Boot & maintenance", "setup-mode:boot", "secondary", "power", "sm") + button("Detailed setup", "setup-mode:advanced", "ghost", "more", "sm") + "</div></div><nav class=\"ayu-setup-progress\" aria-label=\"Setup steps\">" + GUIDED_SETUP_STEPS.map(function (item, position) { return "<button type=\"button\" class=\"" + (index === position ? "current" : position < index ? "visited" : "") + "\" data-action=\"setup-guided-step:" + position + "\"" + (index === position ? " aria-current=\"step\"" : "") + "><span>" + (position < index ? icon("check") : String(position + 1)) + "</span><strong>" + item.label + "</strong></button>"; }).join("") + "</nav><div class=\"ayu-setup-progress-track\" role=\"progressbar\" aria-label=\"Setup navigation progress\" aria-valuemin=\"0\" aria-valuemax=\"100\" aria-valuenow=\"" + progress + "\"><span style=\"width:" + progress + "%\"></span></div><div class=\"ayu-guided-layout\"><section id=\"ayu-setup-current\" class=\"ayu-guided-content\"><div class=\"ayu-guided-heading\"><span class=\"ayu-kicker\">Step " + (index + 1) + " of " + GUIDED_SETUP_STEPS.length + "</span><h2 tabindex=\"-1\" data-setup-heading>" + step.title + "</h2><p>" + step.copy + "</p></div><div class=\"ayu-guided-step-body\">" + renderGuidedSetupBody(step) + "</div><div class=\"ayu-guided-footer\"><span>" + (index === 2 && guidedUsesLocalModel() ? "Continue keeps this model and saves a changed selection" : (state.setup.applied ? "Plan saved" : "Your choices are saved when you apply the plan")) + "</span><div class=\"ayu-inline-actions\">" + (index > 0 ? button("Back", "setup-guided-step:" + (index - 1), "secondary", "arrowLeft") : "") + (index < GUIDED_SETUP_STEPS.length - 1 ? button("Continue", "setup-guided-continue", "primary", "arrowRight") : button("Refresh readiness", "setup-refresh", "secondary", "refresh")) + "</div></div></section>" + renderSetupPlanSummary() + "</div></div>";
    }

    async function applyGuidedSetup() {
        if (state.setup.applying) return;
        var readiness = guidedReadiness();
        if (!readiness[0].ready || !readiness[1].ready || !readiness[2].ready) {
            throw new Error("Finish the password, response model, and selected connection checks before applying your plan.");
        }
        state.setup.applying = true;
        state.setup.applied = false;
        state.setup.applyError = "";
        try {
            var answers = clone(currentSetupAnswers());
            guidedPermissions();
            state.setup.progress = "Saving local settings...";
            renderApp();
            await patchConfig({ server: { name: getByPath(state.forms, "overview.serverName", "AutoYou-Server") }, ui_theme: getByPath(state.forms, "overview.adminTheme", "light") });
            var response = await applySetupRecipe(false);
            var recipe = response.recipe;
            var choices = recipe.agent_choices || { enable: (recipe.recommended_agents || []).map(function (agent) { return agent.name; }), disable: [] };
            var overview = getByPath(state.bootstrap, "agents.agent_overview", []);
            var installed = overview.filter(function (agent) { return agent.installed; }).map(function (agent) { return agent.agent_name; });
            var available = overview.map(function (agent) { return agent.agent_name; });
            var actions = choices.enable.filter(function (name) { return installed.indexOf(name) === -1 && available.indexOf(name) !== -1; }).map(function (name) { return { name: name, install: true }; });
            choices.disable.forEach(function (name) { if (installed.indexOf(name) !== -1) actions.push({ name: name, install: false }); });
            for (var i = 0; i < actions.length; i += 1) {
                state.setup.progress = (actions[i].install ? "Enabling " : "Disabling ") + prettyLabel(actions[i].name) + " (" + (i + 1) + " of " + actions.length + ")...";
                renderApp();
                await postJson(actions[i].install ? "/api/agents/install" : "/api/agents/uninstall", { agent_name: actions[i].name });
            }
            await refreshBootstrap();
            state.setup.answers = answers;
            state.setup.applied = true;
            state.agentWorkbench.aiRestartRequired = actions.length > 0;
            state.setup.progress = "Local settings and selected agents saved. Start services to load the new plan.";
        } catch (error) {
            state.setup.applyError = "Setup stopped: " + error.message + ". Earlier successful changes are saved. Review the plan and retry to finish.";
            state.setup.progress = "";
            throw error;
        } finally {
            state.setup.applying = false;
            renderApp();
        }
    }

    async function bootGuidedSetup() {
        if (guidedUsesLocalModel()) await refreshGuidedLocalModels();
        if (!guidedReadiness().every(function (item) { return item.ready; })) throw new Error("Complete the setup checks before starting services.");
        var answers = currentSetupAnswers();
        if ((answers.network_scope === "lan" || answers.network_scope === "public_proxy") && Object.keys(getByPath(state.setup.recipe, "guarded_config_patch", {})).some(function (section) {
            var expected = state.setup.recipe.guarded_config_patch[section];
            return Object.keys(expected).some(function (key) { return JSON.stringify(getByPath(bootstrapConfig(), section + "." + key, null)) !== JSON.stringify(expected[key]); });
        })) throw new Error("Apply the guarded network changes in Exact plan before finishing this connection choice.");
        state.setup.progress = "Starting the local services you selected...";
        renderApp();
        var nativeGateway = answers.ai_path === "native_ollama_gateway" || answers.ai_path === "odysseus";
        if (nativeGateway) {
            var gateway = await requestJson(answers.ai_path === "native_ollama_gateway" ? "/api/ai/ollama/status" : "/api/ai/odysseus/status");
            if (!gateway.available) throw new Error("Your selected response gateway is unavailable. Configure it in AI & Models and retry.");
        } else {
            await handleServiceAction("service:ai:restart");
        }
        var pageNeeded = getByPath(bootstrapConfig(), "autoyou_page.auto_start", false) || currentSetupAnswers().intents.some(function (intent) { return ["media_center", "learning", "agent_websites", "genai"].indexOf(intent) !== -1; });
        if (pageNeeded) await handleServiceAction("service:page:start");
        await ensureSetupData(true);
        if (!nativeGateway && !serviceStatusIsRunning(getByPath(state.bootstrap, "status.ai_agent.status", ""))) throw new Error("AI is not running yet. Check AI & Models and retry Start services.");
        if (pageNeeded && !serviceStatusIsRunning(getByPath(state.bootstrap, "status.autoyou_page.status", ""))) throw new Error("Websites & Browser is not running yet. Check its service status and retry Start services.");
        var liveHost = getByPath(state.bootstrap, "status.instance.bind_host", "");
        if (["loopback", "telegram", "cloud_pair"].indexOf(answers.network_scope) !== -1 && liveHost && normalizeOverviewBindHost(liveHost) !== "127.0.0.1") throw new Error("Your local-only setting is saved, but the running server still uses a wider network bind. Restart AutoYou locally, then verify Connectivity before finishing.");
        await postJson("/api/wizard/complete", { completed: true });
        syncSetupCompletion(true);
        state.setup.progress = "Setup complete. Your local server is ready.";
        renderApp();
        setNotice("success", "AutoYou is ready. Open Chat to try it.");
    }

    function renderAdvancedSetupScreen() {
        var setup = state.setup.payload || {};
        var status = getByPath(state.bootstrap, "status", {});
        var cfg = bootstrapConfig();
        var guides = getByPath(state.bootstrap, "metadata.guides", []);
        var securityModes = getByPath(state.bootstrap, "metadata.security_modes", []);
        var tunnelMeta = getByPath(state.bootstrap, "metadata.tunnelmole", {});
        var bootstrapGuide = Array.isArray(guides) ? guides.find(function (guide) { return guide.href === "/guides/bootstrap"; }) : null;
        var setupComplete = Boolean(getByPath(setup, "wizard_completed", getByPath(cfg, "onboarding.wizard_completed", false)));
        var completedAt = getByPath(setup, "wizard_completed_at", getByPath(cfg, "onboarding.wizard_completed_at", ""));
        var aiSummary = getByPath(setup, "ai_provider_summary", prettyLabel(getByPath(cfg, "ai_provider.provider", "ollama")));
        var messaging = getByPath(setup, "messaging", {});
        var connectivity = getByPath(setup, "connectivity", {});
        var ollama = getByPath(setup, "ollama", {});
        var localModels = getByPath(ollama, "local_models", []);
        var passwordChanged = Boolean(getByPath(setup, "password_changed", !getByPath(setup, "using_default_password", false)));
        var totpCount = Number(getByPath(setup, "totp_client_count", getByPath(state.bootstrap, "status.totp.usable_totp_client_count", 0))) || 0;
        var setupTelegramStatus = getByPath(messaging, "telegram.status", getByPath(status, "telegram.status", "Unknown"));
        var setupTelegramApprovedSenderCount = telegramApprovedSenderIds().length;
        var setupTelegramReady = Boolean(getByPath(messaging, "telegram.configured", false) || isConnectedStatus(setupTelegramStatus) || setupTelegramApprovedSenderCount > 0);
        var setupTelegramDetail = setupTelegramApprovedSenderCount
            ? String(setupTelegramApprovedSenderCount) + " approved Telegram Bot sender ID" + (setupTelegramApprovedSenderCount === 1 ? "" : "s")
            : (setupTelegramReady ? getByPath(messaging, "telegram.label", "Configured") : "Telegram Bot is not configured yet.");
        var setupTelegramTone = setupTelegramApprovedSenderCount > 0 ? "green" : (setupTelegramReady ? statusTone(setupTelegramStatus) : "gray");
        var setupTelegramUserSummary = buildTelegramUserStatusSummary();
        var setupTelegramUserStatus = setupPartnerStatusLabel(setupTelegramUserSummary.displayStatus, getByPath(messaging, "telegram_user.status", getByPath(status, "telegram_user.status", "Unknown")));
        var setupTelegramUserReady = Boolean(
            getByPath(messaging, "telegram_user.connected", false) ||
            setupTelegramUserSummary.connected ||
            isConnectedStatus(setupTelegramUserStatus)
        );
        var setupTelegramUserConfigured = Boolean(
            getByPath(messaging, "telegram_user.configured", false) ||
            getByPath(cfg, "telegram_user.enabled", false) ||
            setupTelegramUserReady
        );
        var setupTelegramUserDetail = setupTelegramUserReady
            ? "Your Saved Messages connection is ready."
            : "Connect your own Telegram account to use Saved Messages.";
        var setupSignalSummary = buildSignalStatusSummary();
        var setupSignalStatus = setupPartnerStatusLabel(setupSignalSummary.displayStatus, getByPath(messaging, "signal.status", getByPath(status, "signal.status", "Unknown")));
        var setupSignalReady = Boolean(
            getByPath(messaging, "signal.paired", false) ||
            setupSignalSummary.paired ||
            setupSignalSummary.phoneNumber ||
            isConnectedStatus(setupSignalSummary.displayStatus) ||
            isConnectedStatus(setupSignalStatus)
        );
        var setupSignalConfigured = Boolean(getByPath(messaging, "signal.configured", false) || getByPath(cfg, "signal.enabled", false) || setupSignalReady);
        var setupSignalDetail = setupSignalReady
            ? firstMeaningfulText(setupSignalSummary.phoneNumber, getByPath(messaging, "signal.label", ""), getByPath(status, "signal.name", ""), "Connected owner bridge is available.")
            : "Pair Signal when you need a phone-based fallback connection.";
        var setupWhatsappSummary = buildWhatsAppStatusSummary();
        var setupWhatsappStatus = setupPartnerStatusLabel(setupWhatsappSummary.displayStatus, getByPath(messaging, "whatsapp.status", getByPath(status, "whatsapp.status", "Unknown")));
        var setupWhatsappReady = Boolean(
            getByPath(messaging, "whatsapp.paired", false) ||
            setupWhatsappSummary.paired ||
            setupWhatsappSummary.ready ||
            setupWhatsappSummary.phoneNumber ||
            setupWhatsappSummary.snapshotReady ||
            setupWhatsappSummary.snapshotPhoneNumber ||
            isConnectedStatus(setupWhatsappStatus) ||
            ["READY", "CONNECTED"].indexOf(setupWhatsappSummary.clientState) !== -1
        );
        var setupWhatsappConfigured = Boolean(getByPath(messaging, "whatsapp.configured", false) || getByPath(cfg, "whatsapp.enabled", false) || setupWhatsappReady);
        var setupWhatsappDetail = setupWhatsappReady
            ? firstMeaningfulText(setupWhatsappSummary.phoneNumber, setupWhatsappSummary.snapshotPhoneNumber, getByPath(messaging, "whatsapp.label", ""), getByPath(status, "whatsapp.name", ""), "Connected owner bridge is available.")
            : "Pair WhatsApp when you need a phone-based fallback connection.";
        var anyMessagingPartner = Boolean(
            setupTelegramReady ||
            setupTelegramUserConfigured ||
            setupSignalConfigured ||
            setupWhatsappConfigured
        );
        var cloudConnected = Boolean(getByPath(status, "cloud.connected", false) || getByPath(connectivity, "cloud_connected", false));
        var activeStepIndex = Math.max(0, Math.min(state.setup.activeStep || 0, SETUP_WIZARD_STEPS.length - 1));
        var currentStep = SETUP_WIZARD_STEPS[activeStepIndex];
        var selectedSecurityMode = getByPath(state.forms, "security.mode", getByPath(cfg, "security.mode", "secure"));
        var securityHelp = SECURITY_MODE_HELP[selectedSecurityMode] || SECURITY_MODE_HELP.normal;
        var selectedSecurityTier = normalizeSecurityTier(getByPath(state.forms, "security.tier", getByPath(cfg, "security.tier", "B")));
        var securityTierHelp = SECURITY_TIER_HELP[selectedSecurityTier] || SECURITY_TIER_HELP.B;
        var securityModeOptions = Array.isArray(securityModes) && securityModes.length ? securityModes.map(function (mode) {
            return { value: mode.id, label: mode.label };
        }) : [
            { value: "normal", label: "Normal Mode (No Encryption)" },
            { value: "secure", label: "Secure Mode (Password Only)" },
            { value: "secure_professional", label: "Secure Professional (Password + 2FA)" },
            { value: "secure_professional_maximus", label: "Secure Professional Maximus" }
        ];
        var pairCodeOptions = getByPath(tunnelMeta, "pair_code_modes", []).map(function (item) {
            return { value: item.id, label: item.label };
        });
        if (!pairCodeOptions.length) {
            pairCodeOptions = [{ value: getByPath(state.forms, "connectivity.tunnelmole.pair_code_mode", "random_otp"), label: prettyLabel(getByPath(state.forms, "connectivity.tunnelmole.pair_code_mode", "random_otp")) }];
        }
        var connectionModeOptions = getByPath(tunnelMeta, "connection_modes", []).map(function (item) {
            return { value: item.id, label: item.label };
        });
        if (!connectionModeOptions.length) {
            connectionModeOptions = [{ value: getByPath(state.forms, "connectivity.tunnelmole.connection_mode", "timed"), label: prettyLabel(getByPath(state.forms, "connectivity.tunnelmole.connection_mode", "timed")) }];
        }
        var savedSecurityBaseline = String(getByPath(cfg, "security.mode", "secure"));
        var securityModeReady = savedSecurityBaseline !== "normal";
        if (savedSecurityBaseline === "secure_professional" || savedSecurityBaseline === "secure_professional_maximus") {
            securityModeReady = securityModeReady && totpCount > 0;
        }
        var stepReady = {
            "account": Boolean(getByPath(status, "cloud.account_signed_in", false) || getByPath(status, "software_update.signed_in", false)),
            "name-theme": Boolean(getByPath(cfg, "server.name", "")),
            "security-basics": securityModeReady,
            "ai-provider": Boolean(getByPath(cfg, "ai_provider.provider", "")),
            "manage-models": !isOllamaProvider(activeAiProvider()) || (Array.isArray(localModels) && localModels.length > 0),
            "messaging-partner": cloudConnected || anyMessagingPartner,
            "connectivity": cloudConnected || Boolean(getByPath(status, "tunnelmole.public_url", "") || getByPath(cfg, "tunnelmole.enabled", false)),
            "speech": Boolean(getByPath(cfg, "speech.stt.model", "")),
            "finish": setupComplete
        };
        var stepPickerMarkup = renderChoiceCards(SETUP_WIZARD_STEPS.map(function (step, index) {
            var ready = Boolean(stepReady[step.id]);
            var current = index === activeStepIndex;
            return {
                id: String(index),
                eyebrow: "Step " + (index + 1) + " of " + SETUP_WIZARD_STEPS.length,
                label: step.label,
                description: step.subtitle,
                badgeLabel: current ? "Current" : (ready ? "Ready" : "Pending"),
                badgeTone: current ? "blue" : (ready ? "green" : "gray")
            };
        }), String(activeStepIndex), "setup-step");
        var progressMarkup = (state.setup.loading && !state.setup.payload ? "<div class=\"ayu-empty\">Loading first-run bootstrap state...</div>" : "<div class=\"ayu-note ayu-note-" + escapeHtml(setupComplete ? "green" : "amber") + "\">" + escapeHtml(setupComplete ? "Bootstrap checklist marked complete." : "Bootstrap checklist is still open for this server.") + "</div>") + renderStatusRows([
            { label: "Checklist state", value: setupComplete ? "Complete" : "Needs setup", help: "Controls whether first-run onboarding still surfaces as pending." },
            { label: "Completed at", value: completedAt || "Not completed yet", mono: true },
            { label: "Current step", value: currentStep.label, help: currentStep.subtitle },
            { label: "Bootstrap guide", value: bootstrapGuide ? bootstrapGuide.title : "No bootstrap guide returned" }
        ]) + stepPickerMarkup;
        var currentStepBody = "";

        if (currentStep.id === "account") {
            var accountSignedIn = Boolean(getByPath(status, "cloud.account_signed_in", false) || getByPath(status, "software_update.signed_in", false));
            var accountEmail = String(getByPath(status, "cloud.email", "") || "");
            currentStepBody = "<div class=\"ayu-note ayu-note-" + escapeHtml(accountSignedIn ? "green" : "blue") + "\">"
                + escapeHtml(accountSignedIn
                    ? "This server is signed in to a free AutoYou account. Software updates and rewards are active. Paid Cloud Pair remains optional and separate."
                    : "Sign in to a free AutoYou account. It costs nothing, needs no card, and enables software updates and rewards. Paid Cloud Pair remains optional and separate.")
                + "</div>"
                + renderStatusRows([
                    { label: "Account", value: accountSignedIn ? (accountEmail || "Signed in") : "Not signed in", mono: Boolean(accountEmail) },
                    { label: "Signed updates", value: accountSignedIn ? "Enabled" : "Needs an account", help: "Update manifests are served only to a signed-in AutoYou install." },
                    { label: "Server password", value: "Unchanged", help: "Your AutoYou account and this server's password are separate credentials. Signing in does not alter the password." }
                ])
                + "<div class=\"ayu-soft-divider\"></div><div class=\"ayu-inline-actions\">"
                + "<a class=\"ayu-link-btn ayu-btn ayu-btn-" + (accountSignedIn ? "secondary" : "primary") + " ayu-btn-sm\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">"
                + icon("cloud") + "<span>" + (accountSignedIn ? "Re-link AutoYou account" : "Sign in free to AutoYou") + "</span></a>"
                + button("Refresh state", "refresh-bootstrap", "ghost", "refresh", "sm")
                + "</div>"
                + "<div class=\"ayu-note ayu-note-blue\"><strong>Next step:</strong> Continue to Finish. You can sign in later from Overview if you want to skip this now."
                + "<div class=\"ayu-inline-actions\">" + button("Continue to Finish", "setup-next", "secondary", "check", "sm") + "</div></div>";
        } else if (currentStep.id === "name-theme") {
            currentStepBody = "<div class=\"ayu-note\">Name this server and choose the admin theme first. The name appears during pairing, in client headers, logs, and exported setup QR codes.</div>" + renderStatusRows([
                { label: "Server name", value: getByPath(state.forms, "overview.serverName", getByPath(cfg, "server.name", "AutoYou-Server")) },
                { label: "Admin shell theme", value: prettyLabel(getByPath(state.forms, "overview.adminTheme", "light")) }
            ]) + "<div class=\"ayu-soft-divider\"></div>" + field("Server name", input("overview.serverName", { placeholder: "AutoYou-Server" }), "Shown to clients during pairing and in exported setup QR codes.") + field("Admin shell theme", select("overview.adminTheme", [{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }]), "Changes the admin shell only. Agent Websites follows each device's system appearance.") + "<div class=\"ayu-inline-actions\">" + button("Save name & theme", "save-overview", "primary", "save") + "</div><div class=\"ayu-note ayu-note-blue\"><strong>Next step:</strong> Continue to Security & 2FA to harden the admin baseline.<div class=\"ayu-inline-actions\">" + button("Continue to Security & 2FA", "setup-next", "secondary", "shield", "sm") + "</div></div>";
        } else if (currentStep.id === "security-basics") {
            currentStepBody = "<div class=\"ayu-note ayu-note-" + escapeHtml(passwordChanged ? "green" : "blue") + "\">" + escapeHtml(passwordChanged ? "A custom pairing password is saved for this server." : "Default password autoyou123 is active for first setup. Rotate it here when ready.") + "</div>" + renderStatusRows([
                { label: "Password", value: passwordChanged ? "Custom saved" : "Default autoyou123" },
                { label: "Current security mode", value: prettyLabel(selectedSecurityMode), help: securityHelp.description },
                { label: "Shared authenticator", value: totpCount ? "Configured" : "Not configured", help: "One shared authenticator setup is used for Secure Professional pairing, authenticator pair-code mode, and admin elevation." }
            ]) + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Password and security mode</h3>" + renderPasswordDraftFields() + renderPasswordGeneratorTools() + field("Security mode", select("security.mode", securityModeOptions), securityHelp.description) + field("Pairing security tier", select("security.tier", SECURITY_TIER_OPTIONS), securityTierHelp) + "<div class=\"ayu-inline-actions\">" + button("Save security baseline", "security-save-baseline", "primary", "save") + button("Update password only", "security-save-password", "secondary", "key") + button("Save security mode only", "security-save-mode", "ghost", "shield") + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Shared authenticator</h3><div class=\"ayu-note ayu-note-blue\">AutoYou keeps one shared authenticator setup for Secure Professional pairing, authenticator pair-code mode, and admin elevation.</div>" + renderTotpManagementBody() + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Automatic Configuration Setup</h3>" + renderZeroTouchPairingBody() + "<div class=\"ayu-note ayu-note-blue\"><strong>Next step:</strong> Continue to AI & Models once the security baseline is saved.<div class=\"ayu-inline-actions\">" + button("Continue to AI & Models", "setup-next", "secondary", "cpu", "sm") + "</div></div>";
        } else if (currentStep.id === "ai-provider") {
            currentStepBody = "<div class=\"ayu-note\">Pick the AI path that powers this machine first. The rest of the wizard adjusts around that decision.</div>" + renderAiProviderSettingsBody();
        } else if (currentStep.id === "manage-models") {
            currentStepBody = "<div class=\"ayu-note\">Local models stay separate from provider choice so you can switch back to on-device AI without rebuilding the library.</div>" + renderManageModelsBody();
        } else if (currentStep.id === "messaging-partner") {
            var partnerRows = [
                { label: "Cloud Pair", status: cloudConnected ? "Connected" : getByPath(status, "cloud.status", getByPath(status, "cloud.detail", "Not linked")), detail: cloudConnected ? getByPath(status, "cloud.email", "Connected") : "Recommended - the easiest hosted pairing path. Link to AutoYou Cloud below.", tone: cloudConnected ? "green" : statusTone(getByPath(status, "cloud.status", getByPath(status, "cloud.detail", ""))) },
                { label: "Telegram Bot", status: setupTelegramStatus, detail: setupTelegramDetail, tone: setupTelegramTone },
                { label: "Telegram User", status: setupTelegramUserStatus, detail: setupTelegramUserDetail, tone: setupTelegramUserConfigured ? statusTone(setupTelegramUserStatus) : "gray" },
                { label: "Signal", status: setupSignalStatus, detail: setupSignalDetail, tone: setupSignalConfigured ? statusTone(setupSignalStatus) : "gray" },
                { label: "WhatsApp", status: setupWhatsappStatus, detail: setupWhatsappDetail, tone: setupWhatsappConfigured ? statusTone(setupWhatsappStatus) : "gray" }
            ];
            currentStepBody = "<div class=\"ayu-note\">Messaging partners are only required when Cloud Pair is not your only remote path. Keep at least one fallback configured for non-cloud pairing flows.</div><div class=\"ayu-list\">" + partnerRows.map(function (row) {
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(row.label) + "</strong><p>" + escapeHtml(row.detail) + "</p></div><div>" + badge(row.status || "Unknown", row.tone || "gray") + "</div></div>";
            }).join("") + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Telegram Bot onboarding</h3>" + renderTelegramOnboardingBody({ compact: true }) + "<div class=\"ayu-note ayu-note-blue\">Telegram User is separate from Telegram Bot. It connects your own account and keeps AutoYou in Saved Messages only.</div><div class=\"ayu-inline-actions\">" + (cloudConnected ? "" : "<a class=\"ayu-link-btn ayu-btn ayu-btn-primary\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Link to AutoYou Cloud</span></a>") + button("Open messaging", "setup-open-screen:messaging", cloudConnected ? "primary" : "secondary", "msg") + button("Open connectivity", "setup-open-screen:connectivity", "secondary", "wifi") + "</div>";
        } else if (currentStep.id === "connectivity") {
            currentStepBody = renderStatusRows([
                { label: "Cloud link", value: cloudConnected ? "Connected" : getByPath(status, "cloud.status", getByPath(status, "cloud.detail", "Not linked")), help: cloudConnected ? getByPath(status, "cloud.email", "Connected") : "Use Cloud Pair when you want AutoYou-hosted pairing." },
                { label: "Public URL", value: getByPath(status, "tunnelmole.public_url", getByPath(connectivity, "tunnelmole_public_url", "No public URL")), mono: true },
                { label: "Pair URL", value: getByPath(status, "tunnelmole.pair_url", getByPath(connectivity, "pair_url", "No pair URL")), mono: true }
            ]) + "<div class=\"ayu-soft-divider\"></div>" + renderSetupCloudLinkNote(cloudConnected) + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 4px;font-size:15px;\">Public link</h3><div class=\"ayu-hint\" style=\"margin-bottom:6px\">Use this when you are not using Cloud Pair and clients connect from outside your LAN.</div>" + checkbox("connectivity.tunnelmole.enabled", "Enable public link", "Gives this server a public link so clients outside your LAN can pair.") + "<div class=\"ayu-grid-2\">" + field("Timed lifetime (minutes)", input("connectivity.tunnelmole.timeout_minutes", { type: "number" })) + field("Pairing code timeout", input("connectivity.tunnelmole.otp_timeout_minutes", { type: "number" })) + field("Pair-code mode", select("connectivity.tunnelmole.pair_code_mode", pairCodeOptions)) + field("Connection mode", select("connectivity.tunnelmole.connection_mode", connectionModeOptions)) + "</div>" + checkbox("connectivity.tunnelmole.otp_multiuse", "Allow pairing code reuse within the configured timeout window") + checkbox("connectivity.tunnelmole.url_only_pair", "Share URL only (most secure)", "Secure Professional + Authenticator pair-code mode: AutoYou sends only the public link. Clients sign in with the shared 2FA setup key and password you handed over separately - nothing secret travels over the message.") + checkbox("connectivity.tunnelmole.auto_start_on_boot", "Auto-connect public URL on startup", "Brings your persistent public link back online automatically each time AutoYou starts. Requires a Public Proxy plan; free servers skip this and keep using on-demand links.") + "<div class=\"ayu-inline-actions\">" + button("Save link settings", "save-tunnelmole", "primary", "save") + button("Start link", "service:tunnelmole:start", "green", "play", "sm") + button("Stop link", "service:tunnelmole:stop", "secondary", "stop", "sm") + button("Refresh status", "service:tunnelmole:refresh", "ghost", "refresh", "sm") + button("Open full connectivity", "setup-open-screen:connectivity", "ghost", "wifi", "sm") + "</div>";
        } else if (currentStep.id === "speech") {
            currentStepBody = (state.speechLibrary.loading ? "<div class=\"ayu-empty\">Loading speech model status...</div>" : "") + renderSpeechProviderSettingsBody() + "<div class=\"ayu-soft-divider\"></div>" + renderSpeechRecognitionBody();
        } else {
            currentStepBody = "<div class=\"ayu-note ayu-note-" + escapeHtml(setupComplete ? "green" : "amber") + "\">" + escapeHtml(setupComplete ? "The bootstrap checklist is already complete. Reopen it if you want the first-run reminder to return." : "Review the checklist below, then mark bootstrap complete when the local path is ready.") + "</div><div class=\"ayu-list\">" + SETUP_WIZARD_STEPS.filter(function (step) {
                return step.id !== "finish";
            }).map(function (step) {
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(step.label) + "</strong><p>" + escapeHtml(step.subtitle) + "</p></div><div>" + badge(stepReady[step.id] ? "Ready" : "Pending", stepReady[step.id] ? "green" : "amber") + "</div></div>";
            }).join("") + "</div>" + (bootstrapGuide ? ("<div class=\"ayu-soft-divider\"></div><a class=\"ayu-link-card\" href=\"" + escapeHtml(bootstrapGuide.href) + "\"><strong>" + escapeHtml(bootstrapGuide.title) + "</strong><p>" + escapeHtml(bootstrapGuide.description || "") + "</p></a>") : "") + "<div class=\"ayu-inline-actions\">" + button(setupComplete ? "Reopen checklist" : "Mark bootstrap complete", setupComplete ? "setup-reopen" : "setup-complete", setupComplete ? "secondary" : "primary", setupComplete ? "refresh" : "check") + button("Open overview", "setup-open-screen:overview", "ghost", "home") + button("Open guides", "setup-open-screen:guides", "secondary", "book") + "</div>";
        }

        var stepActions = (activeStepIndex > 0 ? button("Previous step", "setup-prev", "secondary", "refresh", "sm") : "") + (activeStepIndex < SETUP_WIZARD_STEPS.length - 1 ? button("Next step", "setup-next", "primary", "bolt", "sm") : "");

        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Setup & Boot</h1><p>Walk the first-run path on one screen: harden the local admin baseline, pick the runtime, load models, choose remote fallback paths, and finish with a review step that works on mobile.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh setup", "setup-refresh", "secondary", "refresh") + (bootstrapGuide ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost\" href=\"" + escapeHtml(bootstrapGuide.href) + "\">" + icon("book") + "<span>Bootstrap guide</span></a>" : "") + "</div></div>" + renderSetupGuidedMap() + "<div id=\"ayu-setup-progress\" class=\"ayu-scroll-target\">" + panel("Bootstrap progress", "Select a step to work in sequence, or move with Previous and Next without leaving the page.", progressMarkup, stepActions) + "</div><div id=\"ayu-setup-current\" class=\"ayu-scroll-target\">" + panel(currentStep.label, currentStep.subtitle, currentStepBody, stepActions) + "</div></div>";
    }

    function renderAiScreen() {
        var webSearchOn = Boolean(getByPath(state.forms, "aiAgent.internet_search_enabled", true));
        var webSearchMarkup = checkbox("aiAgent.internet_search_enabled", "Let AutoYou search the web", "Turn this on before asking AutoYou for live web results. Turn it off for offline-only answers.")
            + "<div class=\"ayu-note ayu-note-" + (webSearchOn ? "green" : "amber") + "\"><strong>" + escapeHtml(webSearchOn ? "Web search is allowed." : "Web search is off.") + "</strong><p style=\"margin:6px 0 0;\">" + escapeHtml(webSearchOn ? "AutoYou may use the installed search helper when a prompt needs current internet results." : "AutoYou will answer from local model knowledge, saved memory, and installed tools only.") + "</p></div>";
        var storeClientNames = Boolean(getByPath(state.forms, "clientIdentity.store_client_names_in_history", false));
        var clientNameMarkup = checkbox(
            "clientIdentity.store_client_names_in_history",
            "Store client names in chat history",
            "Off by default. When off - or in Incognito - names are only visible while the client is connected."
        ) + "<div class=\"ayu-note ayu-note-" + (storeClientNames ? "green" : "amber") + "\"><strong>" + escapeHtml(storeClientNames ? "Client names can be saved with chat history." : "Client names are live-only.") + "</strong><p style=\"margin:6px 0 0;\">Incognito and message-storage-off modes always keep client names out of history.</p></div>";
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>AI & Models</h1><p>Choose the AI path that powers AutoYou on this machine, then manage local models separately from provider selection so the screen only shows the settings that matter.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh AI data", "ai-refresh", "secondary", "refresh") + button("Open Agent Studio", "nav:agents", "ghost", "agents") + button("Open Permissions", "nav:permissions", "ghost", "shield", "sm") + "</div></div><div class=\"ayu-grid-2\">" + panel("AI provider", "Pick the local or cloud AI path first. Secret fields stay unchanged unless you enter new values.", renderAiProviderSettingsBody()) + panel("AutoYou AI", "Controls for AutoYou's own agent host.", checkbox("aiAgent.enabled", "AutoYou AI enabled") + checkbox("aiAgent.auto_start", "Auto-start AutoYou AI on server boot") + webSearchMarkup + field("AutoYou AI port", input("aiAgent.port", { type: "number" })) + "<div class=\"ayu-inline-actions\">" + button("Save AI settings", "save-ai-agent", "primary", "save") + button("Start", "service:ai:start", "green", "play", "sm") + button("Stop", "service:ai:stop", "secondary", "stop", "sm") + button("Restart", "service:ai:restart", "ghost", "refresh", "sm") + button(webSearchOn ? "Turn web search off" : "Turn web search on", "ai-toggle-internet", "secondary", "bolt", "sm") + "</div>") + "</div><div class=\"ayu-grid-2\">" + panel("Memory & history", "Local conversation storage, identity history and the memory backend.", clientNameMarkup + field("Memory backend", select("aiAgent.memory_backend", [{ value: "legacy", label: "AutoYou SQLite" }, { value: "cognee", label: "Cognee self-hosted" }]), "AutoYou SQLite keeps long-term chat and event memory. Cognee adds graph/vector memory when installed.") + "<div class=\"ayu-inline-actions\">" + button("Save memory settings", "save-ai-agent", "primary", "save") + "</div>") + panel("Model behavior", "Tune AutoYou AI rather than the model catalog.", renderModelBehaviorBody()) + panel("Manage Models", "Browse the local Ollama library, search catalogs, and keep downloads visible in one place.", renderManageModelsBody()) + "</div></div>";
    }

    function isMainAdminAgentName(name) {
        return name === "admin_agent" || name === "autoyou_admin_agent";
    }

    function defaultStudioAgentName(overview) {
        var list = Array.isArray(overview) ? overview : [];
        var admin = list.find(function (item) { return item && isMainAdminAgentName(item.agent_name); });
        if (admin) {
            return admin.agent_name;
        }
        var installed = list.find(function (item) { return item && item.installed; });
        if (installed) {
            return installed.agent_name;
        }
        return list.length ? list[0].agent_name : "";
    }

    function renderAgentStudioPicker(agentOverview, agentDetails) {
        var list = Array.isArray(agentOverview) ? agentOverview : [];
        if (!list.length) {
            return "";
        }
        var options = list.map(function (agent) {
            var isAdmin = isMainAdminAgentName(agent.agent_name);
            var active = agent.agent_name === state.selectedAgentName;
            var detail = getByPath(agentDetails, agent.agent_name, {});
            var installed = getByPath(detail, "installed", agent.installed);
            var blocked = getByPath(detail, "state_tone", agent.state_tone) === "blocked" || Boolean(getByPath(detail, "runtime_blocked", getByPath(agent, "runtime_blocked", false)));
            var stateKey = isAdmin ? "main" : (blocked ? "blocked" : (installed ? "installed" : "available"));
            var stateBadge = isAdmin ? "Main" : (blocked ? "Blocked" : (installed ? "Installed" : "Available"));
            return "<button type=\"button\" class=\"ayu-studio-pick ayu-studio-pick-" + stateKey + (active ? " active" : "") + "\" data-action=\"select-agent:" + escapeHtml(agent.agent_name) + "\" aria-pressed=\"" + (active ? "true" : "false") + "\"><span class=\"ayu-studio-pick-name\">" + escapeHtml(agent.display_name || agent.agent_name) + "</span><span class=\"ayu-studio-pick-tag\">" + escapeHtml(stateBadge) + "</span></button>";
        }).join("");
        return "<div class=\"ayu-studio-picker\"><div class=\"ayu-field-label\">Studio agent</div><div class=\"ayu-studio-pick-list\">" + options + "</div><div class=\"ayu-field-hint\">Pick the agent to manage below. The AutoYou main agent is marked <strong>Main</strong>; sub-agents can be installed or uninstalled.</div></div>";
    }

    function renderDesktopAssetSetupPanel() {
        var catalog = state.desktopAssets.payload || {};
        var agents = Array.isArray(catalog.agents) ? catalog.agents : [];
        if (state.desktopAssets.loading && !catalog.agents) {
            return panel("Desktop app control assets", "Prepare user-local control packs for the desktop apps you run on this computer.", "<div class=\"ayu-empty\">Loading desktop agent setup...</div>");
        }
        if (state.desktopAssets.error) {
            return panel("Desktop app control assets", "Prepare user-local control packs for the desktop apps you run on this computer.", "<div class=\"ayu-note ayu-note-red\"><strong>Desktop asset setup could not load.</strong><p>" + escapeHtml(state.desktopAssets.error) + "</p><div class=\"ayu-inline-actions\">" + button("Retry", "desktop-assets-refresh", "secondary", "refresh", "sm") + "</div></div>");
        }
        if (!agents.length) {
            return panel("Desktop app control assets", "Prepare user-local control packs for the desktop apps you run on this computer.", "<div class=\"ayu-empty\">This AutoYou build does not include any desktop agent templates.</div>");
        }
        var currentName = state.desktopAssets.selectedAgent || getByPath(state.forms, "desktopAssets.agent_name", agents[0].agent_name);
        var selected = activateDesktopAssetAgent(currentName) || agents[0];
        var platform = String(getByPath(state.forms, "desktopAssets.platform", catalog.platform || "windows"));
        var packRows = (selected.asset_packs || []).map(function (pack) {
            var version = pack.app_version
                ? "app " + String(pack.app_version)
                : (pack.app_version_min || pack.app_version_max
                    ? String(pack.app_version_min || "any") + " to " + String(pack.app_version_max || "any")
                    : "any app version");
            var scale = pack.display_scale === "any" || pack.display_scale == null ? "any scale" : String(pack.display_scale) + "x";
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(pack.asset_pack_id) + "</strong><p>" + escapeHtml([pack.platform || "any platform", version, pack.theme || "any theme", scale].join(" | ")) + "</p><small>" + escapeHtml(String(pack.target_count || 0)) + " calibrated targets</small></div><div class=\"ayu-inline-actions\">" + button("Remove", "desktop-pack-remove", "danger", "trash", "sm", "data-agent=\"" + escapeHtml(selected.agent_name) + "\" data-storage-id=\"" + escapeHtml(pack.storage_id) + "\"") + "</div></div>";
        }).join("");
        if (!packRows) {
            packRows = "<div class=\"ayu-empty\">No user-local pack is installed for this desktop agent yet.</div>";
        }
        var fileInput = "<input type=\"file\" accept=\".zip,application/zip\" data-role=\"desktop-pack-input\" style=\"display:none\" aria-label=\"Select desktop asset ZIP\">";
        var preferences = field("Default appearance", input("desktopAssets.theme", { placeholder: "auto, any, light, dark, high_contrast, custom:name" }), "Use a built-in theme name or custom:<name>. Auto follows this computer's appearance.")
            + field("Default display scale", input("desktopAssets.display_scale", { placeholder: "auto, any, or 1.0 to 4.0" }), "Scale is a multiplier such as 1.0 or 1.5. Auto reads this computer's display scaling where available.");
        var promptFields = field("Desktop agent", select("desktopAssets.agent_name", agents.map(function (agent) { return { value: agent.agent_name, label: agent.title || agent.agent_name }; })))
            + field("Target platform", select("desktopAssets.platform", [{ value: "windows", label: "Windows" }, { value: "macos", label: "macOS" }, { value: "linux", label: "Linux" }]))
            + field("Installed app version", input("desktopAssets.app_version", { placeholder: "Leave blank to have your assistant inspect it" }), "The assistant can identify the installed version if you leave this blank.");
        var body = "<div class=\"ayu-note ayu-note-blue\"><strong>Use your own coding assistant to prepare a local pack.</strong><p>AutoYou gives you a prompt to copy into your existing Claude, ChatGPT, Codex, or Antigravity workspace. It does not contact those services. Import the resulting ZIP here. Generated manifests and cropped control images stay in this computer's private AutoYou data folder and are excluded from source and compiled release bundles.</p></div>"
            + "<div class=\"ayu-grid-2\">" + promptFields + "</div><div class=\"ayu-grid-2\">" + preferences + "</div>"
            + "<div class=\"ayu-inline-actions\">" + button("Save preferences", "desktop-asset-save-preferences", "secondary", "save", "sm") + button("Prepare setup prompt", "desktop-asset-generate-prompt", "primary", "copy", "sm") + button("Import ZIP", "desktop-pack-select", "ghost", "file", "sm") + button("Refresh packs", "desktop-assets-refresh", "ghost", "refresh", "sm") + fileInput + "</div>"
            + "<div class=\"ayu-field-hint\">Only use a blank or synthetic app state. Keep chat text, account details, full-screen captures, and other personal content out of the ZIP. A local pack may still be subject to the desktop app's terms and rights in its interface.</div>"
            + "<div class=\"ayu-soft-divider\"></div><div class=\"ayu-list ayu-agent-grid\">" + packRows + "</div>";
        return panel("Desktop app control assets", "Prepare user-local control packs for the desktop apps you run on this computer.", body);
    }

    // Built-in agents are listed by name so a new agent never lands in the
    // wrong group because of a word in its package name. Agents added later
    // (workspace drafts, private agents) fall back to keywords in their name and
    // description.
    var AGENT_CATEGORIES = [
        ["everyday", "Everyday", ["notes_agent", "tasks_agent", "reminders_agent", "memory_agent", "diary_agent", "profile_agent", "page_agent", "files_agent", "backup_agent", "location_agent", "organizer_agent"], /note|task|remind|notif|memor|persona|calendar|file|backup|location|feed|bookmark|organiz/],
        ["assistant", "Assistant & control", ["assistant_agent", "remote_desktop_agent", "client_browser_control_agent"], /assistant|wake word|hands-free|remote desktop|screen shar|mouse|keyboard|window/],
        ["media", "Media & games", ["music_agent", "media_agent", "media_generation_agent", "voice_training_agent", "games_agent"], /audio|music|video|media|image|voice|tv_|game|play/],
        ["learning", "Learning", ["education_agent"], /educat|learn|lesson|study|tutor|course/],
        ["web", "Web & publishing", ["internet_agent", "browser_agent", "proxy_agent", "hosting_agent"], /internet|web search|browser|scrap|proxy|hosting|publish/],
        ["ai", "AI models & training", ["model_picker_agent", "hermes_agent", "openclaw_agent", "fine_tuning_agent", "data_collector_agent"], /model|gateway|fine.?tun|dataset|training|llm/],
        ["development", "Development", ["coding_agent", "pi_agent", "cli_agent", "claude_cli_agent", "codex_desktop_agent", "claude_desktop_agent", "antigravity_agent", "agent_builder_agent", "app_builder_agent", "website_agent", "skills_agent", "build_prompt_agent", "prompts_agent"], /cod(e|ing)|cli|terminal|builder|scaffold|skill|prompt|developer|repo/],
        ["system", "System & security", ["admin_agent", "win_security_agent", "mac_security_agent"], /admin|security|firewall|server/],
        ["support", "Support & credits", ["donation_agent", "earnings_agent", "ads_watching_agent"], /donat|earning|credit|payout|advert/]
    ];

    function agentCategoryOf(agent) {
        var name = String(agent.agent_name || "");
        var listed = AGENT_CATEGORIES.find(function (category) { return category[2].indexOf(name) !== -1; });
        if (listed) return listed[0];
        var text = [name, agent.display_name, agent.description].join(" ").toLowerCase();
        var matched = AGENT_CATEGORIES.find(function (category) { return category[3].test(text); });
        return matched ? matched[0] : "everyday";
    }

    function agentCategoryLabel(agent) {
        var id = agentCategoryOf(agent);
        var category = AGENT_CATEGORIES.find(function (item) { return item[0] === id; });
        return category ? category[1] : "";
    }

    function agentMatchesFilter(agent) {
        var query = String(state.agentQuery || "").trim().toLowerCase();
        return (state.agentCategory === "all" || agentCategoryOf(agent) === state.agentCategory) && (!query || [agent.agent_name, agent.display_name, agent.description, agentCategoryLabel(agent)].join(" ").toLowerCase().indexOf(query) !== -1);
    }

    function renderAgentLibraryToolbar(agents) {
        // Hide empty groups, but keep the selected one so it can be turned off.
        var categories = [["all", "All agents"]].concat(AGENT_CATEGORIES.map(function (category) { return [category[0], category[1]]; })).filter(function (category) {
            return category[0] === "all" || category[0] === state.agentCategory || agents.some(function (agent) { return agentCategoryOf(agent) === category[0]; });
        });
        return "<div class=\"ayu-agent-toolbar\"><label class=\"ayu-agent-search\">" + icon("search") + "<span class=\"ayu-sr-only\">Search agents by name or use</span><input type=\"search\" data-virtual-bind=\"agentQuery\" value=\"" + escapeHtml(state.agentQuery) + "\" placeholder=\"Find an agent by name or what you want to do\"></label><div class=\"ayu-filter-chips\" aria-label=\"Agent categories\">" + categories.map(function (category) {
            var count = agents.filter(function (agent) { return category[0] === "all" || agentCategoryOf(agent) === category[0]; }).length;
            return "<button type=\"button\" data-action=\"agent-category:" + category[0] + "\" class=\"ayu-filter-chip" + (state.agentCategory === category[0] ? " active" : "") + "\" aria-pressed=\"" + String(state.agentCategory === category[0]) + "\">" + category[1] + "<span>" + count + "</span></button>";
        }).join("") + "</div><p class=\"ayu-hint\">" + agents.filter(agentMatchesFilter).length + " of " + agents.length + " agents match. Installation and website access are separate choices.</p></div>";
    }

    function renderAgentScreen() {
        var payload = getByPath(state.bootstrap, "agents", {});
        var listingPayload = state.agentWorkbench.payload || payload;
        var agentOverview = getByPath(payload, "agent_overview", []);
        var agentDetails = getByPath(payload, "agent_details", {});
        var installedAgents = agentOverview.filter(function (item) { return item.installed && agentMatchesFilter(item); });
        var availableAgents = agentOverview.filter(function (item) { return !item.installed && agentMatchesFilter(item); });
        var selectedSummary = state.selectedAgentName ? agentDetails[state.selectedAgentName] : null;
        var selectedDetail = state.selectedAgentName && getByPath(state.agentWorkbench.detail, "agent_name", "") === state.selectedAgentName ? state.agentWorkbench.detail : selectedSummary;
        var instructionPayload = state.instructions.payload;
        var sections = Array.isArray(getByPath(instructionPayload, "sections", [])) ? getByPath(instructionPayload, "sections", []) : [];
        var selectedVariable = state.instructions.selectedVariable || (sections.length ? sections[0].variable : "");
        var activeSection = sections.find(function (section) { return section.variable === selectedVariable; }) || sections[0];
        var sectionEditor = activeSection ? "<div class=\"ayu-grid-2\"><div class=\"ayu-list\">" + sections.map(function (section) {
            return "<button type=\"button\" class=\"ayu-tab" + (section.variable === selectedVariable ? " active" : "") + "\" data-action=\"instructions-section:" + escapeHtml(section.variable) + "\">" + escapeHtml(section.label) + "</button>";
        }).join("") + "</div><div>" + field(activeSection.label, textarea("agentWorkbench.section_" + activeSection.variable, { rows: 11 }), activeSection.description || "") + "<div class=\"ayu-inline-actions\">" + button("Save section builder", "instructions-save-sections", "primary", "save") + button("Reload prompt", "instructions-reload", "secondary", "refresh") + button("Revert to fallback", "instructions-revert", "danger", "trash") + "</div></div></div>" : "<div class=\"ayu-empty\">Prompt sections are unavailable. Switch to raw prompt mode.</div>";
        var rawEditor = field("Raw AGENT_INSTRUCTION", textarea("agentWorkbench.raw_instructions", { rows: 12, extraClass: "ayu-mono" }), getByPath(instructionPayload, "read_only_notice", "Edit the live root prompt directly.")) + "<div class=\"ayu-inline-actions\">" + button("Save raw prompt", "instructions-save-raw", "primary", "save") + button("Reload", "instructions-reload", "secondary", "refresh") + button("Revert to fallback", "instructions-revert", "danger", "trash") + button("Start runtime", "service:ai:start", "green", "play", "sm") + button("Stop runtime", "service:ai:stop", "secondary", "stop", "sm") + button("Restart runtime", "service:ai:restart", "ghost", "refresh", "sm") + "</div>";
        var builderSuite = getByPath(listingPayload, "builder_suite", {});
        var builderSuiteInstalled = Boolean(getByPath(builderSuite, "installed", false));
        var builderSuiteModel = getByPath(builderSuite, "recommended_ollama_model", "qwen3.8:27b");
        var builderSuiteNote = "<div class=\"ayu-note\">" + escapeHtml(builderSuiteInstalled ? "Agent Builder, Coding Agent, and Website Builder are installed. Recommended local Ollama model for this workflow: " + builderSuiteModel + "." : "Agent Builder, Coding Agent, and Website Builder can be installed together. Recommended local Ollama model for this workflow: " + builderSuiteModel + ".") + "</div>";
        var builderSuiteAction = builderSuiteInstalled
            ? button("Builder suite installed", "agent-install-builder-suite", "green", "check", "sm", "disabled aria-disabled=\"true\"")
            : button("Install builder suite", "agent-install-builder-suite", "primary", "plus", "sm");

        var selectedHasWebsite = Boolean(selectedDetail && (getByPath(selectedDetail, "has_frontend", false) || getByPath(selectedDetail, "frontend", null) || getByPath(selectedDetail, "frontend_manifest", null)));
        var selectedBadges = selectedDetail ? [
            badge(getByPath(selectedDetail, "installed", false) ? "Installed" : (getByPath(selectedDetail, "draft_only", false) ? "Draft only" : "Available"), getByPath(selectedDetail, "installed", false) ? "green" : (getByPath(selectedDetail, "draft_only", false) ? "amber" : "blue")),
            badge(getByPath(selectedDetail, "builtin_agent", false) ? "Built-in" : "Workspace", getByPath(selectedDetail, "builtin_agent", false) ? "purple" : "gray"),
            badge(getByPath(selectedDetail, "draft_exists", false) ? "Draft ready" : "No draft", getByPath(selectedDetail, "draft_exists", false) ? "amber" : "gray"),
            (selectedHasWebsite
                ? badge(getByPath(selectedDetail, "frontend_control.enabled", false) ? "Website enabled" : "Website disabled", getByPath(selectedDetail, "frontend_control.enabled", false) ? "blue" : "gray")
                : badge("No website", "gray"))
        ].join("") : "";
        var selectedMeta = selectedDetail ? renderStatusRows([
            { label: "Runtime name", value: getByPath(selectedDetail, "runtime_agent_name", getByPath(selectedDetail, "agent_name", state.selectedAgentName)), mono: true },
            { label: "Live source", value: getByPath(selectedDetail, "live_source.source_kind", getByPath(selectedDetail, "live_exists", false) ? "available" : "not published yet") },
            { label: "Workspace root", value: getByPath(listingPayload, "workspace_agents_root", ""), mono: true },
            { label: "Draft root", value: getByPath(listingPayload, "workspace_drafts_root", ""), mono: true },
            { label: "Runtime policy", value: getByPath(selectedDetail, "runtime_block_reason", getByPath(listingPayload, "runtime_policy_note", "Workspace drafts stay isolated until you publish them.")) }
        ]) : "<div class=\"ayu-empty\">Select an agent to open its dedicated builder, coding, and frontend workbenches.</div>";
        var selectedActions = [];
        if (selectedDetail) {
            if (getByPath(selectedDetail, "can_install", false)) {
                selectedActions.push(button("Install live agent", "agent-install:" + escapeHtml(selectedDetail.agent_name), "primary", "plus", "sm"));
            } else if (getByPath(selectedDetail, "can_uninstall", false)) {
                selectedActions.push(button("Uninstall live agent", "agent-uninstall:" + escapeHtml(selectedDetail.agent_name), "danger", "trash", "sm"));
            }
            if (getByPath(selectedDetail, "frontend_control", null)) {
                selectedActions.push(button(getByPath(selectedDetail, "frontend_control.enabled", false) ? "Disable website" : "Enable website", "agent-frontend:" + escapeHtml(selectedDetail.agent_name), "secondary", "bolt", "sm", getByPath(selectedDetail, "runtime_blocked", false) ? "disabled" : ""));
            } else if (!selectedHasWebsite) {
                selectedActions.push(button("No website", "agent-frontend-none", "inert", "bolt", "sm", "disabled aria-disabled=\"true\" title=\"This agent does not ship a website. Use the Agent Website tab to scaffold one.\""));
            }
            if (agentFrontendLaunchUrl(selectedDetail) && !getByPath(selectedDetail, "runtime_blocked", false)) {
                selectedActions.push("<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(agentFrontendLaunchUrl(selectedDetail)) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open website</span></a>");
            }
            if (agentFrontendCopyPath(selectedDetail)) {
                selectedActions.push(button("Copy path", "agent-workbench-copy-path", "ghost", "copy", "sm"));
            }
            selectedActions.push(button("Reload detail", "agent-workbench-reload", "secondary", "refresh", "sm"));
            selectedActions.push(button("Restart AutoYou AI", "service:ai:restart", "ghost", "bolt", "sm"));
        }
        var workbenchTabs = selectedDetail ? "<div class=\"ayu-tabs\">" + [
            { id: "builder", label: "Build \u0026 Publish" },
            { id: "coding", label: "Agent Instructions" },
            { id: "frontend", label: "Agent Website" }
        ].map(function (tab) {
            return "<button type=\"button\" class=\"ayu-tab" + (state.agentWorkbench.activeTab === tab.id ? " active" : "") + "\" data-action=\"agent-workbench-tab:" + escapeHtml(tab.id) + "\">" + escapeHtml(tab.label) + "</button>";
        }).join("") + "</div>" : "";
        var workbenchBody = !state.selectedAgentName
            ? "<div class=\"ayu-empty\">Pick an agent from the <strong>Studio agent</strong> selector above to open its build, instructions, and website workbenches.</div>"
            : (state.agentWorkbench.loading && !selectedDetail
                ? "<div class=\"ayu-empty\">Loading agent studio detail...</div>"
                : (selectedDetail
                    ? ("<div class=\"ayu-grid-2\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(getByPath(selectedDetail, "display_name", getByPath(selectedDetail, "agent_name", state.selectedAgentName))) + "</strong><p>" + escapeHtml(getByPath(selectedDetail, "description", "No description available.")) + "</p><div class=\"ayu-inline-actions\">" + selectedBadges + "</div></div><div>" + selectedMeta + "</div></div>" + (selectedActions.length ? "<div class=\"ayu-inline-actions\">" + selectedActions.join("") + "</div>" : "") + workbenchTabs + (state.agentWorkbench.activeTab === "coding" ? renderAgentCodingWorkbenchPane(selectedDetail) : (state.agentWorkbench.activeTab === "frontend" ? renderAgentFrontendWorkbenchPane(selectedDetail) : renderAgentBuilderWorkbenchPane(selectedDetail, listingPayload))))
                    : "<div class=\"ayu-empty\">The selected agent detail could not be loaded. Refresh the workbench and try again.</div>"));
        var studioPickerMarkup = renderAgentStudioPicker(agentOverview, agentDetails);
        var selectedMarkup = "<div id=\"ayu-agent-studio-anchor\" class=\"ayu-scroll-target\">" + panel("Agent Studio", "Pick the agent to manage, then build its lifecycle, edit instructions, and configure its website. Defaults to the AutoYou main agent.", studioPickerMarkup + workbenchBody) + "</div>";

        var installedMarkup = installedAgents.length ? "<div class=\"ayu-list ayu-agent-grid\">" + installedAgents.map(function (agent) {
            var control = getByPath(agentDetails, agent.agent_name + ".frontend_control", {});
            var agentDetail = getByPath(agentDetails, agent.agent_name, {});
            var frontendPath = agentFrontendLaunchUrl(agentDetail) || getByPath(agentDetail, "frontend_path", getByPath(control, "browser_path", ""));
            var hasWebsite = Boolean(getByPath(agent, "has_frontend", false) || getByPath(agentDetail, "has_frontend", false) || frontendPath);
            var websiteActions = hasWebsite
                ? button((control && control.enabled) ? "Disable website" : "Enable website", "agent-frontend:" + escapeHtml(agent.agent_name), "secondary", "bolt", "sm") + (frontendPath ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(frontendPath) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open website</span></a>" : "")
                : button("No website", "agent-frontend-none", "inert", "bolt", "sm", "disabled aria-disabled=\"true\" title=\"This agent does not ship a website.\"");
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(agent.display_name) + "</strong><p>" + escapeHtml(agent.description || "") + "</p><small class=\"ayu-code\">" + escapeHtml(agent.agent_name) + "</small><div class=\"ayu-inline-actions\">" + agentStatusBadges(agent) + "</div></div><div class=\"ayu-inline-actions\">" + button("Open studio", "select-agent:" + escapeHtml(agent.agent_name), "secondary", "info", "sm") + button("Uninstall", "agent-uninstall:" + escapeHtml(agent.agent_name), "danger", "trash", "sm") + websiteActions + "</div></div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">No installed agents match these filters.</div>";

        var availableMarkup = availableAgents.length ? "<div class=\"ayu-list ayu-agent-grid\">" + availableAgents.map(function (agent) {
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(agent.display_name) + "</strong><p>" + escapeHtml(agent.description || "") + "</p><small class=\"ayu-code\">" + escapeHtml(agent.agent_name) + "</small><div class=\"ayu-inline-actions\">" + agentStatusBadges(agent) + "</div></div><div class=\"ayu-inline-actions\">" + button("Install", "agent-install:" + escapeHtml(agent.agent_name), "primary", "plus", "sm", getByPath(agent, "runtime_blocked", false) ? "disabled" : "") + button("Open studio", "select-agent:" + escapeHtml(agent.agent_name), "secondary", "info", "sm") + "</div></div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">No available agents match these filters.</div>";

        var scaffoldMarkup = "<div class=\"ayu-grid-2\">" + field("Agent name", input("agentWorkbench.name", { placeholder: "my_custom_agent" })) + field("Description", input("agentWorkbench.description", { placeholder: "A short description of what this agent does." })) + field("First tool name", input("agentWorkbench.tool_name", { placeholder: "handle_request" })) + field("Tool description", input("agentWorkbench.tool_description", { placeholder: "Handle the agent-specific request." })) + "</div><div class=\"ayu-note\">This creates a new agent draft on disk. Once created, open it in Agent Studio below to edit instructions, configure its website, and publish when ready.</div><div class=\"ayu-inline-actions\">" + button("Create agent draft", "agent-scaffold", "primary", "plus") + "</div>";

        var promptMarkup = renderAgentPromptRuntimeControl(instructionPayload) + "<div class=\"ayu-tabs\"><button type=\"button\" class=\"ayu-tab" + (state.instructions.mode === "sections" ? " active" : "") + "\" data-action=\"instructions-mode:sections\">Section builder</button><button type=\"button\" class=\"ayu-tab" + (state.instructions.mode === "raw" ? " active" : "") + "\" data-action=\"instructions-mode:raw\">Raw prompt</button></div>" + (state.instructions.loading ? "<div class=\"ayu-empty\">Loading prompt instructions...</div>" : (state.instructions.mode === "sections" ? sectionEditor : rawEditor));

        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Agents</h1><p>Find agents by what you want to do. Manage instructions, development tools and desktop apps in their own sections.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh agents", "refresh-bootstrap", "secondary", "refresh") + ((state.sections.agents === "build") ? builderSuiteAction : "") + button("Reload selected studio", "agent-workbench-reload", "ghost", "refresh") + button("Restart AutoYou AI", "service:ai:restart", "ghost", "bolt") + "</div></div>" + ((state.sections.agents === "build" || state.sections.agents === "studio") ? renderAgentRuntimeBanner(listingPayload) : "") + ((state.sections.agents === "build") ? builderSuiteNote : "") + renderAgentRestartNotice() + panel("System Prompt - Main Agent", "The AutoYou main agent's root prompt. It governs the assistant's overall personality and behavior and sits above every installed sub-agent. Use section-builder mode for guided editing, or raw mode for direct control.", promptMarkup) + panel("Installed agents", "Sub-agents currently loaded into AutoYou AI. Open one in Agent Studio or toggle its website.", installedMarkup) + panel("Available to install", "Sub-agents and drafts ready to be installed.", availableMarkup) + "<div class=\"ayu-grid-2\">" + panel("Create New Agent", "Set up a new agent draft that you can then open in Agent Studio to customise.", scaffoldMarkup) + "<div></div></div>" + selectedMarkup + renderDesktopAssetSetupPanel() + "</div>";
    }

    function agentAppsUrl() {
        return browserPageRouteUrl("/websites");
    }

    function agentAppTile(route) {
        var app = route.app || {};
        var colors = Array.isArray(app.colors) ? app.colors : [];
        var safe = function (value, fallback) {
            return /^#[0-9a-f]{3,8}$/i.test(String(value || "")) ? String(value) : fallback;
        };
        var title = String(route.title || route.agent_name || "App");
        var tip = route.description ? title + " - " + route.description : title;
        return "<span class=\"ayu-app-chip\" title=\"" + valueAttr(tip) + "\"><span class=\"ayu-app-icon\" style=\"background:linear-gradient(150deg," + safe(colors[0], "#8e9bff") + "," + safe(colors[1], "#6a3df0") + ")\">" + escapeHtml(title.charAt(0).toUpperCase()) + "</span><span class=\"ayu-app-name\">" + escapeHtml(title) + "</span></span>";
    }

    function renderAgentAppsPanel(routes) {
        var apps = (Array.isArray(routes) ? routes : []).filter(function (route) {
            return String(route.agent_name || "");
        });
        var browser = getByPath(state.bootstrap, "status.browser", {});
        var isHome = String(getByPath(browser, "default_website.agent_name", "agent_websites") || "agent_websites") === "agent_websites";
        var strip = apps.length
            ? "<div class=\"ayu-apps-strip\">" + apps.map(agentAppTile).join("") + "</div>"
            : "<div class=\"ayu-empty\">No website apps are ready yet. Turn one on in Agents and it appears here and on every connected device.</div>";
        var url = agentAppsUrl();
        var actions = "<div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-primary ayu-btn-sm\" href=\"" + escapeHtml(url) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open Agent Apps</span></a>"
            + button("Copy link", "apps-copy-link", "ghost", "copy", "sm")
            + (isHome ? badge("Home page for connected browsers", "green") : button("Use as home page", "set-default-website:agent_websites", "secondary", "bolt", "sm"))
            + "</div>";
        var note = "<div class=\"ayu-note ayu-note-blue\">Phones, desktops and browsers on your home network open this as an app store. Touch or hover to read about an app, hold and drag to rearrange, pinch to resize. Each person's layout is saved in their own browser, so nothing here changes it.</div>";
        return panel("Agent Apps", "Every website app on this computer, as one launcher.", strip + note + actions);
    }

    function renderPageScreen() {
        var routes = browserWebsiteRoutes();
        var websites = getByPath(state.forms, "page.advertisedWebsites", []);
        var bookmarks = getByPath(state.forms, "page.bookmarks", []);
        var tunnelmole = getByPath(state.bootstrap, "status.tunnelmole", {});
        var publicUrl = String(getByPath(tunnelmole, "public_url", "") || "");
        var hostingEnabled = Boolean(getByPath(state.forms, "page.websiteHosting.enabled", false));
        var hostingAgentName = String(getByPath(state.forms, "page.websiteHosting.agent_name", "") || "");
        var hostableRoutes = Array.isArray(routes) ? routes.filter(function (route) {
            return String(route.agent_name || "") && String(route.agent_name || "") !== "admin_agent";
        }) : [];
        var hostingOptions = hostableRoutes.map(function (route) {
            return { value: String(route.agent_name || ""), label: route.title || route.agent_name };
        });
        if (hostingAgentName && !hostingOptions.some(function (item) { return item.value === hostingAgentName; })) {
            hostingOptions.unshift({ value: hostingAgentName, label: prettyLabel(hostingAgentName) });
        }
        var selectedHostingRoute = hostableRoutes.find(function (route) {
            return String(route.agent_name || "") === hostingAgentName;
        }) || {};
        var hostingStatusTone = hostingEnabled && publicUrl ? "green" : (hostingEnabled ? "amber" : "gray");
        var hostingStatusText = hostingEnabled
            ? (publicUrl ? "Public link is on" : "Ready to turn on")
            : "Public website is off";
        var publicLinkMarkup = publicUrl
            ? "<div class=\"ayu-note ayu-note-green ayu-mono\">" + escapeHtml(publicUrl) + "</div>"
            : "<div class=\"ayu-note ayu-note-amber\">No public link is running yet.</div>";
        var hostingMarkup = "<div class=\"ayu-note ayu-note-blue\">Public Proxy gives one steady public link. Visitors see the website you choose here while AutoYou is open.</div>"
            + "<div class=\"ayu-grid-2\">" + field("Website visitors see", hostingOptions.length ? select("page.websiteHosting.agent_name", hostingOptions) : "<div class=\"ayu-empty\">No installed websites are ready yet.</div>", selectedHostingRoute.description || "Choose one of your installed agent websites.")
            + field("Public link", publicLinkMarkup, "Open this link to check what visitors see.") + "</div>"
            + checkbox("page.websiteHosting.enabled", "Show this website on my public link")
            + checkbox("page.websiteHosting.auto_start_on_boot", "Reconnect this link when AutoYou opens", "Works with the Public Proxy plan.")
            + "<div class=\"ayu-inline-actions\">" + badge(hostingStatusText, hostingStatusTone)
            + button("Save choice", "hosting-save", "primary", "save", "sm", hostingOptions.length ? "" : "disabled")
            + button("Turn on public website", "hosting-start", "green", "play", "sm", hostingOptions.length ? "" : "disabled")
            + button("Turn off website", "hosting-disable", "secondary", "stop", "sm")
            + (publicUrl ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(publicUrl) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open public link</span></a>" : "")
            + "</div>";
        var scan = state.pageLocalScan || { running: false, discovered: [], checked: false };
        var scanStatusText = scan.running
            ? "Scanning common dev ports (3000, 5173, 8000, 8080...)..."
            : (scan.checked ? (scan.discovered && scan.discovered.length ? ("Discovered " + scan.discovered.length + " running localhost service" + (scan.discovered.length === 1 ? "" : "s") + ".") : "No active localhost servers detected on common ports.") : "Auto-discover active dev servers built with ChatGPT, Claude, Cursor, or Vite.");
        var scanDiscoveredList = scan.discovered && scan.discovered.length ? "<div class=\"ayu-list\" style=\"margin-top:.75rem\">" + scan.discovered.map(function (item) {
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>Port " + escapeHtml(item.port) + " (" + escapeHtml(item.label) + ")</strong><small>http://127.0.0.1:" + escapeHtml(item.port) + "</small></div><div class=\"ayu-inline-actions\">" + button("Add to shared websites", "page-add-discovered:" + item.port + ":" + item.label, "secondary", "plus", "sm") + "</div></div>";
        }).join("") + "</div>" : "";
        var scanMarkup = "<div class=\"ayu-note ayu-note-blue\"><div style=\"display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem\"><div><strong>Localhost Dev App Discovery (ChatGPT / Claude / Vite / Next.js)</strong><p style=\"margin:.25rem 0 0;font-size:.85rem\">" + escapeHtml(scanStatusText) + "</p></div><div class=\"ayu-inline-actions\">"
            + button(scan.running ? "Scanning..." : "Scan localhost ports", "page-discover-localhost", "primary", "search", "sm", scan.running ? "disabled" : "")
            + button("Preset: Vite (5173)", "page-preset-website:5173:Vite Dev App", "ghost", "plus", "sm")
            + button("Preset: Next.js (3000)", "page-preset-website:3000:Next.js App", "ghost", "plus", "sm")
            + button("Preset: FastAPI (8000)", "page-preset-website:8000:FastAPI Service", "ghost", "plus", "sm")
            + "</div></div>" + scanDiscoveredList + "</div>";

        var siteRows = Array.isArray(websites) && websites.length ? websites.map(function (site, index) {
            return "<div class=\"ayu-panel ayu-panel-inline\"><div class=\"ayu-panel-body\"><div class=\"ayu-grid-2\">" + field("Port", "<input class=\"ayu-input\" data-bind=\"page.advertisedWebsites." + index + ".port\" type=\"number\" value=\"" + valueAttr(site.port || "") + "\">") + field("Label", "<input class=\"ayu-input\" data-bind=\"page.advertisedWebsites." + index + ".label\" value=\"" + valueAttr(site.label || "") + "\">") + field("Description", "<input class=\"ayu-input\" data-bind=\"page.advertisedWebsites." + index + ".description\" value=\"" + valueAttr(site.description || "") + "\">") + field("Forward URL", "<input class=\"ayu-input ayu-mono\" data-bind=\"page.advertisedWebsites." + index + ".target_url\" value=\"" + valueAttr(site.target_url || "") + "\" placeholder=\"Optional explicit localhost target\">") + "</div>" + checkbox("page.advertisedWebsites." + index + ".enabled", "Advertised website enabled") + checkbox("page.advertisedWebsites." + index + ".websocket_enabled", "Allow live app connections for this website") + "<div class=\"ayu-inline-actions\">" + button("Share P2P link", "page-share-website:" + index, "secondary", "external", "sm") + button("Remove", "page-remove-website:" + index, "danger", "trash", "sm") + "</div></div></div>";
        }).join("") : "<div class=\"ayu-empty\">No advertised website yet.</div>";
        var bookmarkRows = Array.isArray(bookmarks) && bookmarks.length ? bookmarks.map(function (bookmark, index) {
            var bookmarkUrl = bookmark.url || "";
            return "<div class=\"ayu-panel ayu-panel-inline\"><div class=\"ayu-panel-body\"><div class=\"ayu-grid-2\">" + field("Title", "<input class=\"ayu-input\" data-bind=\"page.bookmarks." + index + ".title\" value=\"" + valueAttr(bookmark.title || "") + "\">") + field("URL", "<input class=\"ayu-input ayu-mono\" data-bind=\"page.bookmarks." + index + ".url\" value=\"" + valueAttr(bookmarkUrl) + "\">") + field("Description", "<input class=\"ayu-input\" data-bind=\"page.bookmarks." + index + ".description\" value=\"" + valueAttr(bookmark.description || "") + "\">") + field("Bookmark ID", "<div class=\"ayu-note ayu-mono\">" + escapeHtml(bookmark.id || "generated on save") + "</div>") + "</div>" + checkbox("page.bookmarks." + index + ".enabled", "Bookmark enabled") + "<div class=\"ayu-inline-actions\">" + (bookmarkUrl ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(bookmarkUrl) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open</span></a>" : "") + button("Copy URL", "page-copy-bookmark:" + index, "ghost", "copy", "sm") + button("Remove", "page-remove-bookmark:" + index, "danger", "trash", "sm") + "</div></div></div>";
        }).join("") : "<div class=\"ayu-empty\">No bookmarks added yet.</div>";

        var pageSettingsMarkup = "<div class=\"ayu-grid-2\">" + field("Page port", input("page.port", { type: "number" })) + field("Page feed window (days, 0 = entire feed)", input("page.feed_window_days", { type: "number", extraAttrs: "min=\"0\" max=\"3650\" inputmode=\"numeric\"" })) + field("Other shared pages theme", select("page.theme", [{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }])) + field("Primary browser forward port", "<div class=\"ayu-note ayu-note-green\">" + escapeHtml(getByPath(state.bootstrap, "admin.browser_forward_port", "")) + "</div>") + "</div>" + checkbox("page.auto_start", "Auto-start Websites & Browser") + "<div class=\"ayu-inline-actions\">" + button("Save page settings", "save-page", "primary", "save") + button("Start", "service:page:start", "green", "play", "sm") + button("Stop", "service:page:stop", "secondary", "stop", "sm") + button("Restart", "service:page:restart", "ghost", "refresh", "sm") + "</div>";

        var forwardingMarkup = checkbox("page.custom_forward_enabled", "Enable custom forwarding", "When enabled, remote browser traffic prefers the custom port over the Websites & Browser port.")
            + field("Custom forward port", input("page.custom_forward_port", { type: "number" }), "Leave equal to the page port to disable the override.")
            + "<div class=\"ayu-inline-actions\">" + button("Save forwarding", "save-page-access", "primary", "save") + button("Manage permissions", "nav:permissions", "ghost", "shield", "sm") + "</div>";

        var addWebsiteMarkup = "<div class=\"ayu-note ayu-note-blue\">Use advertised websites for explicit same-port localhost mirroring. Normal agent websites stay on the primary browser port under /agent/name/.</div><div class=\"ayu-soft-divider\"></div><div class=\"ayu-grid-2\">" + field("Port", input("page.newWebsite.port", { type: "number", placeholder: "3000" })) + field("Label", input("page.newWebsite.label", { placeholder: "Docs UI" })) + field("Description", input("page.newWebsite.description", { placeholder: "Short description" })) + field("Forward URL", input("page.newWebsite.target_url", { placeholder: "Optional explicit target URL" })) + "</div>" + checkbox("page.newWebsite.enabled", "Add as enabled") + checkbox("page.newWebsite.websocket_enabled", "Allow live app connections for the new site") + "<div class=\"ayu-inline-actions\">" + button("Add & save website", "page-add-website", "secondary", "plus") + button("Save website edits", "save-page", "primary", "save") + "</div>";

        var addBookmarkMarkup = "<div class=\"ayu-soft-divider\"></div><div class=\"ayu-grid-2\">" + field("Title", input("page.newBookmark.title", { placeholder: "My bookmark" })) + field("URL", input("page.newBookmark.url", { placeholder: "https://example.com" })) + field("Description", input("page.newBookmark.description", { placeholder: "Short description" })) + field("Enabled", checkbox("page.newBookmark.enabled", "Add as enabled")) + "</div><div class=\"ayu-inline-actions\">" + button("Add & save bookmark", "page-add-bookmark", "secondary", "plus") + button("Save bookmark edits", "save-page", "primary", "save") + button("Clear bookmarks", "page-clear-bookmarks", "danger", "trash", "sm") + "</div>";

        var routesMarkup = Array.isArray(routes) && routes.length ? "<div class=\"ayu-list\">" + routes.map(function (route) {
            var routeUrl = routeLaunchUrl(route);
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(route.title || route.route_id || route.path || "Route") + "</strong><small class=\"ayu-code\">" + escapeHtml(routeDisplayUrl(route)) + "</small></div><div class=\"ayu-inline-actions\">" + badge(routeBadgeLabel(route), routeBadgeTone(route)) + (route.agent_name ? badge(routeAuthBadgeLabel(route), routeAuthBadgeTone(route)) + routeAuthActionMarkup(route) : "") + (routeUrl ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(routeUrl) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open</span></a>" : "") + "</div></div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">No browser routes were discovered yet.</div>";

        var agentSessionsMarkup = "<div class=\"ayu-note ayu-note-blue\">Shared sign-in applies to eligible agent websites in the same browser. Existing sign-ins in this browser are recognized when you save; another browser activates sharing when it revisits a website where it is already signed in. Agents can opt out individually.</div>"
            + checkbox("page.agentWebsitesSecurity.disable_otp", "Disable OTP on optional agent websites", "Overrides optional per-agent OTP settings. Private websites such as My Content still require sign-in. The Admin UI keeps its separate password protection.")
            + (getByPath(state.forms, "page.agentWebsitesSecurity.disable_otp", false) ? "<div class=\"ayu-note ayu-note-red\"><strong>Security risk</strong><p>Anyone who can reach an optional agent website can access its data and actions without an authenticator code. Use this only on a trusted local network. Private websites and the Admin UI still require sign-in.</p></div>" : "")
            + checkbox("page.agentWebsitesSecurity.require_otp", "Require OTP login on all agent websites by default", "Gates websites that do not have a per-agent override, except those marked to stay open. Ignored while OTP is disabled globally.")
            + checkbox("page.agentWebsitesSecurity.shared_session_enabled", "Allow one OTP sign-in to unlock multiple agent websites", "Reuses eligible website OTP sessions in the same browser. Assigned per-agent authenticators keep their own sign-in.")
            + field("Shared session length (days)", input("page.agentWebsitesSecurity.shared_session_ttl_days", { type: "number" }))
            + "<div class=\"ayu-inline-actions\">" + button("Save", "agent-websites-security-save", "primary", "save", "sm") + button("Sign out of all agent sessions", "agent-sessions-sign-out-all", "danger", "bolt", "sm") + "</div>";

        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Websites & Browser</h1><p>Manage website controls, forwarding, advertised websites, and server-managed browser bookmarks.</p></div><div class=\"ayu-inline-actions\">" + button("Restart Websites & Browser", "service:page:restart", "ghost", "refresh") + button("Manage permissions", "nav:permissions", "secondary", "shield") + "</div></div>" + renderAgentAppsPanel(routes) + "<div class=\"ayu-grid-2\">" + panel("Websites & Browser settings", "Agent Websites follows each device's system appearance; the theme setting applies to other shared pages.", pageSettingsMarkup) + panel("Browser forwarding", "Choose the port used when paired browsers reach local websites.", forwardingMarkup) + "</div>" + panel("Bookmarks", "Add external or local URLs to the same Website Shortcuts list already used by desktop, iOS, and Android clients.", bookmarkRows + addBookmarkMarkup) + panel("Advertised websites", "Add local HTTP services for the AutoYou browser and keep live connection access explicit.", siteRows + addWebsiteMarkup) + panel("Website management", "Choose which agent website opens from your public link.", hostingMarkup) + panel("Agent website sessions", "Control cross-agent session sharing and force everyone signed out of every agent website.", agentSessionsMarkup) + panel("Browser routes", "Path-routed agent websites and explicit same-port routes visible to browser clients. The badge next to each agent shows whether it currently requires an authenticator code.", routesMarkup) + "</div>";
    }

    function formatTimestamp(value) {
        if (!hasValue(value)) {
            return "Unknown";
        }
        var numeric = Number(value);
        if (!isNaN(numeric) && numeric > 0) {
            if (numeric < 1000000000000) {
                numeric *= 1000;
            }
            return new Date(numeric).toLocaleString();
        }
        var parsed = new Date(value);
        if (!isNaN(parsed.getTime())) {
            return parsed.toLocaleString();
        }
        return String(value);
    }

    function formatDurationSeconds(value) {
        var total = Math.max(0, Math.round(Number(value) || 0));
        var hours = Math.floor(total / 3600);
        var minutes = Math.floor((total % 3600) / 60);
        var seconds = total % 60;
        if (hours) {
            return hours + "h " + minutes + "m";
        }
        if (minutes) {
            return minutes + "m " + seconds + "s";
        }
        return seconds + "s";
    }

    function renderJsonNote(payload, tone) {
        return "<pre class=\"ayu-note" + (tone ? " ayu-note-" + escapeHtml(tone) : "") + " ayu-mono\">" + escapeHtml(JSON.stringify(payload || {}, null, 2)) + "</pre>";
    }

    function renderDatachannelSessionList(datachannel) {
        var connections = getByPath(datachannel, "connections", []);
        if (Array.isArray(connections) && connections.length) {
            return "<div class=\"ayu-list\">" + connections.map(function (connection, index) {
                var sessionId = String(getByPath(connection, "session_id", ""));
                var label = String(getByPath(connection, "label", "") || ("Client " + String(index + 1)));
                var lastPing = Number(getByPath(connection, "last_ping_timestamp", 0)) || 0;
                var isSelected = getByPath(state.forms, "liveOps.session_id", "") === sessionId;
                var ownership = String(getByPath(connection, "device_ownership", "") || "");
                var connectedVia = String(getByPath(connection, "connected_via", "") || "");
                var ownershipBadge = ownership ? badge(ownership === "own" ? "Own" : "Shared", ownership === "own" ? "green" : "amber") : "";
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(label) + "</strong><small>" + (connectedVia ? escapeHtml("Via " + connectedVia) + " · " : "") + "Last check-in " + escapeHtml(lastPing ? formatTimestamp(lastPing) : "Not reported") + "</small></div><div class=\"ayu-inline-actions\">" + ownershipBadge + (isSelected ? badge("Selected", "green") : "") + (sessionId ? button("Select client", "live-target-client:" + String(index), isSelected ? "secondary" : "ghost", "bolt", "sm") : "") + "</div></div>";
            }).join("") + "</div>";
        }
        var lastPings = getByPath(datachannel, "last_ping_timestamps", {});
        var sessionIds = Object.keys(lastPings || {});
        if (!sessionIds.length) {
            return "<div class=\"ayu-empty\">No clients are connected right now.</div>";
        }
        return "<div class=\"ayu-list\">" + sessionIds.sort().map(function (sessionId, index) {
            var lastPing = Number(getByPath(lastPings, sessionId, 0)) || 0;
            var isSelected = getByPath(state.forms, "liveOps.session_id", "") === sessionId;
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml("Client " + String(index + 1)) + "</strong><small>Last check-in " + escapeHtml(lastPing ? formatTimestamp(lastPing) : "Not reported") + "</small></div><div class=\"ayu-inline-actions\">" + (isSelected ? badge("Selected", "green") : "") + button("Select client", "live-target-client:" + String(index), isSelected ? "secondary" : "ghost", "bolt", "sm") + "</div></div>";
        }).join("") + "</div>";
    }

    function renderSchedulerQueue(payload) {
        if (!payload) {
            return "<div class=\"ayu-empty\">Notification queue status has not loaded yet.</div>";
        }
        if (payload.success === false) {
            return "<div class=\"ayu-note ayu-note-red\">" + escapeHtml(getByPath(payload, "error", "Queue status is unavailable right now.")) + "</div>";
        }
        var queue = getByPath(payload, "queue", payload || {});
        var pendingCount = Number(getByPath(queue, "pending_count", 0)) || 0;
        var readyCount = Number(getByPath(queue, "ready_count", 0)) || 0;
        var retryingCount = Number(getByPath(queue, "retrying_count", 0)) || 0;
        var waitingCount = Number(getByPath(queue, "waiting_count", 0)) || 0;
        var oldestAgeSeconds = Number(getByPath(queue, "oldest_age_seconds", 0)) || 0;
        var items = getByPath(queue, "items", []);
        var summaryMarkup = renderStatusRows([
            { label: "Pending", value: String(pendingCount), help: pendingCount ? (String(waitingCount) + " waiting for the next delivery window") : "No queued reminder or task notifications." },
            { label: "Ready now", value: String(readyCount), help: readyCount ? "Can deliver on the next scheduler sweep." : "Nothing is ready right now." },
            { label: "Retrying", value: String(retryingCount), help: retryingCount ? "Previous attempts are backing off." : "No retries are backing off." },
            { label: "Oldest item", value: pendingCount ? formatDurationSeconds(oldestAgeSeconds) : "0s", help: getByPath(queue, "max_age_seconds", 0) ? ("Broadcast fallback after " + formatDurationSeconds(getByPath(queue, "max_age_seconds", 0))) : "Broadcast fallback applies when the queue expires." }
        ]);
        if (!pendingCount) {
            return summaryMarkup + "<div class=\"ayu-empty\">Queued reminder and task deliveries will appear here when AutoYou has to wait for a connected client or a saved messaging target.</div>";
        }
        var note = "Showing " + escapeHtml(String(getByPath(queue, "displayed_count", Array.isArray(items) ? items.length : 0))) + " of " + escapeHtml(String(pendingCount)) + " queued notification" + (pendingCount === 1 ? "" : "s") + ".";
        if (getByPath(queue, "next_retry_at_s", 0)) {
            note += " Next retry window opens " + escapeHtml(formatTimestamp(getByPath(queue, "next_retry_at_s", 0))) + ".";
        }
        var itemsMarkup = Array.isArray(items) && items.length ? "<div class=\"ayu-list\">" + items.map(function (item) {
            var tone = getByPath(item, "status", "") === "ready" ? "green" : ((Number(getByPath(item, "attempt_count", 0)) || 0) > 0 ? "amber" : "blue");
            var meta = [];
            if (getByPath(item, "owner_key", "") || getByPath(item, "canonical_user_id", "")) {
                meta.push("Paired client");
            }
            if (getByPath(item, "reply_target_label", "")) {
                meta.push("Primary " + getByPath(item, "reply_target_label", ""));
            }
            meta.push("Attempts " + String(getByPath(item, "attempt_count", 0)));
            meta.push("Age " + formatDurationSeconds(getByPath(item, "age_seconds", 0)));
            if (getByPath(item, "status", "") === "ready") {
                meta.push("Delivery window open");
            } else {
                meta.push("Next " + formatDurationSeconds(getByPath(item, "next_attempt_in_seconds", 0)));
            }
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(getByPath(item, "source_label", getByPath(item, "source", "Scheduler"))) + "</strong><p>" + escapeHtml(getByPath(item, "message_preview", "(missing message)")) + "</p><small>" + escapeHtml(meta.join(" | ")) + "</small>" + (getByPath(item, "last_error", "") ? ("<div class=\"ayu-hint\">Last error: " + escapeHtml(getByPath(item, "last_error", "")) + "</div>") : "") + "</div><div>" + badge(prettyLabel(getByPath(item, "status", "waiting")), tone) + "</div></div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">Queue details are not available right now.</div>";
        return summaryMarkup + "<div class=\"ayu-note\">" + note + "</div>" + itemsMarkup + (getByPath(queue, "has_more", false) ? "<div class=\"ayu-note\">Additional queued notifications are hidden to keep this view compact on mobile.</div>" : "");
    }

    function browserPageServiceBaseUrl() {
        var browser = getByPath(state.bootstrap, "status.browser", {});
        var pageUrl = String(browser.page_service_url || "").trim();
        if (pageUrl) {
            return pageUrl.replace(/\/+$/, "");
        }
        var pagePort = Number(browser.page_service_port || getByPath(state.bootstrap, "config.autoyou_page.port", 0)) || 8067;
        return "http://127.0.0.1:" + pagePort;
    }

    function joinBrowserBaseAndPath(base, path) {
        var normalizedBase = String(base || "").trim().replace(/\/+$/, "");
        var normalizedPath = String(path || "").trim();
        if (!normalizedPath) {
            return normalizedBase;
        }
        if (/^[a-z][a-z0-9+.-]*:/i.test(normalizedPath) || normalizedPath.indexOf("//") === 0) {
            return normalizedPath;
        }
        if (normalizedPath.charAt(0) !== "/") {
            normalizedPath = "/" + normalizedPath;
        }
        return normalizedBase + normalizedPath;
    }

    function browserProxyRootPrefix() {
        var pathname = String(getByPath(window, "location.pathname", "") || "");
        var marker = "/agent/";
        var index = pathname.indexOf(marker);
        return index > 0 ? pathname.slice(0, index) : "";
    }

    function isBrowserAgentProxyPath() {
        return String(getByPath(window, "location.pathname", "") || "").indexOf("/agent/") >= 0;
    }

    function resolveBrowserProxyPath(path) {
        var raw = String(path || "").trim();
        if (!raw || /^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.indexOf("//") === 0 || raw.charAt(0) !== "/") {
            return raw;
        }
        var root = browserProxyRootPrefix();
        if (!root || raw === root || raw.indexOf(root + "/") === 0) {
            return raw;
        }
        return root + raw;
    }

    function browserPageRouteUrl(path) {
        var resolvedPath = resolveBrowserProxyPath(path);
        if (!resolvedPath || /^[a-z][a-z0-9+.-]*:/i.test(resolvedPath) || resolvedPath.indexOf("//") === 0) {
            return resolvedPath;
        }
        if (isBrowserAgentProxyPath()) {
            return resolvedPath;
        }
        return joinBrowserBaseAndPath(browserPageServiceBaseUrl(), resolvedPath);
    }

    function pathProxyRouteUrl(route) {
        var mode = String(getByPath(route, "route_mode", "") || "").toLowerCase();
        if (mode !== "path_proxy") {
            return "";
        }
        var proxyPath = String(route.proxy_path || route.launch_path || route.open_url || route.path || "").trim();
        if (isBrowserAgentProxyPath() && proxyPath && proxyPath !== "/") {
            return browserPageRouteUrl(proxyPath);
        }
        var explicit = String(getByPath(route, "path_proxy_url", "") || "").trim();
        if (explicit) {
            return explicit;
        }
        if (!proxyPath || proxyPath === "/") {
            return "";
        }
        return browserPageRouteUrl(proxyPath);
    }

    function routeLaunchUrl(route) {
        if (!route) {
            return "";
        }
        var localUrl = String(route.local_url || "").trim();
        var path = String(route.path || "").trim();
        var proxyPath = String(route.proxy_path || route.launch_path || "").trim();
        var launchUrl = String(route.open_url || route.launch_url || "").trim();
        var pathProxyUrl = pathProxyRouteUrl(route);
        if (pathProxyUrl) {
            return pathProxyUrl;
        }
        if (isBrowserAgentProxyPath() && proxyPath && proxyPath.indexOf("/agent/") === 0) {
            return browserPageRouteUrl(proxyPath);
        }
        if (asBoolean(route.uses_direct_forward_port, false) && localUrl) {
            return localUrl;
        }
        if (launchUrl && launchUrl !== "/") {
            return launchUrl;
        }
        if (proxyPath && proxyPath !== "/") {
            return proxyPath;
        }
        if (localUrl) {
            return localUrl;
        }
        return path || "";
    }

    function routeDisplayUrl(route) {
        if (!route) {
            return "";
        }
        var pathProxyUrl = pathProxyRouteUrl(route);
        if (pathProxyUrl) {
            return pathProxyUrl;
        }
        return String(route.open_url || route.proxy_path || route.launch_path || route.local_url || route.path || "").trim();
    }

    function browserWebsiteRoutes() {
        var browser = getByPath(state.bootstrap, "status.browser", {});
        var websiteRoutes = getByPath(browser, "agent_website_routes", []);
        if (Array.isArray(websiteRoutes) && websiteRoutes.length) {
            return websiteRoutes;
        }
        var legacyRoutes = getByPath(browser, "browser_port_routes", []);
        return Array.isArray(legacyRoutes) ? legacyRoutes : [];
    }

    function routeBadgeLabel(route) {
        var mode = String(getByPath(route, "route_mode", "") || "").toLowerCase();
        if (mode === "path_proxy") {
            return "PATH_PROXY";
        }
        if (mode === "direct_forward") {
            return "DIRECT_PORT";
        }
        if (mode === "advertised_direct") {
            return "ADVERTISED";
        }
        return String(getByPath(route, "kind", "route") || "route").toUpperCase();
    }

    function routeBadgeTone(route) {
        var mode = String(getByPath(route, "route_mode", "") || "").toLowerCase();
        if (mode === "path_proxy") {
            return "blue";
        }
        if (mode === "direct_forward") {
            return "purple";
        }
        if (mode === "advertised_direct" || route.kind === "advertised") {
            return "amber";
        }
        return "gray";
    }

    function routeAuthBadgeLabel(route) {
        return route.auth_mode === "open" ? "OPEN" : "OTP REQUIRED";
    }

    function routeAuthBadgeTone(route) {
        return route.auth_mode === "open" ? "green" : "amber";
    }

    function routeAuthActionMarkup(route) {
        var name = String(route.agent_name || "");
        if (!name) {
            return "";
        }
        if (route.auth_required) {
            return '<span class="ayu-hint">Private website - sign-in required</span>';
        }
        var isOpen = String(route.auth_mode || "").toLowerCase() === "open";
        var mode = isOpen ? "totp" : "open";
        var label = isOpen ? "Require OTP" : "Allow without OTP";
        var variant = isOpen ? "secondary" : "ghost";
        return button(label, "agent-website-auth:" + name + ":" + mode, variant, "shield", "sm")
            + button("Reset access", "agent-website-auth:" + name + ":default", "ghost", "refresh", "sm", "title=\"Restore this agent's default access rule\"");
    }

    function routeOpenActionMarkup(route) {
        var url = routeLaunchUrl(route);
        return url ? "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(url) + "\" target=\"_blank\" rel=\"noopener noreferrer\" aria-label=\"Open " + escapeHtml(route.title || route.agent_name || "website") + "\">" + icon("external") + "<span>Open</span></a>" : "";
    }

    function renderLiveBrowserRoutes(routes) {
        if (!Array.isArray(routes) || !routes.length) return "<div class=\"ayu-empty\">No browser routes reported yet.</div>";
        return "<p class=\"ayu-route-list-hint\" id=\"ayu-route-list-hint\">All " + routes.length + " routes are listed below. Scroll down to open any website.</p><div class=\"ayu-route-list\" role=\"region\" aria-label=\"All browser routes\" aria-describedby=\"ayu-route-list-hint\" tabindex=\"0\">" + routes.map(function (route) {
            return "<article class=\"ayu-list-row ayu-live-route\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(route.title || route.route_id || "Route") + "</strong><small class=\"ayu-code\">" + escapeHtml(routeDisplayUrl(route)) + "</small></div><div class=\"ayu-inline-actions ayu-live-route-actions\">" + badge(routeBadgeLabel(route), routeBadgeTone(route)) + (route.agent_name ? badge(routeAuthBadgeLabel(route), routeAuthBadgeTone(route)) : "") + routeOpenActionMarkup(route) + "</div></article>";
        }).join("") + "</div>";
    }

    function renderBrowserRoutesPanelBody(routes, browser) {
        var defaultWebsite = getByPath(browser, "default_website", {});
        var currentDefaultName = String(getByPath(defaultWebsite, "agent_name", "agent_websites") || "agent_websites");
        var directoryIsDefault = currentDefaultName === "agent_websites";
        var defaultTitle = getByPath(defaultWebsite, "title", directoryIsDefault ? "Agent Apps" : currentDefaultName) || "Agent Apps";
        var note = "<div class=\"ayu-note ayu-note-blue\">Default website connected browser clients open: <strong>" + escapeHtml(defaultTitle) + "</strong></div>";
        var list = Array.isArray(routes) && routes.length
            ? "<div class=\"ayu-list\">" + routes.map(function (route) {
                var name = String(route.agent_name || "");
                var isDefault = Boolean(route.default) || (name && name === currentDefaultName);
                var actions = badge(routeBadgeLabel(route), routeBadgeTone(route));
                if (name) {
                    actions += badge(routeAuthBadgeLabel(route), routeAuthBadgeTone(route)) + routeAuthActionMarkup(route);
                }
                if (isDefault) {
                    actions += badge("DEFAULT", "green");
                } else if (name) {
                    actions += button("Set default", "set-default-website:" + name, "ghost", "bolt", "sm");
                }
                actions += routeOpenActionMarkup(route);
                return "<div class=\"ayu-list-row ayu-browser-route\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(route.title || route.route_id || "Route") + "</strong><small class=\"ayu-code\">" + escapeHtml(routeDisplayUrl(route)) + "</small></div><div class=\"ayu-inline-actions ayu-route-actions\">" + actions + "</div></div>";
            }).join("") + "</div>"
            : "<div class=\"ayu-empty\">No browser routes reported yet.</div>";
        var directoryAction = "<div class=\"ayu-inline-actions\">" + (directoryIsDefault ? badge("Agent Apps is the home page", "green") : button("Use Agent Apps as home", "set-default-website:agent_websites", "secondary", "bolt", "sm")) + "</div>";
        return note + list + directoryAction;
    }

    function tasksMissionControlUrl(routes) {
        var routeList = Array.isArray(routes) ? routes : [];
        var match = routeList.find(function (route) {
            var routeId = String(route.route_id || route.agent_name || "").toLowerCase();
            var agentName = String(route.agent_name || "").toLowerCase();
            var title = String(route.title || "").toLowerCase();
            var path = String(route.path || route.proxy_path || route.local_url || "").toLowerCase();
            return routeId === "tasks_agent" || routeId === "agent:tasks_agent" || agentName === "tasks_agent" || title.indexOf("tasks mission control") !== -1 || path.indexOf("tasks_agent") !== -1;
        });
        if (!match) {
            return "/agent/tasks_agent/";
        }
        return routeLaunchUrl(match) || "/agent/tasks_agent/";
    }

    function renderLiveSessionSummary(datachannel) {
        var connections = getByPath(datachannel, "connections", []);
        if (Array.isArray(connections) && connections.length) {
            return "<div class=\"ayu-list\">" + connections.slice(0, 4).map(function (connection, index) {
                var label = String(getByPath(connection, "label", "") || ("Client " + String(index + 1)));
                var lastPing = Number(getByPath(connection, "last_ping_timestamp", 0)) || 0;
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(label) + "</strong><small>Last check-in " + escapeHtml(lastPing ? formatTimestamp(lastPing) : "Not reported") + "</small></div>" + badge("Connected", "green") + "</div>";
            }).join("") + (connections.length > 4 ? "<div class=\"ayu-note\">Additional clients are available in Connectivity.</div>" : "") + "</div>";
        }
        var lastPings = getByPath(datachannel, "last_ping_timestamps", {});
        var sessionIds = Object.keys(lastPings || {}).sort();
        if (!sessionIds.length) {
            return "<div class=\"ayu-empty\">No clients are currently connected.</div>";
        }
        return "<div class=\"ayu-list\">" + sessionIds.slice(0, 4).map(function (sessionId, index) {
            var lastPing = Number(getByPath(lastPings, sessionId, 0)) || 0;
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml("Client " + String(index + 1)) + "</strong><small>Last check-in " + escapeHtml(lastPing ? formatTimestamp(lastPing) : "Not reported") + "</small></div>" + badge("Connected", "green") + "</div>";
        }).join("") + (sessionIds.length > 4 ? "<div class=\"ayu-note\">Additional clients are available in Connectivity.</div>" : "") + "</div>";
    }

    function renderLocalPairPanelMarkup() {
        var payload = state.localPair.payload;
        var body;
        if (!payload && state.localPair.loading) {
            body = "<div class=\"ayu-note\">Detecting this computer's network address…</div>";
        } else if (!payload) {
            body = "<div class=\"ayu-note ayu-note-amber\">Local Pair details are unavailable right now" + (state.localPair.error ? ": " + escapeHtml(state.localPair.error) : ".") + "</div>";
        } else {
            var addresses = Array.isArray(payload.addresses) ? payload.addresses : [];
            var port = payload.port || "";
            var targets = addresses.map(function (address, index) {
                return "<div class=\"ayu-localpair-target" + (index === 0 ? " ayu-localpair-primary" : "") + "\"><span class=\"ayu-localpair-host\">" + escapeHtml(address) + "</span><span class=\"ayu-localpair-port\">Port " + escapeHtml(String(port)) + "</span></div>";
            }).join("");
            var steps = "<div class=\"ayu-localpair-steps\"><strong>On your phone</strong><ol><li>Open the AutoYou app on the same Wi-Fi / network.</li><li>Tap <em>Local Pair - same Wi-Fi / network</em> on the Connection tab.</li><li>Enter the address" + (addresses.length > 1 ? " (try the first one)" : "") + " and port shown here. In More configuration, enter the server password and match the Security Mode and Pairing Security Tier. Secure Professional also needs the current authenticator code.</li><li>Connect, open Chat and send a small task to the model selected on this computer.</li></ol></div>";
            var warning = "";
            if (payload.loopback_only) {
                warning = "<div class=\"ayu-note ayu-note-amber\"><strong>Local Pair from the LAN needs a restart.</strong><p>This server is listening on 127.0.0.1 only, so other devices cannot reach it. Restart AutoYou bound to your network (for example <code>AUTOYOU_BIND_HOST=0.0.0.0</code> or <code>--host 0.0.0.0</code>) to enable Local Pair from phones. That also exposes the Admin UI, Auth Server, AI Agent server, and Websites & Browser with advertised agent websites to devices on the local network.</p></div>";
            } else if (!addresses.length) {
                warning = "<div class=\"ayu-note ayu-note-amber\">No LAN address was detected. Connect this computer to Wi-Fi or Ethernet, then refresh.</div>";
            }
            body = (targets || "") + warning + steps + "<div class=\"ayu-note\">Keep this computer awake and reachable. Select and prepare a model in AI before testing Chat. Allow the configured port on your trusted network. Enabled discovery can advertise this server on the LAN. Binding to 0.0.0.0 widens who can reach its services.</div>";
        }
        return panel("Local Pair - connect a phone on this network", "Connect directly on your trusted network without an AutoYou account or pairing subscription. Your chosen model and enabled tools determine whether requests use external services.", body);
    }

    function renderBluetoothPairPanelMarkup() {
        var enabled = Boolean(getByPath(state.forms, "connectivity.bluetoothPairing.enabled", false));
        var runtime = getByPath(state.bootstrap, "status.bluetooth_pairing", {});
        var running = Boolean(getByPath(runtime, "running", false));
        var runtimeError = String(getByPath(runtime, "error", "") || "").trim();
        var listenerValue = enabled ? (running ? "Listening" : "Not listening") : "Off";
        var listenerHelp = enabled
            ? (running ? "Nearby AutoYou clients can discover this computer." : (runtimeError || "Nearby discovery is not active."))
            : "Turn on Allow Bluetooth Pair before nearby clients can scan for this server.";
        var statusRows = renderStatusRows([
            { label: "Bluetooth Pair setting", value: enabled ? "On" : "Off", help: enabled ? "Pairing is allowed by config." : "Nearby clients cannot use Bluetooth Pair." },
            { label: "Nearby listener", value: listenerValue, help: listenerHelp },
            { label: "Connection", value: "Bluetooth", help: "Clients scan nearby instead of entering an IP address." },
            { label: "Server network mode", value: "Stays local", help: "AutoYou can keep listening on this computer only." }
        ]);
        var runtimeWarning = enabled && !running
            ? "<div class=\"ayu-note ayu-note-red\"><strong>Bluetooth Pair is on, but not listening.</strong><p>" + escapeHtml(runtimeError || "Install the Bluetooth requirements or run the host Bluetooth bridge.") + "</p></div>"
            : "";
        var guidance = runtimeWarning
            + "<div class=\"ayu-note ayu-note-blue\">Bluetooth Pair lets nearby AutoYou clients discover this computer and exchange pairing details over Bluetooth. In the AutoYou app, the saved computer name is only a label. Leave the optional Bluetooth filter blank unless several AutoYou computers are advertising nearby.</div>"
            + "<div class=\"ayu-note\">Pick the host machine, not a localhost address, when pairing nearby devices. If AutoYou runs in WSL or Docker, use the desktop Bluetooth helper on the Windows or macOS host that owns the radio.</div>"
            + (enabled
                ? "<div class=\"ayu-note ayu-note-amber\">Leave this on only while you expect nearby clients to pair.</div>"
                : "<div class=\"ayu-note ayu-note-gray\">Off by default. Turn it on only when you are ready to pair a nearby device.</div>");
        return "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Bluetooth Pair</h3>"
            + "<div class=\"ayu-hint\" style=\"margin-bottom:10px\">Let nearby clients pair over Bluetooth without exposing the admin website.</div>"
            + statusRows
            + checkbox("connectivity.bluetoothPairing.enabled", "Allow Bluetooth Pair", "The server password and 2FA still apply.")
            + guidance
            + "<div class=\"ayu-inline-actions\">" + button("Save Bluetooth Pair", "save-bluetooth-pairing", "primary", "save") + button("Refresh listener status", "refresh-bootstrap", "secondary", "refresh", "sm") + "</div>";
    }

    function renderLiveViewScreen() {
        var status = getByPath(state.bootstrap, "status", {});
        var opsErrors = state.operations.errors || {};
        var cloud = state.operations.cloudStatus || getByPath(status, "cloud", {});
        var datachannel = state.operations.datachannel || {};
        var taskSummary = state.operations.taskSummary || {};
        var tasks = getByPath(taskSummary, "tasks", {});
        var queue = getByPath(taskSummary, "queue", getByPath(state.operations, "queue.queue", {}));
        var routes = browserWebsiteRoutes();
        var tasksUrl = tasksMissionControlUrl(routes);
        var signalSummary = buildSignalStatusSummary();
        var whatsappSummary = buildWhatsAppStatusSummary();
        var telegramUserSummary = buildTelegramUserStatusSummary();
        var cloudActiveState = getByPath(cloud, "is_active", null);
        var cloudStatusText = getByPath(cloud, "connected", false)
            ? "Connected"
            : (getByPath(cloud, "enrolled", false) ? "Linked" : "Local only");
        var taskSummaryNote = opsErrors.taskSummary
            ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(opsErrors.taskSummary) + "</div>"
            : "";
        var queuePending = Number(getByPath(queue, "pending_count", 0)) || 0;
        var readyCount = Number(getByPath(queue, "ready_count", 0)) || 0;
        var retryingCount = Number(getByPath(queue, "retrying_count", 0)) || 0;
        var routeRows = renderLiveBrowserRoutes(routes);
        var cloudMarkup = renderStatusRows([
            { label: "Cloud Pair", value: cloudStatusText, help: getByPath(cloud, "status_message", getByPath(cloud, "detail", "")) || "Current cloud routing state." },
            { label: "Receives client requests", value: cloudActiveState === null ? "Unknown" : (cloudActiveState ? "Yes" : "No") },
            { label: "Linked account", value: displayCloudEmail(cloud) },
            { label: "Server ID", value: displayServerId(cloud), mono: true }
        ]) + "<div class=\"ayu-inline-actions\">" + button("Open connectivity", "nav:connectivity", "secondary", "wifi", "sm") + "</div>";
        var sessionsMarkup = renderStatusRows([
            { label: "Connected clients", value: String(getByPath(datachannel, "connected_clients", getByPath(datachannel, "active_sessions", 0))), help: "Paired clients connected right now." }
        ]) + renderLiveSessionSummary(datachannel) + "<div class=\"ayu-inline-actions\">" + button("Open connectivity", "nav:connectivity", "secondary", "wifi", "sm") + "</div>";
        var taskMarkup = taskSummaryNote + renderStatusRows([
            { label: "Scheduled tasks", value: String(getByPath(tasks, "total_count", 0)), help: String(getByPath(tasks, "enabled_count", 0)) + " enabled, " + String(getByPath(tasks, "paused_count", 0)) + " paused" },
            { label: "Due soon", value: String(getByPath(tasks, "due_soon_count", 0)), help: "Scheduled to run within the next hour." },
            { label: "Pinned targets", value: String(getByPath(tasks, "pinned_count", 0)), help: "Tasks locked to one explicit delivery partner." },
            { label: "Next run", value: getByPath(tasks, "next_run_at_s", null) ? formatTimestamp(getByPath(tasks, "next_run_at_s", 0)) : "None scheduled", help: shortText(getByPath(tasks, "next_run_preview", ""), 96) || "No recurring task is currently scheduled." },
            { label: "Last result", value: getByPath(tasks, "last_result_at_s", null) ? formatTimestamp(getByPath(tasks, "last_result_at_s", 0)) : "No result yet", help: shortText(getByPath(tasks, "last_result_preview", ""), 96) || "Task results will appear after a scheduled run completes." },
            { label: "Delivery queue", value: String(queuePending), help: String(readyCount) + " ready, " + String(retryingCount) + " retrying" }
        ]) + "<div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-primary ayu-btn-sm\" href=\"" + escapeHtml(tasksUrl) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open Tasks Mission Control</span></a>" + button("Open connectivity", "nav:connectivity", "ghost", "wifi", "sm") + "</div>";
        var messagingMarkup = renderStatusRows([
            { label: "Telegram Bot", value: prettyLabel(getByPath(status, "telegram.status", "Not configured")), help: getByPath(status, "telegram.bot_username", "") || "Bot connection status from the current snapshot." },
            { label: "Telegram User", value: prettyLabel(telegramUserSummary.displayStatus), help: telegramUserSummary.connected ? "Saved Messages connection is ready." : "Saved Messages is not connected." },
            { label: "Signal", value: prettyLabel(signalSummary.displayStatus), help: signalSummary.paired ? "Paired owner bridge is available." : "Pairing is not active." },
            { label: "WhatsApp", value: prettyLabel(whatsappSummary.displayStatus), help: whatsappSummary.paired ? "Paired owner bridge is available." : "Pairing is not active." }
        ]) + "<div class=\"ayu-inline-actions\">" + button("Open messaging", "nav:messaging", "secondary", "msg", "sm") + "</div>";
        var routesMarkup = renderStatusRows([
            { label: "Website routes", value: String(Array.isArray(routes) ? routes.length : 0), help: "Path-routed agent websites plus explicit same-port routes." },
            { label: "Tasks route", value: tasksUrl, mono: true }
        ]) + routeRows + "<div class=\"ayu-inline-actions\">" + button("Open connectivity", "nav:connectivity:routes", "secondary", "wifi", "sm") + "</div>";

        var liveCounts = "<div class=\"ayu-overview-stats\">" + [
            ["Connected clients", getByPath(datachannel, "connected_clients", getByPath(datachannel, "active_sessions", 0)), "nav:connectivity", "wifi"],
            ["Tasks due soon", getByPath(tasks, "due_soon_count", 0), "nav:page", "check"],
            ["Pending deliveries", queuePending, "nav:messaging", "msg"]
        ].map(function (item) { return "<button type=\"button\" class=\"ayu-summary-card\" data-action=\"" + item[2] + "\"><span class=\"ayu-summary-icon\">" + icon(item[3]) + "</span><span><small>" + item[0] + "</small><strong>" + escapeHtml(String(item[1])) + "</strong></span>" + icon("arrowRight") + "</button>"; }).join("") + "</div>";
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Live View</h1><p>Connected devices and work in progress. Open the details when you need them.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh status", "ops-refresh", "secondary", "refresh") + "<a class=\"ayu-link-btn ayu-btn ayu-btn-ghost\" href=\"" + escapeHtml(tasksUrl) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open Tasks</span></a></div></div>" + liveCounts + "<div class=\"ayu-live-primary\">" + panel("Connected clients", "Devices connected to this local server right now.", sessionsMarkup) + "</div>" + disclosure("live-tasks", "Tasks & deliveries", "Schedules, recent results and retry counts.", taskMarkup) + disclosure("live-connections", "Connections & messaging", "Cloud and messaging transport health.", "<div class=\"ayu-grid-2\">" + panel("Cloud Pair", "Current cloud routing state.", cloudMarkup) + panel("Messaging partners", "Direct sends live in Messaging.", messagingMarkup) + "</div>") + disclosure("live-routes", "Browser routes", "Website discovery and launch paths.", routesMarkup) + "</div>";
    }

    function renderMcpSetupPanelBody(mcpStatus) {
        var enabled = Boolean(getByPath(mcpStatus, "enabled", false));
        var configured = Boolean(getByPath(mcpStatus, "configured", false));
        var generated = Boolean(getByPath(state.mcpSetup, "generatedToken", ""));
        var adapterUrl = String(getByPath(mcpStatus, "adapter_url", getByPath(state.forms, "messaging.mcp.adapter_url", "http://127.0.0.1:8071")) || "http://127.0.0.1:8071");
        var serverEndpoint = String(getByPath(mcpStatus, "server_endpoint", defaultMcpEndpoint()));
        var developerModeHelpUrl = "https://help.openai.com/en/articles/12584461-developer-mode-and-full-mcp-connectors-in-chatgpt";
        var statusMessage = !enabled
            ? "AutoYou MCP is disabled. Enable it and generate a private adapter token to continue."
            : configured
                ? "The AutoYou server has a server-to-adapter token saved."
                : "Generate a server-to-adapter token before starting the adapter.";
        var statusToneClass = !enabled ? "ayu-note-amber" : (configured ? "ayu-note-green" : "ayu-note-amber");
        var actionLabel = configured ? (generated ? "Generate a replacement token" : "Rotate server token") : "Generate private adapter token";
        var story = "<div class=\"ayu-note ayu-note-blue\"><strong>Your AutoYou is the brain. ChatGPT is the interface.</strong><p>Your configured AutoYou agents and models process each request on your server. The OpenAI Secure MCP Tunnel is a private outbound connection to ChatGPT; it does not host your data, choose a model, or require a public domain.</p></div>";
        var quickSetup = "<div class=\"ayu-note " + statusToneClass + "\"><strong>Private connection setup</strong><ol class=\"ayu-mcp-steps\"><li>Keep your AutoYou Server and configured agents running on this computer. This adapter connects to <code>" + escapeHtml(serverEndpoint) + "</code>.</li><li>Generate the private adapter token and download <code>autoyou-mcp.env</code>. The file contains the server-to-adapter token. It never contains the model provider API key.</li><li>Install <code>plugins/autoyou-mcp</code> in its own Python environment, then start the adapter. It listens only on loopback at <code>" + escapeHtml(adapterUrl.replace(/\/$/, "")) + "/mcp</code>.</li><li>For ChatGPT web, create a Secure MCP Tunnel in your OpenAI workspace. Give the tunnel client a separate restricted runtime key with Tunnels Read and Use permissions. Do not use the AutoYou model API key or an admin key for the always-on tunnel.</li><li>Set <code>CONTROL_PLANE_TUNNEL_ID</code> and <code>CONTROL_PLANE_ORGANIZATION_ID</code> for this PowerShell session. Use the Platform organization ID associated with the tunnel, not the project ID. Then run <code>scripts/start_autoyou_private_tunnel.ps1</code>. If <code>CONTROL_PLANE_API_KEY</code> is not already set, the script securely prompts for the restricted runtime key and clears it when the tunnel exits. In ChatGPT web Developer Mode, create an app using the Tunnel option and select your tunnel. Test <code>get_autoyou_status</code>, then send a request with <code>chat_with_autoyou</code>.</li></ol><p>For a local MCP client that supports stdio, connect directly to AutoYou without a tunnel. ChatGPT web requires the Secure MCP Tunnel path to reach this private server.</p><p>Changes made here are saved to this running AutoYou server. If you edit <code>AutoYou-Server/.env</code> yourself, restart the main server.</p></div>";
        var handoff = generated
            ? "<div class=\"ayu-note ayu-note-green ayu-mcp-handoff\" role=\"status\"><strong>Server token saved.</strong><p>Download the matching adapter file now and keep it private. This one-time copy is cleared when you leave or reload this page.</p><div class=\"ayu-inline-actions\">" + button("Download private adapter config", "mcp-download-config", "primary", "download", "sm") + "</div></div>"
            : (configured
                ? "<div class=\"ayu-note ayu-note-gray\"><strong>Need a matching adapter file?</strong><p>The saved token is never shown again. Rotate it to create a fresh matching file.</p></div>"
                : "");
        var startInstructions = "<div class=\"ayu-note ayu-note-gray ayu-mcp-start\"><strong>Start the adapter</strong><p>Use a dedicated Python virtual environment. From the AutoYou project folder, run <code>python -m pip install -e plugins/autoyou-mcp</code>, then <code>python -m autoyou_mcp --env-file &lt;path-to-autoyou-mcp.env&gt; --transport streamable-http</code>.</p><p>The local MCP endpoint is <code>" + escapeHtml(adapterUrl.replace(/\/$/, "")) + "/mcp</code>. Leave this process running while connected.</p></div>";
        var chatGptAvailability = "<div class=\"ayu-note ayu-note-blue\"><strong>What works through MCP</strong><p>ChatGPT can send text and supported image, audio, video, and file attachments when it supplies them to the tool. AutoYou's configured agents and models answer. Real-time voice calls are not part of MCP. <a href=\"" + developerModeHelpUrl + "\" target=\"_blank\" rel=\"noreferrer\">Check OpenAI's current Developer Mode requirements</a>.</p></div>";
        var advanced = "<details class=\"ayu-mcp-advanced\"><summary>Advanced settings</summary><div class=\"ayu-mcp-advanced-body\">" +
            checkbox("messaging.mcp.enabled", "Enable AutoYou MCP", "The adapter sends chat and supported attachments into this server's native agent and model runtime.") +
            field("MCP adapter URL", input("messaging.mcp.adapter_url", { placeholder: "http://127.0.0.1:8071" }), "Loopback address used by the local adapter process.") +
            field("Server-to-adapter token", input("messaging.mcp.api_token", { type: "password", placeholder: "Leave blank to keep the saved token", autocomplete: "new-password" }), "The guided setup creates a matching token automatically.") +
            checkbox("messaging.mcp.clear_api_token", "Clear the saved MCP token", "A token in AutoYou-Server/.env remains active as a fallback until you remove it and restart the server.") +
            "<div class=\"ayu-inline-actions\">" + button("Save advanced settings", "save-mcp", "secondary", "save") + "</div></div></details>";

        return "<div class=\"ayu-mcp-setup\">" + renderStatusRows([
            { label: "AutoYou server", value: enabled ? "Enabled" : "Disabled" },
            { label: "Server-to-adapter token", value: configured ? "Saved" : "Missing" },
            { label: "MCP adapter", value: "Separate local process", help: "Start and stop it from this computer." },
            { label: "Adapter address", value: adapterUrl, mono: true }
        ]) + story + quickSetup + "<div class=\"ayu-inline-actions\">" + button(actionLabel, "mcp-generate-token", configured ? "secondary" : "primary", "key") + "</div>" + handoff + startInstructions + chatGptAvailability + advanced + "</div>";
    }

    function renderMessagingContactPanels() {
        var policy = state.operations.messagingContacts;
        var err = getByPath(state.operations, "errors.messagingContacts", "");
        if (!policy || err) return panel("Contact access", "", '<div class="ayu-empty" role="status">' +
            escapeHtml(err || "Loading contact settings…") + '</div>');

        var approved = policy.approved || [];
        var recent = (policy.recent || []).filter(function (row) {
            return !approved.some(function (allowed) { return allowed.key === row.key; });
        });
        var providers = { telegram: "Telegram Bot", telegram_user: "Telegram User", signal: "Signal", whatsapp: "WhatsApp" };
        function contactRows(rows, empty) {
            if (!rows.length) return '<div class="ayu-empty">' + escapeHtml(empty) + '</div>';
            return '<div class="ayu-list">' + rows.map(function (row) {
                var name = row.label || "Unnamed contact";
                var actions = ["pair", "chat"].map(function (capability) {
                    var allowed = row[capability] === true;
                    var title = capability === "pair" ? "Pairing" : "AI chat";
                    return button(allowed ? title + " allowed" : capability === "pair" ? "Allow pairing" : "Allow AI chat", "contact-access:" + capability + ":" + row.key,
                        allowed ? "green" : "secondary", allowed ? "check" : null, "",
                        'aria-pressed="' + allowed + '" aria-label="' + escapeHtml(title + " for " + name) + '"');
                }).join("");
                if (row.pair || row.chat) actions += button("Revoke", "contact-access:revoke:" + row.key, "danger", "trash", "");
                return '<div class="ayu-list-row ayu-contact-row"><div class="ayu-list-copy"><strong>' + escapeHtml(name) +
                    '</strong><small>' + escapeHtml((providers[row.provider] || row.provider) + " · ID ending " + row.hint +
                        (row.seen_at ? " · " + formatTimestamp(row.seen_at) : "")) +
                    '</small></div><div class="ayu-inline-actions">' + actions + '</div></div>';
            }).join("") + '</div>';
        }
        return panel("Contact access", "Choose who can pair or talk to AutoYou through a messaging partner.",
            checkbox("contactPolicy.enabled", "Listen for direct contact messages", "When on, Telegram Bot uses these approvals too. Groups and message history are excluded.") +
            field("AI chat trigger", input("contactPolicy.trigger", { placeholder: "@autoyou", extraAttrs: 'maxlength="33" autocomplete="off" spellcheck="false"' }),
                "Only an approved contact who starts a message with this exact word gets a reply from your direct AI model. Contact chat has no access to owner tools or history.") +
            '<div class="ayu-inline-actions">' + button("Save contact settings", "contact-settings", "primary", "save") +
            badge(policy.enabled ? "Listening" : "Off", policy.enabled ? "green" : "neutral") + '</div>') +
            panel("Recent contacts", "Ask a contact to message the linked account or bot, then refresh. Only sender details appear here.",
                contactRows(recent, policy.enabled ? "No new direct senders yet." : "Enable listening to discover new contacts."),
                button("Refresh contacts", "contact-refresh", "secondary", "refresh")) +
            panel("Approved contacts", approved.length + " with access. Pairing still requires the server’s pairing credentials.",
                contactRows(approved, "No contacts are approved yet."));
    }

    function renderMessagingScreen() {
        var status = getByPath(state.bootstrap, "status", {});
        var signalSummary = buildSignalStatusSummary();
        var signalStatus = signalSummary.status;
        var signalDetail = signalSummary.detail;
        var signalMessages = getByPath(state.operations, "signalMessages.messages", []);
        var whatsappSummary = buildWhatsAppStatusSummary();
        var whatsappDisplayStatus = whatsappSummary.displayStatus;
        var telegramUserSummary = buildTelegramUserStatusSummary();
        var mcpStatus = getByPath(status, "mcp", {});
        var signalDeviceNameLocked = isSignalDeviceNameLocked(signalSummary);
        var whatsappDeviceNameLocked = isWhatsAppDeviceNameLocked(whatsappSummary);
        var deviceNameLockHint = messagingDeviceNameLockHint();
        var datachannel = state.operations.datachannel || {};
        var playback = state.operations.playback || {};
        var opsErrors = state.operations.errors || {};

        var telegramDirectMarkup = field("Chat ID", input("liveOps.telegram_chat_id", { placeholder: "123456789" })) + field("Reply to message ID", input("liveOps.telegram_reply_to_message_id", { placeholder: "Optional" })) + field("Message", textarea("liveOps.telegram_message", { rows: 5 }), "Use an approved Telegram Bot chat ID for this outbound message.") + "<div class=\"ayu-inline-actions\">" + button("Send Telegram Bot message", "send-telegram-direct", "primary", "msg", "sm") + "</div>";
        var telegramUserDirectMarkup = field("Message", textarea("liveOps.telegram_user_message", { rows: 5 }), "This is sent only to your own Saved Messages.") + "<div class=\"ayu-inline-actions\">" + button("Send to Saved Messages", "send-telegram-user-direct", "primary", "msg", "sm") + "</div>";
        var signalDirectMarkup = field("Recipient", input("liveOps.signal_to", { placeholder: "+15555550123" })) + field("Message", textarea("liveOps.signal_message", { rows: 5 }), "Operator diagnostic only. Use the paired owner/self destination unless you have reviewed the platform terms.") + "<div class=\"ayu-inline-actions\">" + button("Send Signal message", "send-signal-direct", "primary", "msg", "sm") + "</div>";
        var whatsappDirectMarkup = field("Recipient", input("liveOps.whatsapp_to", { placeholder: "+15555550123" })) + field("Message", textarea("liveOps.whatsapp_message", { rows: 5 }), "Operator diagnostic only. Use the paired owner/self chat unless you have reviewed the platform terms.") + "<div class=\"ayu-inline-actions\">" + button("Send WhatsApp message", "send-whatsapp-direct", "primary", "msg", "sm") + "</div>";

        var signalDiagnosticsMarkup = (opsErrors.signalStatus ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(opsErrors.signalStatus) + "</div>" : "") + renderStatusRows([
            { label: "Service status", value: prettyLabel(signalSummary.displayStatus) },
            { label: "Enabled", value: getByPath(signalStatus, "enabled", getByPath(state.forms, "messaging.signal.enabled", false)) ? "Yes" : "No" },
            { label: "Container running", value: signalSummary.containerRunning ? "Yes" : "No" },
            { label: "Paired", value: signalSummary.paired ? "Yes" : "No" },
            { label: "Phone number", value: signalSummary.phoneNumber || "Unknown" },
            { label: "Device name", value: getByPath(state.operations, "signalDeviceName.device_name", getByPath(state.operations, "signalDeviceName.error", getByPath(state.forms, "messaging.signal.device_name", "AutoYou-Signal"))) },
            { label: "Integration detail", value: prettyLabel(signalSummary.integrationState || getByPath(signalDetail, "service_state", getByPath(signalDetail, "status", "No detailed status reported"))) }
        ]) + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Recent Signal messages</h3>" + (opsErrors.signalMessages ? ("<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(opsErrors.signalMessages) + "</div>") : (Array.isArray(signalMessages) && signalMessages.length ? ("<div class=\"ayu-list\">" + signalMessages.map(function (message) {
            var author = getByPath(message, "sender", getByPath(message, "from", getByPath(message, "source", getByPath(message, "number", "Unknown sender"))));
            var body = getByPath(message, "message", getByPath(message, "text", getByPath(message, "content", "(empty message)")));
            var timestamp = getByPath(message, "timestamp", getByPath(message, "received_at", getByPath(message, "created_at", "")));
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(author) + "</strong><p>" + escapeHtml(shortText(body, 180)) + "</p><small>" + escapeHtml(hasValue(timestamp) ? formatTimestamp(timestamp) : "Timestamp unavailable") + "</small></div></div>";
        }).join("") + "</div>") : "<div class=\"ayu-empty\">No recent Signal messages were returned.</div>"));

        var liveControlMarkup = "<div class=\"ayu-note\">" + escapeHtml(getByPath(playback, "enabled", false) ? "Audio playback is enabled for connected clients." : "Audio playback is currently disabled in server settings.") + "</div>" + renderStatusRows([
            { label: "Connected clients", value: String(getByPath(datachannel, "connected_clients", getByPath(datachannel, "active_sessions", 0))) },
            { label: "Music library dirs", value: (Array.isArray(getByPath(playback, "music_library_dirs", [])) && getByPath(playback, "music_library_dirs", []).length) ? getByPath(playback, "music_library_dirs", []).join(", ") : "None reported" }
        ]) + renderDatachannelSessionList(datachannel) + input("liveOps.session_id", { type: "hidden" }) + input("liveOps.owner_key", { type: "hidden" }) + "<div class=\"ayu-note\">" + escapeHtml("Choose a connected client above before sending a message or playing audio. Choose the server audio file under Video & Calls.") + "</div>" + field("Browser message", textarea("liveOps.webrtc_message", { rows: 5 }), "Choose a connected client above to send a message.") + "<div class=\"ayu-inline-actions\">" + button("Send browser message", "send-webrtc-direct", "primary", "msg", "sm") + button("Manage playback permission", "nav:permissions", "secondary", "shield", "sm") + button("Refresh status", "ops-refresh", "ghost", "refresh", "sm") + "</div><div class=\"ayu-soft-divider\"></div>" + "<div class=\"ayu-inline-actions\">" + button("Playback status", "webrtc-playback-status", "secondary", "info", "sm") + button("Play", "webrtc-playback-play", "primary", "play", "sm") + button("Pause", "webrtc-playback-pause", "secondary", "stop", "sm") + button("Resume", "webrtc-playback-resume", "ghost", "refresh", "sm") + button("Stop", "webrtc-playback-stop", "danger", "trash", "sm") + "</div>" + (state.operations.playbackStatus ? renderJsonNote(state.operations.playbackStatus, getByPath(state.operations, "playbackStatus.state", "") === "error" ? "red" : "green") : "");

        var serverNameMarkup = field(
            "Server name",
            input("overview.serverName", { placeholder: "AutoYou-Server" }),
            "This name signs AutoYou responses and appears during pairing. Connected transport device names stay unchanged until you reset and re-pair them."
        ) + "<div class=\"ayu-inline-actions\">" + button("Save server name", "save-messaging-server-name", "primary", "save") + "</div>";
        var signalSettingsMarkup = field("Status", "<div class=\"ayu-note ayu-note-" + escapeHtml(statusTone(signalSummary.displayStatus)) + "\">" + escapeHtml(prettyLabel(signalSummary.displayStatus)) + "</div>") + checkbox("messaging.signal.enabled", "Enable Signal") + field("Port", input("messaging.signal.port", { type: "number" })) + field("Linked device name", input("messaging.signal.device_name", { placeholder: "AutoYou-Signal", extraAttrs: signalDeviceNameLocked ? "disabled aria-disabled=\"true\"" : "" }), signalDeviceNameLocked ? deviceNameLockHint : "Set this before pairing. It stays stable after pairing.") + checkbox("messaging.signal.shutdown_docker_on_exit", "Stop Signal when AutoYou closes") + "<div class=\"ayu-inline-actions\">" + button("Save Signal", "save-signal", "primary", "save") + button("Restart", "signal-restart", "secondary", "refresh", "sm") + button("Show QR", "signal-qr", "ghost", "qr", "sm") + button("Cleanup pairing", "signal-cleanup", "danger", "trash", "sm") + "</div>";
        var whatsappSettingsMarkup = field("Status", "<div class=\"ayu-note ayu-note-" + escapeHtml(statusTone(whatsappDisplayStatus)) + "\">" + escapeHtml(prettyLabel(whatsappDisplayStatus)) + "</div>") + checkbox("messaging.whatsapp.enabled", "Enable WhatsApp") + field("Port", input("messaging.whatsapp.port", { type: "number" })) + field("Linked device name", input("messaging.whatsapp.device_name", { placeholder: "AutoYou-WhatsApp", extraAttrs: whatsappDeviceNameLocked ? "disabled aria-disabled=\"true\"" : "" }), whatsappDeviceNameLocked ? deviceNameLockHint : "Set this before pairing. It stays stable after pairing.") + checkbox("messaging.whatsapp.shutdown_on_exit", "Stop WhatsApp when AutoYou closes") + "<div class=\"ayu-inline-actions\">" + button("Save WhatsApp", "save-whatsapp", "primary", "save") + button("Restart", "whatsapp-restart", "secondary", "refresh", "sm") + button("Show QR", "whatsapp-qr", "ghost", "qr", "sm") + button("Reset session", "whatsapp-reset", "danger", "trash", "sm") + "</div>";
        var mcpSettingsMarkup = renderMcpSetupPanelBody(mcpStatus);
        var telegramUserDiagnosticsMarkup = renderStatusRows([
            { label: "Connection", value: prettyLabel(telegramUserSummary.displayStatus), help: telegramUserSummary.connected ? "Saved Messages is ready." : "Connect your account to begin." },
            { label: "Your chat", value: "Saved Messages" }
        ]) + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Recent Saved Messages activity</h3>" + renderTelegramUserMessages();

        return (
            "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Messaging Partners</h1><p>Link your messaging accounts, approve contacts, and give each person access to pairing or AI chat.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh status", "ops-refresh", "secondary", "refresh") + "</div></div>" +
            renderMessagingContactPanels() +

            "<div class=\"ayu-grid-2\">" +
                panel("Telegram Bot", "Connect your bot. Contacts must open its chat and send a message first.", renderTelegramOnboardingBody()) +
                panel("Telegram User", "Link your own account. Saved Messages remains your private owner chat.", renderTelegramUserManagementBody()) +
            "</div><div class=\"ayu-grid-2\">" +
                panel("Signal", "Link your account for Notes to Self and approved direct contacts.", signalSettingsMarkup) +
                panel("WhatsApp", "Link your account for your self chat and approved direct contacts.", whatsappSettingsMarkup) +
            "</div>" +
                panel("AutoYou MCP", "Connect a private MCP adapter to AutoYou's native chat, models, agents, and supported media handling.", mcpSettingsMarkup) +
                panel("Connected client control", "Select a connected client, send direct messages, and control remote audio playback.", liveControlMarkup) +
            "<div class=\"ayu-grid-2\">" +
                panel("Send through Telegram Bot", "Send through an approved bot chat.", telegramDirectMarkup) +
                panel("Send to Saved Messages", "Send only to the connected Telegram User account.", telegramUserDirectMarkup) +
                panel("Send through Signal", "Use the paired owner destination.", signalDirectMarkup) +
                panel("Send through WhatsApp", "Use the paired self chat.", whatsappDirectMarkup) +
            "</div><div class=\"ayu-grid-2\">" +
                panel("Telegram User activity", "Connection status and recent Saved Messages activity.", telegramUserDiagnosticsMarkup) +
                panel("Signal health & recent messages", "Linked device name, pairing state, service health, and recent messages.", signalDiagnosticsMarkup) +
            "</div></div>"
        );
    }

    function renderPermissionsScreen() {
        var video = getByPath(state.forms, "videoCall", {});
        var paths = getByPath(state.bootstrap, "metadata.recording_paths", {});
        var editable = asBoolean(getByPath(state.bootstrap, "metadata.permissions_editable", false), false);
        var isLoopback = asBoolean(getByPath(state.bootstrap, "metadata.is_loopback_client", true), true);
        var accessNote = editable
            ? ("<div class=\"ayu-note ayu-note-green\"><strong>" + (isLoopback ? "Local admin controls are available." : "Network admin controls are active.") + "</strong> Permission changes save to this computer immediately after you save this section.</div>")
            : "<div class=\"ayu-note ayu-note-amber\"><strong>View only from this connection.</strong> Open the admin page on this computer at 127.0.0.1 and sign in as admin to change its permissions. If running inside WSL, Docker, or hosting over network IP, choose <em>Allow network admin permissions</em> in Overview (or set <code>AUTOYOU_ALLOW_REMOTE_ADMIN_PERMISSIONS=1</code>) and connect over HTTPS.</div>";
        function localOnly(markup) {
            return editable ? markup : "<fieldset disabled style=\"border:0;padding:0;margin:0;min-width:0\">" + markup + "</fieldset>";
        }
        var audioPermissions = checkbox("videoCall.enabled", "Allow video calls", "Lets paired devices start video calls.")
            + checkbox("videoCall.audio_enabled", "Allow voice calls", "Lets paired devices call this computer. Remote Desktop Meet has its own microphone and Listen controls.")
            + checkbox("audioPlayback.enabled", "Allow audio file playback", "Allows server audio files to be played into connected clients.")
            + checkbox("videoCall.audio_microphone", "Share this computer's microphone", "Sends this computer's selected microphone to connected calls.")
            + checkbox("videoCall.audio_speaker_loopback", "Share this computer's sound", "Captures and sends the computer's audio output during calls.")
            + checkbox("videoCall.ai_audio_replies_enabled", "Play spoken AI replies in calls", "Allows AI voice replies to play into active calls.")
            + checkbox("videoCall.disable_autoyou_agents", "Disable AutoYou Agents for call audio", "When enabled, call audio is not transcribed or sent to AI agents.")
            + checkbox("speech.voice_training_capture_enabled", "Record voice calls", "Saves voice-call audio samples and transcripts in the Voice Training folder.")
            + checkbox("videoCall.record_audio_only_calls", "Record audio-only calls", "Saves received call audio as WAV whenever it is not muxed into a recorded MP4. Call transcripts and WUIFT turn handling continue independently.")
            + checkbox("videoCall.background_mode_enabled", "Allow phone background mode", "Keeps paired phones connected in the background; the phone microphone remains off unless a call or safety recording is active.")
            + checkbox("videoCall.silent_recording_enabled", "Allow safety recording", "Allows a paired phone to send microphone audio for local recording without transcription or AI processing.")
            + checkbox("videoCall.location_recording_enabled", "Allow device location recording", "Accepts new location samples from a connected device that also enabled location sharing and granted its OS permission.")
            + checkbox("videoCall.wuift_enabled", "Allow Wait Until I Finish Talking", "Lets callers hold transcription across pauses before sending a turn.")
            + "<div class=\"ayu-inline-actions\">" + button("Save audio permissions", "save-permissions-audio", "primary", "save") + "</div>";
        var videoPermissions = checkbox("videoCall.record_my_video", "Record received video calls", "When the format is Video file, saves the connected phone's camera and available call audio together in an MP4 on this computer.")
            + checkbox("videoCall.outbound_camera", "Allow webcam sharing", "Makes the selected webcam an available video source.")
            + checkbox("videoCall.outbound_api", "Allow API video input", "Accepts JPEG frames pushed through the server API.")
            + checkbox("videoCall.outbound_video_file", "Allow video file playback", "Allows a local video file to be streamed into a call. Its soundtrack stops when the caller starts speaking so AutoYou can listen; the looping video keeps playing. Press Play again to restart its sound.")
            + "<div class=\"ayu-inline-actions\">" + button("Save video permissions", "save-permissions-video", "primary", "save") + "</div>";
        var desktopPermissions = "<div class=\"ayu-grid-2 ayu-desktop-permissions-grid\"><div><h3>Screen sharing</h3>"
            + checkbox("videoCall.remote_desktop.enabled", "Allow screen capture", "Authorizes capture of the selected display.")
            + checkbox("videoCall.remote_desktop.send_screen", "Send this computer's screen", "Shares the selected monitor with connected clients.")
            + checkbox("videoCall.outbound_remote_desktop", "Use the screen as a video source", "Adds this computer's screen to Computer Video and Remote Desktop.")
            + "</div><div><h3>Mouse and keyboard</h3>"
            + checkbox("videoCall.remote_desktop.control_enabled", "Allow Remote Desktop control", "Allows mouse and keyboard control in full-screen Computer Video. In Meet, participants request control from Interact.")
            + checkbox("videoCall.remote_desktop.meet_auto_approve", "Auto-approve desktop control in Meet", "Grants desktop control whenever a paired participant requests it. Turn off to review each request in Interact.")
            + checkbox("videoCall.remote_desktop.game_enabled", "Allow game mode", "Streams the screen and sound with game controls. Remote Desktop input must also be enabled.", getByPath(video, "remote_desktop.control_enabled", false) ? "" : "disabled")
            + "</div></div><div class=\"ayu-inline-actions\">" + button("Save Remote Desktop permissions", "save-permissions-desktop", "primary", "save") + button("Capture quality", "nav:video:sources", "secondary", "video") + button("Open Interact", "nav:interact", "ghost", "agents") + "</div>";
        // AutoYou apps and the admin page reach AutoYou AI through this server
        // whatever this says; it only opens the agent runtime's own API.
        var homeNetwork = getByPath(state.bootstrap, "status.home_network", null);
        var machineOnHomeNetwork = asBoolean(getByPath(homeNetwork, "enabled", false), false);
        var aiApiPort = getByPath(homeNetwork, "ai_agent_lan_https_port", 8481);
        var aiApiSaved = asBoolean(getByPath(state.bootstrap, "config.ai_agent.lan_access_enabled", false), false);
        var aiApiNote = aiApiSaved
            ? (machineOnHomeNetwork
                ? "<div class=\"ayu-note ayu-note-red\"><strong>Developer API open on the home network</strong><p>Devices on your network that have a one-time code can use the AI Agent runtime on https://&lt;this computer&gt;:" + escapeHtml(aiApiPort) + " - create and read chat sessions, browse the internet and run scheduled tasks. Port " + escapeHtml(getByPath(state.bootstrap, "admin.ai_agent_port", 8081)) + " stays on this computer.</p></div>"
                : "<div class=\"ayu-note ayu-note-gray\"><strong>No effect right now.</strong> This computer is local-only, so the developer API is reachable only from this computer.</div>")
            : "";
        var dataPermissions = checkbox("aiAgent.record_messages_in_database", "Save chat and event memory", "Stores AutoYou AI chat and event memory in the local database shown below.")
            + checkbox("aiAgent.lan_access_enabled", "Open the AI Agent developer API to the home network", "Not needed for AutoYou apps: paired phones and browsers already use AutoYou AI through this computer. This opens the agent runtime's own API on HTTPS port " + aiApiPort + " behind a one-time code, for developer tools. Only on a trusted network.")
            + aiApiNote
            + "<div class=\"ayu-inline-actions\">" + button("Save chat and developer access", "save-permissions-data", "primary", "save") + "</div>";
        var webAccess = field("Paired browser role", select("page.remote_access_role", remoteAccessRoleOptions()), remoteAccessRoleHelp(getByPath(state.forms, "page.remote_access_role", "editor")))
            + checkbox("page.admin_frontend_enabled", "Share this computer's Admin website with paired browsers", "When enabled, paired browsers can open the Admin website. Its password and authenticator checks still apply.")
            + "<div class=\"ayu-inline-actions\">" + button("Save browser permissions", "save-permissions-web", "primary", "save") + "</div>";
        var storagePaths = renderStatusRows([
            { label: "Safety recording folder", value: getByPath(paths, "safety_recording.resolved_dir", "Unavailable"), mono: true },
            { label: "Video recording folder", value: getByPath(paths, "video_recording.resolved_dir", "Unavailable"), mono: true },
            { label: "Voice training folder", value: getByPath(paths, "voice_training.active_dir", getByPath(paths, "voice_training.default_dir", "Unavailable")), mono: true },
            { label: "Location history database", value: getByPath(paths, "location_recording.database_path", "Unavailable"), mono: true },
            { label: "Saved chat transcripts and event memory database", value: getByPath(paths, "chat_memory.database_path", "Unavailable"), mono: true }
        ]);
        var statusMarkup = renderStatusRows([
            { label: "Video calls", value: yesNo(getByPath(video, "enabled", false)) },
            { label: "Audio calls", value: yesNo(getByPath(video, "audio_enabled", false)) },
            { label: "Audio file playback", value: yesNo(getByPath(state.forms, "audioPlayback.enabled", true)) },
            { label: "Voice-call recording", value: yesNo(getByPath(state.forms, "speech.voice_training_capture_enabled", false)) },
            { label: "Safety recording", value: yesNo(getByPath(video, "silent_recording_enabled", false)) },
            { label: "Location recording", value: yesNo(getByPath(video, "location_recording_enabled", false)) },
            { label: "Phone background mode", value: yesNo(getByPath(video, "background_mode_enabled", false)) },
            { label: "Wait Until I Finish Talking", value: yesNo(getByPath(video, "wuift_enabled", true)) },
            { label: "Received video recording", value: yesNo(getByPath(video, "record_my_video", false)) },
            { label: "Computer microphone", value: yesNo(getByPath(video, "audio_microphone", false)) },
            { label: "Computer audio passthrough", value: yesNo(getByPath(video, "audio_speaker_loopback", false)) },
            { label: "Screen capture allowed", value: yesNo(getByPath(video, "remote_desktop.enabled", false)) },
            { label: "Screen sending allowed", value: yesNo(getByPath(video, "remote_desktop.send_screen", false)) },
            { label: "Screen call source selected", value: yesNo(getByPath(video, "outbound_remote_desktop", false)) },
            { label: "Webcam source", value: yesNo(getByPath(video, "outbound_camera", false)) },
            { label: "API video input", value: yesNo(getByPath(video, "outbound_api", false)) },
            { label: "Video file playback", value: yesNo(getByPath(video, "outbound_video_file", false)) },
            { label: "Spoken AI replies", value: yesNo(getByPath(video, "ai_audio_replies_enabled", true)) },
            { label: "AutoYou Agents in call audio", value: getByPath(video, "disable_autoyou_agents", false) ? "Disabled" : "Allowed" },
            { label: "Remote Desktop control", value: yesNo(getByPath(video, "remote_desktop.control_enabled", false)) },
            { label: "Game mode", value: yesNo(getByPath(video, "remote_desktop.game_enabled", false)) },
            { label: "Chat and event memory", value: yesNo(getByPath(state.forms, "aiAgent.record_messages_in_database", true)) },
            { label: "AI Agent developer API on the home network", value: aiApiSaved ? (machineOnHomeNetwork ? "Open on port " + aiApiPort : "On, but this computer is local-only") : "Off" },
            { label: "Paired browser role", value: prettyLabel(getByPath(state.forms, "page.remote_access_role", "editor")) },
            { label: "Admin website shared", value: yesNo(getByPath(state.forms, "page.admin_frontend_enabled", false)) },
            { label: "Assistant mode (wake word)", value: assistantState().status ? (assistantState().status.enabled ? "On" : "Off") : "Loading" }
        ]);
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Permissions</h1><p>Decide what paired devices can see, hear, and control on this computer.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh status", "ops-refresh", "secondary", "refresh") + button("Open Video & Calls", "nav:video", "ghost", "video") + "</div></div>" + accessNote + "<div class=\"ayu-grid-2\">" + panel("Calls and audio", "Microphone capture, computer audio, transcription, voice recording, safety recording, and location.", localOnly(audioPermissions)) + panel("Video and recording", "Camera, video sources and recordings.", localOnly(videoPermissions)) + "</div>" + panel("Remote Desktop", "Share your screen and choose who can control the computer during Meet.", localOnly(desktopPermissions)) + "<div class=\"ayu-grid-2\">" + panel("Chat memory and developer access", "Chat retention, and whether developer tools on the home network may use the AI Agent's own API.", localOnly(dataPermissions)) + panel("Paired browser access", "Set the remote web role and decide whether paired devices may open this computer's Admin website.", localOnly(webAccess)) + "</div>" + assistantPermissionsPanel() + "<div class=\"ayu-grid-2\">" + panel("Where recordings and chat history are saved", "Resolved locations on this computer, including saved chat transcripts and the event memory database.", storagePaths) + panel("Current permission status", "A quick readout of the settings above.", statusMarkup) + "</div></div>";
    }

    function renderVideoScreen() {
        var datachannel = state.operations.datachannel || {};
        var opsErrors = state.operations.errors || {};
        var capabilityPayload = state.operations.webrtcCapabilities || {};
        var capabilities = getByPath(capabilityPayload, "capabilities", {});
        var videoCaps = getByPath(capabilities, "video", {});
        var audioCaps = getByPath(capabilities, "audio", {});
        var remoteCaps = getByPath(capabilities, "remote_desktop", {});
        var outboundCaps = getByPath(capabilities, "outbound_video", {});
        var videoFileCaps = getByPath(outboundCaps, "available_sources.video_file", {});
        var recordingPaths = getByPath(state.bootstrap, "metadata.recording_paths", {});
        var defaultSafetyRecordingDir = firstNonBlank([getByPath(recordingPaths, "safety_recording.default_dir", "")], "AutoYou default safety-recordings folder");
        var defaultVideoRecordingDir = firstNonBlank([getByPath(recordingPaths, "video_recording.default_dir", "")], "AutoYou default video-recordings folder");
        var resolvedSafetyRecordingDir = firstNonBlank([
            getByPath(recordingPaths, "safety_recording.resolved_dir", ""),
            getByPath(audioCaps, "silent_recording.recording_dir", "")
        ], defaultSafetyRecordingDir);
        var resolvedVideoRecordingDir = firstNonBlank([
            getByPath(recordingPaths, "video_recording.resolved_dir", ""),
            getByPath(videoCaps, "recording_dir", "")
        ], defaultVideoRecordingDir);
        var voiceTrainingDir = firstNonBlank([
            getByPath(recordingPaths, "voice_training.active_dir", ""),
            getByPath(recordingPaths, "voice_training.default_dir", "")
        ], "Unknown");
        var capabilityError = opsErrors.webrtcCapabilities
            ? "<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(opsErrors.webrtcCapabilities) + "</div>"
            : "";
        var configuredAudioSource = String(getByPath(state.forms, "videoCall.input_audio_source", "default") || "default");
        var audioDevicesInfo = getByPath(state.operations, "audioDevices", {});
        var audioDevicesPayload = getByPath(audioDevicesInfo, "devices", []);
        var audioDeviceOptions = [
            { value: "default", label: "System default microphone (recommended)" }
        ];
        if (Array.isArray(audioDevicesPayload)) {
            audioDevicesPayload.forEach(function (dev) {
                var deviceValue = String(dev.selector || dev.id);
                if (configuredAudioSource === String(dev.id)) {
                    deviceValue = configuredAudioSource;
                }
                var deviceLabel = dev.name || ("Microphone " + dev.id);
                if (dev.available === false) {
                    deviceLabel += " - unavailable";
                }
                audioDeviceOptions.push({
                    value: deviceValue,
                    label: deviceLabel
                });
            });
        }
        if (configuredAudioSource !== "default" && !audioDeviceOptions.some(function (option) { return String(option.value) === configuredAudioSource; })) {
            audioDeviceOptions.push({ value: configuredAudioSource, label: configuredAudioSource + " - previously selected, unavailable" });
        }
        var videoFilesPayload = getByPath(state.operations, "videoFiles.files", []);
        var videoFileOptions = [
            { value: "", label: "-- Type path manually or choose a file --" }
        ];
        if (Array.isArray(videoFilesPayload)) {
            videoFilesPayload.forEach(function (f) {
                videoFileOptions.push({
                    value: f.path,
                    label: f.name + " (" + Math.round(f.size_bytes / 1024 / 1024 * 10) / 10 + " MB)"
                });
            });
        }
        var cameraDevicesPayload = getByPath(state.operations, "cameraDevices.devices", []);
        var cameraDeviceOptions = [];
        if (Array.isArray(cameraDevicesPayload) && cameraDevicesPayload.length > 0) {
            cameraDevicesPayload.forEach(function (dev) {
                var cameraLabel = dev.name || ("Camera - capture index " + dev.id);
                if (dev.available === false || dev.probe_status === "not_available" || dev.probe_status === "runtime_unavailable") {
                    cameraLabel += " - unavailable";
                } else if (dev.probe_status === "not_probed") {
                    cameraLabel += " - not checked";
                }
                cameraDeviceOptions.push({
                    value: String(dev.id),
                    label: cameraLabel
                });
            });
        }
        var configuredCameraId = String(getByPath(state.forms, "videoCall.camera_device_id", 0));
        var configuredCameraDevice = cameraDevicesPayload.find(function (dev) {
            return String(dev && dev.id) === configuredCameraId;
        });
        var cameraProbePerformed = Boolean(getByPath(state.operations, "cameraDevices.probe_enabled", false));
        var anyWebcamDetected = cameraDevicesPayload.some(function (dev) { return dev && dev.available === true; });
        var noWebcamDetected = cameraProbePerformed && !anyWebcamDetected;
        var cameraReadyLabel = configuredCameraDevice && configuredCameraDevice.available === true
            ? "Yes"
            : configuredCameraDevice && configuredCameraDevice.available === false
                ? "No webcam found"
                : "Not checked - select Refresh devices";
        if (!cameraDeviceOptions.some(function (option) { return String(option.value) === configuredCameraId; })) {
            cameraDeviceOptions.push({ value: configuredCameraId, label: "Configured camera - capture index " + configuredCameraId + " - unavailable" });
        }
        var monitorDevicesPayload = getByPath(state.operations, "monitors.devices", []);
        var configuredMonitorId = String(getByPath(state.forms, "videoCall.remote_desktop.monitor_id", 0));
        var monitorDeviceOptions = [];
        if (Array.isArray(monitorDevicesPayload)) {
            monitorDevicesPayload.forEach(function (monitor) {
                var monitorLabel = monitor.name || ("Display " + monitor.id);
                if (monitor.available === false && monitorLabel.toLowerCase().indexOf("unavailable") === -1) {
                    monitorLabel += " - unavailable";
                }
                monitorDeviceOptions.push({ value: String(monitor.id), label: monitorLabel });
            });
        }
        if (!monitorDeviceOptions.some(function (option) { return String(option.value) === configuredMonitorId; })) {
            monitorDeviceOptions.push({ value: configuredMonitorId, label: "Configured display " + configuredMonitorId + " - unavailable" });
        }
        var audioMixer = getByPath(audioCaps, "mixer", {});
        var mixerSources = getByPath(audioMixer, "sources", []);
        if (!Array.isArray(mixerSources)) {
            mixerSources = [];
        }
        var loopbackAvailable = getByPath(audioCaps, "loopback_available", getByPath(audioDevicesInfo, "loopback_available", null));
        var loopbackReason = firstNonBlank([
            getByPath(audioCaps, "loopback_reason", ""),
            getByPath(audioDevicesInfo, "loopback_reason", "")
        ], "No compatible computer-sound loopback input was found.");
        var optionLabel = function (options, value, fallback) {
            var normalized = String(value == null ? "" : value);
            var option = (options || []).find(function (item) { return String(item.value) === normalized; });
            return option ? option.label : (fallback || normalized || "Default");
        };
        var selectedAudioSourceLabel = function () {
            return optionLabel(audioDeviceOptions, getByPath(audioCaps, "input_audio_source", getByPath(state.forms, "videoCall.input_audio_source", "default")), "Default microphone");
        };
        var selectedAudioSources = getByPath(audioCaps, "audio_sources", []);
        if (!Array.isArray(selectedAudioSources)) {
            selectedAudioSources = [];
        }
        var audioSourceLabel = function (value) {
            var id = String(value || "").toLowerCase();
            if (id === "microphone" || id.indexOf("microphone:") === 0) {
                return "Computer microphone";
            }
            if (id === "speaker_loopback" || id === "desktop_loopback") {
                return "Computer sound";
            }
            if (id === "ai_replies") {
                return "Spoken AI replies";
            }
            return prettyLabel(value || "audio");
        };
        var audioOutputModeLabel = function (value) {
            var id = String(value || "").toLowerCase();
            if (!id || id === "none") {
                return "None";
            }
            if (id === "mixed") {
                return "Mixed";
            }
            return audioSourceLabel(id);
        };
        var outboundSourceLabel = function (value) {
            var labels = {
                remote_desktop: "Remote Desktop",
                api: "Realtime API frames",
                realtime_api: "Realtime API frames",
                video_file: "Video file",
                camera: "Webcam / Camera",
                stitched: "Screen + webcam",
                none: "Off"
            };
            return labels[String(value || "")] || prettyLabel(value || "remote_desktop");
        };
        var mixerSourceLabel = function (source) {
            var label = String(getByPath(source, "label", "") || "").trim();
            if (label) {
                return label;
            }
            var id = String(getByPath(source, "id", "") || "").toLowerCase();
            var kind = String(getByPath(source, "kind", "") || "").toLowerCase();
            if (kind === "capture" || id.indexOf("capture") !== -1) {
                return "Computer audio";
            }
            if (kind === "playback" || id.indexOf("playback") !== -1 || id.indexOf("tts") !== -1) {
                return "Speech playback";
            }
            return "Audio source";
        };
        var mixerSourceDetail = function (source) {
            var id = String(getByPath(source, "id", "") || "").toLowerCase();
            var kind = String(getByPath(source, "kind", "") || "").toLowerCase();
            if (id === "microphone" || id.indexOf("microphone:") === 0) {
                return selectedAudioSourceLabel();
            }
            if (id === "speaker_loopback" || id === "desktop_loopback") {
                return "Default speaker output";
            }
            if (id === "ai_replies" || kind === "assistant") {
                return "Replies from AutoYou";
            }
            if (kind === "capture" || id.indexOf("capture") !== -1) {
                return "Selected computer audio";
            }
            return prettyLabel(kind || "audio");
        };
        var renderCallSourceList = function () {
            var rows = [];
            if (mixerSources.length) {
                mixerSources.forEach(function (source) {
                    var sourceState = String(getByPath(source, "state", getByPath(source, "active", false) ? "active" : (getByPath(source, "enabled", true) === false ? "off" : "ready")));
                    var sourceId = String(getByPath(source, "id", "") || "").toLowerCase();
                    var sourceReason = firstNonBlank([
                        getByPath(source, "reason", ""),
                        getByPath(source, "capture.last_error", "")
                    ], "");
                    if (sourceId === "speaker_loopback" && sourceState !== "active" && loopbackAvailable === false) {
                        sourceState = "unavailable";
                        sourceReason = sourceReason || loopbackReason;
                    }
                    var sourceLabel = mixerSourceLabel(source);
                    if (sourceId === "speaker_loopback" && sourceState === "unavailable") {
                        sourceLabel = "Computer sound unavailable.";
                    }
                    var tone = sourceState === "active" ? "green" : (sourceState === "retrying" ? "amber" : (sourceState === "unavailable" ? "red" : (sourceState === "ready" ? "blue" : "gray")));
                    rows.push({
                        label: sourceLabel,
                        detail: sourceReason || mixerSourceDetail(source),
                        badge: badge(prettyLabel(sourceState), tone)
                    });
                });
            } else {
                var speechReady = Boolean(getByPath(audioCaps, "enabled", false) && getByPath(audioCaps, "tts_available", false));
                var captureReady = Boolean(getByPath(audioCaps, "capture_audio", false));
                rows.push({ label: "Speech playback", detail: "Replies and played audio", badge: badge(speechReady ? "Active" : "Ready", speechReady ? "green" : "blue") });
                rows.push({ label: "Computer audio", detail: selectedAudioSources.length ? selectedAudioSources.map(audioSourceLabel).join(" + ") : "None", badge: badge(captureReady ? "Active" : "Off", captureReady ? "green" : "gray") });
            }
            var outboundSource = getByPath(outboundCaps, "source", getByPath(state.forms, "videoCall.outbound_source", "remote_desktop"));
            var outboundActive = Boolean(getByPath(outboundCaps, "enabled", false));
            var outboundDegraded = Boolean(getByPath(outboundCaps, "degraded", false));
            var outboundRuntimeStatus = String(getByPath(outboundCaps, "runtime_status", outboundActive ? "ready" : "off"));
            var activeOutboundSources = getByPath(outboundCaps, "active_sources", []);
            if (!Array.isArray(activeOutboundSources)) {
                activeOutboundSources = [];
            }
            rows.push({
                label: "Computer video",
                detail: outboundActive
                    ? activeOutboundSources.map(outboundSourceLabel).join(" + ") || outboundSourceLabel(outboundSource)
                    : "No selected source is available",
                badge: badge(
                    outboundDegraded ? "Partial" : prettyLabel(outboundRuntimeStatus),
                    outboundDegraded || outboundRuntimeStatus === "starting" ? "amber" : (outboundRuntimeStatus === "streaming" ? "green" : (outboundActive ? "blue" : "gray"))
                )
            });
            var selfCameraReady = Boolean(getByPath(videoCaps, "receive_enabled", false));
            rows.push({
                label: "Self camera",
                detail: getByPath(videoCaps, "record_my_video", false) ? "Received and recorded" : "Received from phone",
                badge: badge(selfCameraReady ? "Ready" : "Off", selfCameraReady ? "blue" : "gray")
            });
            return "<div class=\"ayu-list\">" + rows.map(function (row) {
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(row.label) + "</strong><small>" + escapeHtml(row.detail) + "</small></div><div class=\"ayu-inline-actions\">" + row.badge + "</div></div>";
            }).join("") + "</div><div class=\"ayu-soft-divider\"></div>" + renderStatusRows([
                { label: "Audio sent to phones", value: audioOutputModeLabel(getByPath(audioCaps, "output_mode", "playback")) },
                { label: "Mixed audio", value: yesNo(getByPath(audioMixer, "enabled", false)) },
                { label: "Connected clients", value: String(getByPath(datachannel, "connected_clients", getByPath(datachannel, "active_sessions", 0))) }
            ]) + "<div class=\"ayu-inline-actions\">" + button("Refresh status", "ops-refresh", "secondary", "refresh", "sm") + "</div>";
        };
        var callSourcesMarkup = renderCallSourceList();
        var selectedOutboundSources = getByPath(outboundCaps, "sources", getByPath(state.forms, "videoCall.outbound_sources", []));
        if (!Array.isArray(selectedOutboundSources)) {
            selectedOutboundSources = [];
        }
        var activeOutboundSources = getByPath(outboundCaps, "active_sources", []);
        if (!Array.isArray(activeOutboundSources)) {
            activeOutboundSources = [];
        }
        var unavailableOutboundSources = getByPath(outboundCaps, "unavailable_sources", []);
        if (!Array.isArray(unavailableOutboundSources)) {
            unavailableOutboundSources = [];
        }
        var selectedOutboundSource = getByPath(outboundCaps, "configured_source", getByPath(outboundCaps, "source", getByPath(state.forms, "videoCall.outbound_source", "remote_desktop")));
        var wantsRemoteDesktop = asBoolean(
            getByPath(state.forms, "videoCall.outbound_remote_desktop", selectedOutboundSources.indexOf("remote_desktop") !== -1 || String(selectedOutboundSource || "") === "remote_desktop"),
            false
        );
        var remoteDesktopReady = Boolean(getByPath(remoteCaps, "enabled", false));
        var remoteAgentInstalled = Boolean(getByPath(remoteCaps, "agent_installed", false));
        var remoteTrackAvailable = Boolean(getByPath(remoteCaps, "track_available", false));
        var remoteSettingEnabled = asBoolean(getByPath(state.forms, "videoCall.remote_desktop.enabled", true), true);
        var remoteScreenSending = asBoolean(getByPath(state.forms, "videoCall.remote_desktop.send_screen", true), true);
        var remoteSettingsActive = wantsRemoteDesktop && remoteSettingEnabled && remoteScreenSending;
        var remoteControlConfigured = asBoolean(getByPath(state.forms, "videoCall.remote_desktop.control_enabled", false), false);
        var remoteControlAvailable = Boolean(getByPath(remoteCaps, "control_available", false));
        var remoteControlEnabled = Boolean(getByPath(remoteCaps, "control_enabled", false));
        var remoteQuality = String(getByPath(remoteCaps, "quality", getByPath(state.forms, "videoCall.remote_desktop.quality", "high")) || "high");
        var remoteAdvice = !remoteSettingEnabled
            ? "Turn on Remote Desktop for video calls, save, then refresh."
            : (!remoteScreenSending
                ? "Turn on screen sharing, save, then refresh."
                : (!remoteTrackAvailable
                    ? "The screen stream is not available in this runtime yet."
                    : "The selected screen source is available."));
        var remoteDesktopNudge = wantsRemoteDesktop
            ? "<div class=\"ayu-note ayu-note-" + (remoteDesktopReady ? "green" : "amber") + "\"><strong>" + escapeHtml(remoteDesktopReady ? "Native desktop video is ready." : "Desktop video is not ready.") + "</strong><p style=\"margin:6px 0 0;\">" + escapeHtml(remoteDesktopReady ? "Phones can show this computer's screen directly in the video call; the optional Remote Desktop app does not need to be open." : "Phones will show the camera placeholder until the screen source is ready. " + remoteAdvice) + "</p></div>"
            : "<div class=\"ayu-note\"><strong>Remote Desktop is not the selected video source.</strong><p style=\"margin:6px 0 0;\">Choose Remote Desktop above if phones should see this computer's screen.</p></div>";
        var micShareSelected = asBoolean(getByPath(state.forms, "videoCall.audio_microphone", false), false);
        var cameraShareSelected = asBoolean(getByPath(state.forms, "videoCall.outbound_camera", false), false);
        var apiShareSelected = asBoolean(getByPath(state.forms, "videoCall.outbound_api", false), false);
        var videoFileSelected = asBoolean(getByPath(state.forms, "videoCall.outbound_video_file", false), false);
        var videoFilePath = String(getByPath(state.forms, "videoCall.video_file.path", "") || "").trim();
        var videoFileLoop = asBoolean(getByPath(state.forms, "videoCall.video_file.loop", true), true);
        var apiSourceId = String(getByPath(state.forms, "videoCall.api_video_source_id", "default") || "default").trim() || "default";
        var videoFileExists = Boolean(getByPath(videoFileCaps, "file_exists", false));
        var videoFilePlaying = Boolean(getByPath(videoFileCaps, "status.playing", false));
        var videoFilePaused = Boolean(getByPath(videoFileCaps, "status.paused", false));
        var videoFileEnded = Boolean(getByPath(videoFileCaps, "status.ended", false));
        var videoUpload = state.videoFileUpload || {};
        var videoUploadStatus = String(videoUpload.status || "idle");
        var videoUploadBusy = videoUploadStatus === "uploading";
        var videoUploadFailed = videoUploadStatus === "failed";
        var videoUploadDone = videoUploadStatus === "uploaded";
        var videoUploadProgress = Number(videoUpload.progress);
        var videoUploadHasProgress = Number.isFinite(videoUploadProgress);
        var videoUploadPath = String(videoUpload.serverPath || "").trim();
        var videoUploadFileName = String(videoUpload.fileName || "").trim();
        var videoUploadVisible = Boolean(videoUploadBusy || videoUploadFailed || videoUploadDone || videoUploadFileName || videoUploadPath);
        var videoUploadStatusLabel = videoUploadBusy
            ? (videoUploadHasProgress ? ("Uploading " + Math.round(videoUploadProgress) + "%") : "Uploading")
            : (videoUploadDone ? "Uploaded" : (videoUploadFailed ? "Failed" : "Ready"));
        var videoUploadTone = videoUploadFailed ? "red" : (videoUploadDone ? "green" : (videoUploadBusy ? "blue" : "gray"));
        var videoUploadDetail = videoUploadFileName
            ? videoUploadFileName + (Number(videoUpload.fileSize || 0) > 0 ? " (" + formatByteSize(videoUpload.fileSize) + ")" : "")
            : "No browser file selected";
        var videoUploadProgressMarkup = (videoUploadBusy || videoUploadDone || videoUploadFailed)
            ? renderProgressTrack(videoUploadDone ? 100 : (videoUploadHasProgress ? videoUploadProgress : 0), videoUploadFailed ? "failed" : "")
            : "";
        var videoUploadStatusMarkup = videoUploadVisible
            ? "<div class=\"ayu-video-upload-status ayu-video-upload-" + escapeHtml(videoUploadTone) + "\"><div class=\"ayu-video-upload-head\"><div><strong>Browser upload</strong><small>Uploads from the current browser into this AutoYou server.</small></div>" + badge(videoUploadStatusLabel, videoUploadTone) + "</div>" + videoUploadProgressMarkup + renderStatusRows([
                { label: "Selected browser file", value: videoUploadDetail },
                { label: "Saved server path", value: videoUploadPath || "No server path set", mono: true },
                { label: "Upload result", value: videoUploadFailed ? (videoUpload.error || "Upload failed") : (videoUploadDone ? "Config updated with uploaded path" : (videoUploadBusy ? "Copying file to server" : "Waiting for a file")) }
            ]) + "</div>"
            : "";
        var recordMyVideoSelected = asBoolean(getByPath(state.forms, "videoCall.record_my_video", false), false);
        var imagesModeSelected = String(getByPath(state.forms, "videoCall.recording_mode", "video")) === "images";
        var safetyRecordingSelected = asBoolean(getByPath(state.forms, "videoCall.silent_recording_enabled", false), false);
        var callPolicyNote = "<div class=\"ayu-note ayu-note-blue\"><strong>Permission controls moved.</strong> Call availability, audio capture, recording, location, screen sharing, and remote control are now managed in Permissions. This page keeps the computer's device, source, quality, and storage settings.</div>";
        var videoSettingsMarkup = callPolicyNote
            + field("Microphone device", select("videoCall.input_audio_source", audioDeviceOptions), "This device is used when Permissions allows the computer microphone to be shared.")
            + (loopbackAvailable === false ? "<div class=\"ayu-note ayu-note-red\"><strong>Computer sound unavailable.</strong><p style=\"margin:6px 0 0;\">" + escapeHtml(loopbackReason) + " Install a supported loopback audio device, then select Refresh devices.</p></div>" : "")
            + "<div class=\"ayu-inline-actions\">" + button("Save device settings", "save-video-call", "primary", "save") + "</div>";
        var recordingSettingsMarkup = ""
            + field("Recording format", select("videoCall.recording_mode", [
                { value: "video", label: "Video file" },
                { value: "images", label: "Images every X seconds" }
            ]), "Video recording can be enabled in Permissions. Images mode saves JPEG snapshots on the interval below.")
            + field("Image interval seconds", input("videoCall.image_interval_seconds", { type: "number", placeholder: "5", extraAttrs: "min=\"1\" max=\"3600\" step=\"1\"" }), "Used only when recording format is Images.")
            + field("Video recording location", input("videoCall.recording_dir", { placeholder: defaultVideoRecordingDir }), "Leave blank to use: " + defaultVideoRecordingDir)
            + field("Safety recording location", input("videoCall.silent_recording_dir", { placeholder: defaultSafetyRecordingDir }), "Leave blank to use: " + defaultSafetyRecordingDir)
            + field("Safety recording batch seconds", input("videoCall.silent_recording_batch_seconds", { type: "number", placeholder: "3599", extraAttrs: "min=\"1\" max=\"3599\" step=\"1\"" }), "Each WAV file rotates before one hour to avoid large in-memory batches.")
            + "<div class=\"ayu-soft-divider\"></div>"
            + renderStatusRows([
                { label: "Safety folder", value: resolvedSafetyRecordingDir, mono: true },
                { label: "Video folder", value: resolvedVideoRecordingDir, mono: true },
                { label: "Voice training folder", value: voiceTrainingDir, mono: true }
            ])
            + "<div class=\"ayu-inline-actions\">" + button("Save device and storage settings", "save-video-call", "primary", "save") + button("Refresh status", "ops-refresh", "secondary", "refresh", "sm") + "</div>";
        var outboundSettingsMarkup = field("Realtime video source id", input("videoCall.api_video_source_id", { placeholder: "default" }), "Used by API-pushed JPEG frames when Realtime video input is enabled in Permissions.")
            + field("Server video file", select("videoCall.video_file.path", videoFileOptions), "Choose a file already uploaded to this AutoYou server, or type its path below.")
            + field("Server path", input("videoCall.video_file.path", { placeholder: "Absolute path on this computer" }), "Use a file path that already exists on this computer.")
            + checkbox("videoCall.video_file.loop", "Loop video", "Restart the video automatically when it reaches the end.")
            + "<input class=\"ayu-file-input\" type=\"file\" accept=\"video/*\" data-role=\"video-file-input\" tabindex=\"-1\" aria-hidden=\"true\">"
            + "<div class=\"ayu-inline-actions\">" + button("Upload from browser", "video-file-select", "secondary", "upload", "sm") + button("Play", "video-file-play", "primary", "play", "sm") + button("Pause", "video-file-pause", "secondary", "pause", "sm") + button("Restart", "video-file-restart", "ghost", "refresh", "sm") + "</div>"
            + videoUploadStatusMarkup
            + (videoFileSelected && !videoFileExists
                ? "<div class=\"ayu-note ayu-note-amber\"><strong>Video file is not ready.</strong><p style=\"margin:6px 0 0;\">Upload from this browser, choose an uploaded server file, or enter a path that exists on the server, then save.</p></div>"
                : "")
            + renderStatusRows([
                { label: "File exists", value: yesNo(videoFileExists) },
                { label: "Loop", value: yesNo(videoFileLoop) },
                { label: "Playback", value: videoFilePlaying ? "Playing" : (videoFilePaused ? "Paused" : (videoFileEnded ? "Ended" : "Not started")) },
                { label: "API frames", value: apiShareSelected ? apiSourceId : "Off" }
            ])
            + "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Audio file playback</h3>"
            + field("Server audio file path", input("liveOps.playback_file_path", { placeholder: "/absolute/path/to/file.mp3" }), "Use a server-local audio file path. Allow audio file playback in Permissions, then choose a connected client and start playback from Messaging.")
            + (noWebcamDetected
                ? "<div class=\"ayu-note ayu-note-amber\"><strong>No webcam found.</strong><p style=\"margin:6px 0 0;\">Calls show the screen only  -  the webcam pane stays hidden until a camera is connected. Connect a webcam and select Refresh devices, or turn this off.</p></div>"
                : "")
            + field("Webcam / Camera device", select("videoCall.camera_device_id", cameraDeviceOptions, noWebcamDetected ? "disabled" : ""), noWebcamDetected ? "Connect a webcam, then select Refresh devices to choose it." : "The selected camera is used when Permissions allows webcam sharing.")
            + renderStatusRows([
                { label: "Selected sources", value: selectedOutboundSources.length ? selectedOutboundSources.map(outboundSourceLabel).join(", ") : "None" },
                { label: "Ready to send", value: activeOutboundSources.length ? activeOutboundSources.map(outboundSourceLabel).join(", ") : "None" },
                { label: "Unavailable", value: unavailableOutboundSources.length ? unavailableOutboundSources.map(outboundSourceLabel).join(", ") : "None" },
                { label: "Phone video state", value: getByPath(outboundCaps, "degraded", false) ? "Partially ready" : prettyLabel(getByPath(outboundCaps, "runtime_status", getByPath(outboundCaps, "enabled", false) ? "ready" : "off")) },
                { label: "Webcam ready", value: cameraReadyLabel },
                { label: "Screen ready", value: yesNo(getByPath(outboundCaps, "available_sources.remote_desktop.enabled", false)) }
            ])
            + "<div class=\"ayu-inline-actions\">" + button("Save source", "save-video-call", "primary", "save") + button("Refresh status", "ops-refresh", "secondary", "refresh", "sm") + "</div>";
        var secureDesktop = getByPath(remoteCaps, "secure_desktop", {}) || {};
        var secureDesktopSupported = Boolean(getByPath(secureDesktop, "supported", false));
        var secureDesktopInstalled = Boolean(getByPath(secureDesktop, "installed", false));
        var secureDesktopReachable = getByPath(secureDesktop, "reachable", null);
        var secureDesktopLocked = getByPath(secureDesktop, "locked", null);
        var keepAwakeStatus = getByPath(remoteCaps, "keep_awake", {}) || {};
        var keepAwakeSupported = Boolean(getByPath(keepAwakeStatus, "supported", false));
        var secureDesktopLabel = !secureDesktopInstalled
            ? "Not installed"
            : (secureDesktopReachable === true ? "Ready" : (secureDesktopReachable === false ? "Installed, not responding" : "Installed"));
        var lockScreenMarkup = "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Locked screen</h3>"
            + (secureDesktopSupported
                ? "<div class=\"ayu-note ayu-note-" + (secureDesktopInstalled && secureDesktopReachable !== false ? "green" : "amber") + "\"><strong>" + escapeHtml(secureDesktopInstalled ? "Lock screen helper: " + secureDesktopLabel + "." : "Unlock this computer remotely.") + "</strong><p style=\"margin:6px 0 0;\">" + escapeHtml(secureDesktopInstalled
                    ? "While Windows is locked or showing a UAC prompt, AutoYou sends the screen and your taps and typing through the AutoYou Secure Desktop Helper service, so you can type your password from your phone or another computer. Ctrl+Alt+Del from the keyboard toolbar is sent as the real Windows sign-in key."
                    : "Windows keeps the lock screen and UAC prompts on a protected screen that normal apps can't see or type into. Install the AutoYou Secure Desktop Helper (a small Windows service, like TeamViewer's) so paired devices can see that screen and type your password. Installing shows a Windows admin prompt on this computer, so do it while you are at it.") + "</p></div>"
                    + renderStatusRows([
                        { label: "Lock screen helper", value: secureDesktopLabel },
                        { label: "Screen right now", value: secureDesktopLocked === true ? "Locked" : (secureDesktopLocked === false ? "Unlocked" : "Unknown") }
                    ])
                    + "<div class=\"ayu-inline-actions\">" + button(secureDesktopInstalled ? "Reinstall lock screen helper" : "Install lock screen helper", "secure-desktop-install", secureDesktopInstalled ? "secondary" : "primary", "shield", "sm") + button("Check helper", "secure-desktop-check", "ghost", "refresh", "sm") + "</div>"
                : "<div class=\"ayu-note ayu-note-blue\">On macOS, give AutoYou Accessibility and Screen Recording permission in System Settings > Privacy & Security so the lock screen can be seen and typed into. On any computer, the option below stops it locking itself in the first place.</div>")
            + field("Keep this computer awake", select("videoCall.remote_desktop.keep_awake", [
                { value: "off", label: "Off - follow this computer's sleep and lock settings" },
                { value: "in_use", label: "While the screen is shared or controlled" },
                { value: "always", label: "Always, while AutoYou Server is running" }
            ], keepAwakeSupported ? "" : "disabled"), keepAwakeSupported
                ? "Stops the display from sleeping and resets the idle timer, so this computer doesn't lock itself for inactivity. It can't unlock a computer that is already locked. Status: " + (getByPath(keepAwakeStatus, "active", false) ? "keeping awake now." : "not active right now.")
                : "Not available on this host.");
        var remoteSettingsMarkup = remoteDesktopNudge
            + "<div class=\"ayu-note ayu-note-blue\">Screen sharing, Remote Desktop control, and game mode are controlled in Permissions.</div>"
            + field("Camera / file placement", select("videoCall.composite.layout", [
                { value: "grid", label: "Equal tiles" },
                { value: "below", label: "Below screen" },
                { value: "beside", label: "Beside screen" }
            ]), "Below screen gives the desktop the full video width, with smaller sources in a separate row underneath. Beside screen places them in a small column to the right. Resume screen control after changing the layout during a call.")
            + field("Camera / file size (%)", input("videoCall.composite.secondary_size_percent", { type: "number", placeholder: "25", extraAttrs: "min=\"10\" max=\"50\" step=\"1\"" }), "For Below screen and Beside screen: maximum width and height relative to the desktop image, from 10 to 50 percent. Includes camera, video file, and realtime video input. The entire image stays visible. Save to apply to active calls.")
            + field("Display / monitor", select("videoCall.remote_desktop.monitor_id", monitorDeviceOptions), "Choose all displays or one physical monitor. Refresh devices after connecting or rearranging displays.")
            + "<div class=\"ayu-grid-2\">"
            + field("Capture quality", select("videoCall.remote_desktop.quality", [
                { value: "low", label: "Low - 960 px, 8 FPS" },
                { value: "balanced", label: "Balanced - 1280 px, 12 FPS" },
                { value: "high", label: "High (recommended) - 1920 px, 20 FPS" },
                { value: "ultra", label: "Ultra - 2560 px, 24 FPS" }
            ]), "Higher settings improve desktop text clarity but use more CPU, GPU, and network bandwidth.")
            + field("Maximum video bitrate (kbps)", input("videoCall.remote_desktop.bitrate_kbps", { type: "number", placeholder: "1500", extraAttrs: "min=\"250\" max=\"3000\" step=\"50\"" }), "Applies to active desktop tracks. An existing connection may need one reconnect when increasing above 1500 kbps.")
            + "</div>"
            + field("Game buttons", input("videoCall.remote_desktop.game_buttons", { placeholder: "A:action_a, B:action_b" }), "Up to four comma-separated Label:button_name controls on iOS and Android. Labels are 1-12 characters without commas or colons. Leave empty for joystick only. Names use letters, digits, underscore, dot, or hyphen and must start with a letter.")
            + "<div class=\"ayu-remote-desktop-runtime ayu-note ayu-note-" + (remoteControlEnabled ? "green" : (remoteControlConfigured && !remoteControlAvailable ? "red" : "blue")) + "\"><strong>" + escapeHtml(remoteControlEnabled ? "Screen control is ready." : (remoteControlConfigured && !remoteControlAvailable ? "Screen control is unavailable on this host." : "Screen viewing is read-only.")) + "</strong><p>" + escapeHtml(remoteControlEnabled ? "iOS and Android provide native full-screen touch, fixed-pointer mode, and game controls. macOS and Windows provide mouse and keyboard; Chrome supports pointer lock. Control pauses when you switch away or leave full screen." : (remoteControlConfigured && remoteControlAvailable ? "Save these settings to enable full-screen input." : "Turn on Control Remote Desktop to permit full-screen input.")) + "</p></div>"
            + renderStatusRows([
                { label: "Shown to phones", value: yesNo(getByPath(remoteCaps, "enabled", false)) },
                { label: "Monitor id", value: String(getByPath(remoteCaps, "monitor_id", getByPath(state.forms, "videoCall.remote_desktop.monitor_id", 0))) },
                { label: "Capture profile", value: prettyLabel(remoteQuality) + " - " + String(getByPath(remoteCaps, "max_width", 1280)) + " px at " + String(getByPath(remoteCaps, "fps", 12)) + " FPS" },
                { label: "Maximum bitrate", value: String(getByPath(remoteCaps, "bitrate_kbps", getByPath(state.forms, "videoCall.remote_desktop.bitrate_kbps", 1500))) + " kbps" },
                { label: "Native control", value: remoteControlEnabled ? "Ready" : (remoteControlConfigured ? (remoteControlAvailable ? "Save to enable" : "Unavailable") : "View only") },
                { label: "Screen stream ready", value: yesNo(remoteTrackAvailable) }
            ])
            + lockScreenMarkup
            + "<div class=\"ayu-inline-actions\">" + button("Save system settings", "save-video-call", "primary", "save") + button("Open Permissions", "nav:permissions", "ghost", "shield", "sm") + (remoteAgentInstalled ? button("Open optional web console", "nav:agents", "ghost", "agents", "sm") : "") + "</div>";
        var capabilityMarkup = capabilityError + renderStatusRows([
            { label: "Video enabled", value: yesNo(getByPath(videoCaps, "enabled", false)) },
            { label: "Receives phone camera", value: yesNo(getByPath(videoCaps, "receive_enabled", false)) },
            { label: "Records received video", value: yesNo(getByPath(videoCaps, "record_my_video", false)) },
            { label: "Audio-only call recording", value: yesNo(getByPath(audioCaps, "audio_only_call_recording.enabled", false)) },
            { label: "Recording mode", value: getByPath(videoCaps, "recording_mode", "video") },
            { label: "Recording format", value: getByPath(videoCaps, "recording_format", "jpeg_frames") },
            { label: "Image interval", value: String(getByPath(videoCaps, "image_interval_seconds", getByPath(state.forms, "videoCall.image_interval_seconds", 5))) + "s" },
            { label: "Recording location", value: getByPath(videoCaps, "recording_dir", getByPath(state.forms, "videoCall.recording_dir", "") || "Default"), mono: true },
            { label: "Records audio calls", value: yesNo(getByPath(state.forms, "speech.voice_training_capture_enabled", false)) },
            { label: "Voice training location", value: voiceTrainingDir, mono: true },
            { label: "Audio enabled", value: yesNo(getByPath(audioCaps, "enabled", false)) },
            { label: "Audio file playback allowed", value: yesNo(getByPath(state.forms, "audioPlayback.enabled", true)) },
            { label: "Background mode", value: yesNo(getByPath(audioCaps, "background_mode.enabled", getByPath(state.forms, "videoCall.background_mode_enabled", false))) },
            { label: "Background audio available", value: yesNo(getByPath(audioCaps, "background_mode.available", false)) },
            { label: "Background audio direction", value: "iOS " + getByPath(audioCaps, "background_mode.ios_client_audio_direction", getByPath(audioCaps, "background_mode.client_audio_direction", "recvonly")) + " / Android " + getByPath(audioCaps, "background_mode.android_client_audio_direction", "inactive") },
            { label: "Background server audio", value: "iOS " + prettyLabel(getByPath(audioCaps, "background_mode.ios_server_audio_output", "quiet_background_audio")) + " / Android " + prettyLabel(getByPath(audioCaps, "background_mode.android_server_audio_output", getByPath(audioCaps, "background_mode.server_audio_output", "none"))) },
            { label: "Safety recording", value: yesNo(getByPath(audioCaps, "silent_recording.enabled", getByPath(state.forms, "videoCall.silent_recording_enabled", false))) },
            { label: "Location recording", value: yesNo(getByPath(capabilities, "location.recording_enabled", getByPath(state.forms, "videoCall.location_recording_enabled", false))) },
            { label: "WUIFT hold-to-finish", value: yesNo(getByPath(audioCaps, "wuift.enabled", getByPath(state.forms, "videoCall.wuift_enabled", true))) },
            { label: "Safety audio direction", value: "Phone " + getByPath(audioCaps, "silent_recording.client_audio_direction", "sendonly") + " / server " + getByPath(audioCaps, "silent_recording.server_audio_direction", "recvonly") },
            { label: "Safety recording batch", value: String(getByPath(audioCaps, "silent_recording.batch_seconds", getByPath(state.forms, "videoCall.silent_recording_batch_seconds", 3599))) + "s" },
            { label: "Safety recording location", value: getByPath(audioCaps, "silent_recording.recording_dir", getByPath(state.forms, "videoCall.silent_recording_dir", "") || "Default"), mono: true },
            { label: "Computer audio sources", value: selectedAudioSources.length ? selectedAudioSources.map(audioSourceLabel).join(", ") : "None" },
            { label: "Microphone source", value: selectedAudioSources.indexOf("microphone") !== -1 ? getByPath(audioCaps, "input_audio_source", "default") : "Not used" },
            { label: "Spoken AI replies", value: yesNo(getByPath(audioCaps, "ai_audio_replies_enabled", true)) },
            { label: "AutoYou Agents disabled", value: yesNo(getByPath(audioCaps, "agents_disabled", getByPath(videoCaps, "disable_autoyou_agents", false))) },
            { label: "Assistant listening", value: yesNo(getByPath(audioCaps, "agent_processing_enabled", false)) },
            { label: "Speech replies ready", value: yesNo(getByPath(audioCaps, "tts_available", false)) },
            { label: "Computer video", value: prettyLabel(getByPath(outboundCaps, "runtime_status", getByPath(outboundCaps, "enabled", false) ? "ready" : "off")) },
            { label: "Computer video sources", value: selectedOutboundSources.length ? selectedOutboundSources.map(outboundSourceLabel).join(", ") : "None" },
            { label: "Connected clients", value: String(getByPath(datachannel, "connected_clients", getByPath(datachannel, "active_sessions", 0))) }
        ]);
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Video & Calls</h1><p>Choose the computer devices, capture profiles, playback inputs, and storage locations used by calls.</p></div><div class=\"ayu-inline-actions\">" + button("Open Permissions", "nav:permissions", "primary", "shield") + button("Refresh devices", "refresh-webrtc-devices", "secondary", "refresh") + button("Live QR connect", "live-pair", "ghost", "qr") + button("Refresh status", "ops-refresh", "ghost", "refresh") + "</div></div><div class=\"ayu-grid-2\">" + panel("Computer audio and video devices", "Select microphones and cameras for computer media sources.", videoSettingsMarkup) + panel("Playback and input sources", "Choose files and source ids for video playback and API-fed frames.", outboundSettingsMarkup) + "</div><div class=\"ayu-grid-2\">" + panel("Display and capture quality", "Choose the monitor, resolution profile, and bitrate for computer screen video.", remoteSettingsMarkup) + panel("Current permission status", "Read-only status from the settings managed in Permissions.", capabilityMarkup) + "</div>" + panel("Current audio mix", "Active computer audio sources and current connection state.", callSourcesMarkup) + panel("Recording folders & format", "Storage locations and file format. Enable recording separately in Permissions.", recordingSettingsMarkup) + "</div>";
    }

    function renderSpeechProviderSettingsBody() {
        var provider = activeTtsProvider();
        var option = findOption(TTS_PROVIDER_OPTIONS, provider, "auto") || TTS_PROVIDER_OPTIONS[0];
        var fields = [field("TTS rate", input("speech.tts_rate", { placeholder: "1.0" }), "Use 1.0 for normal speed. Lower values slow the voice down.")];
        var nativeMarkup = "";
        if (provider === "auto" || provider === "native") {
            var nativeStatus = getByPath(state.speechLibrary, "status.native_tts", {});
            var nativeModels = getByPath(nativeStatus, "models", []);
            if (provider === "auto") {
                fields.push(field("Preferred system voice", select("speech.system_voice", buildSystemVoiceOptions()), "Used when it matches the reply language. Other languages choose their own voice."));
            }
            fields.push(field("TTS language", input("speech.tts_language", { placeholder: "auto" }), "Leave blank or use auto to detect the reply language. A code such as es or ja fixes pronunciation; it does not translate the reply."));
            fields.push(field("Local voice", select("speech.native_voice", buildSimpleOptions(getByPath(nativeStatus, "voices", ["F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5"]), getByPath(state.forms, "speech.native_voice", "F1")))));
            fields.push(field("Automatic model downloads", select("speech.native_auto_download", [{ value: "true", label: "Download as needed" }, { value: "false", label: "Installed only" }]), "The first download needs an internet connection. Installed models work offline."));
            if (Array.isArray(nativeModels) && nativeModels.length) {
                fields.push(field("Native model", select("speech.native_model", nativeModels.map(function (model) { return { value: model.model, label: model.label }; }))));
                nativeMarkup = "<div class=\"ayu-soft-divider\"></div>" + nativeModels.map(function (model) {
                    return "<div class=\"ayu-note\"><strong>" + escapeHtml(model.label) + "</strong><p>Languages: " + escapeHtml(model.languages.join(", ")) + ". Download: " + escapeHtml((model.size_bytes / 1000000).toFixed(0)) + " MB.</p><p>" + escapeHtml(model.license) + " - <a href=\"" + escapeHtml(model.license_url) + "\" target=\"_blank\" rel=\"noopener noreferrer\">Model license</a></p>" + badge(model.installed ? "Installed" : "Available", model.installed ? "green" : "blue") + (!model.installed ? button("Download now", "speech-download-native:" + model.model, "secondary", "plus") : "") + "</div>";
                }).join("");
            }
            nativeMarkup += "<div class=\"ayu-note\">Native speech runtime: " + (nativeStatus.runtime_available ? "available" : "missing from this build") + ". Auto TTS uses a matching installed system voice first. Chinese also uses EmotiVoice when its models are installed. Other languages need an installed system voice or a suitable speech provider.</div>";
        }
        if (provider === "system") {
            fields.push(field("System voice", select("speech.system_voice", buildSystemVoiceOptions()), "Leave empty to use the operating system default voice."));
        } else if (provider === "custom") {
            var customVoice = getByPath(state.speechLibrary, "status.custom_voice", {});
            var customVoices = getByPath(state.speechLibrary, "status.custom_voices", []);
            var ready = Boolean(getByPath(customVoice, "ready", false));
            fields.push("<div class=\"ayu-note ayu-note-" + (ready ? "green" : "amber") + "\">" + escapeHtml(ready ? "Your cloned voice is ready. Its speech carries an inaudible AI-speech watermark." : "Give consent and build your cloned voice in the Voice Training app before using this provider.") + "</div>");
            if (Array.isArray(customVoices) && customVoices.length) {
                fields.push("<div class=\"ayu-list\">" + customVoices.map(function (voice) {
                    var label = getByPath(voice, "display_name", getByPath(voice, "name", "Custom trained voice"));
                    var detail = getByPath(voice, "voice_cloned", false)
                        ? "Cloned from your recordings (Chatterbox, watermarked)"
                        : (getByPath(voice, "legacy_artifact", false)
                            ? "Retired MMS fine-tune; rebuild it as a cloned voice"
                            : "Not ready: " + String(getByPath(voice, "not_ready_reason", "not built")).replace(/_/g, " "));
                    return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(label) + "</strong><small>" + escapeHtml(detail) + "</small></div>" + badge(getByPath(voice, "ready", false) ? "Ready" : "Not ready", getByPath(voice, "ready", false) ? "green" : "amber") + "</div>";
                }).join("") + "</div>");
            }
        } else if (provider === "emotivoice") {
            var emotivoice = getByPath(state.speechLibrary, "status.emotivoice", {});
            var modelsReady = Boolean(getByPath(emotivoice, "models_ready", false));
            var runtimeAvailable = Boolean(getByPath(emotivoice, "runtime_available", getByPath(emotivoice, "runtime_source_ready", true)));
            var dependencies = getByPath(emotivoice, "missing_dependencies", []);
            var downloadSupported = Boolean(getByPath(emotivoice, "download_supported", false));
            var acceleration = getByPath(emotivoice, "acceleration", {});
            var selectedDevice = getByPath(acceleration, "selected_device", "cpu");
            var statusNote = !runtimeAvailable
                ? "The compiled EmotiVoice runtime is not included in this server build. Install a full voice build (connector-full or training-full on Windows), then download its model checkpoints here."
                : (!modelsReady && !downloadSupported
                    ? "The compiled EmotiVoice runtime is installed, but model-download packages are missing. Install a full voice profile to enable downloads."
                : (modelsReady && !dependencies.length
                    ? "EmotiVoice checkpoints and runtime dependencies are ready on this server. Accelerator: " + selectedDevice + "."
                    : "The compiled runtime is installed. Download the checkpoints once, then restart the voice session."));
            fields.push("<div class=\"ayu-note ayu-note-" + (runtimeAvailable && modelsReady && !dependencies.length ? "green" : "amber") + "\">" + escapeHtml(statusNote) + "</div>");
            fields.push(field("Voice speaker", select("speech.emotivoice_speaker", buildSimpleOptions(getByPath(emotivoice, "speaker_ids", []), getByPath(state.forms, "speech.emotivoice_speaker", "8051"))), "Choose a local EmotiVoice speaker ID."));
            fields.push(checkbox("speech.emotivoice_conversation_emotion", "Use emotion from this conversation", "AutoYou reads the current user transcript and reply transiently to choose an expressive style."));
            if (runtimeAvailable && !modelsReady && getByPath(emotivoice, "download_supported", false)) {
                fields.push("<div class=\"ayu-inline-actions\">" + button("Download EmotiVoice models", "speech-download-emotivoice", "primary", "download") + "</div>");
                fields.push("<div class=\"ayu-hint\">Model data will be saved under <code>" + escapeHtml(getByPath(emotivoice, "model_dir", "the configured voice-model workspace")) + "</code>.</div>");
                fields.push("<div class=\"ayu-note ayu-note-amber\">" + escapeHtml(getByPath(emotivoice, "model_license_note", "Review upstream model terms before use.")) + "</div>");
            }
            if (dependencies.length) {
                fields.push("<div class=\"ayu-note ayu-note-amber\">Missing runtime packages: " + escapeHtml(dependencies.join(", ")) + ". Install the full voice profile.</div>");
            }
        } else if (provider === "openai") {
            fields.push(field("OpenAI base URL", input("speech.openai_base_url", { placeholder: "https://api.openai.com/v1" })));
            fields.push(field("OpenAI API key", input("speech.openai_api_key", { placeholder: "Leave blank to keep saved key", type: "password" }), "Only enter a value when rotating or adding the saved key."));
            fields.push(field("OpenAI model", select("speech.openai_model", buildSimpleOptions(getByPath(state.speechLibrary, "status.openai_tts_models", []), getByPath(state.forms, "speech.openai_model", "gpt-4o-mini-tts")))));
            fields.push(field("OpenAI voice", select("speech.openai_voice", buildSimpleOptions(getByPath(state.speechLibrary, "status.openai_tts_voices", []), getByPath(state.forms, "speech.openai_voice", "alloy")))));
            fields.push(field("OpenAI instructions", input("speech.openai_instructions", { placeholder: "Optional voice steering" }), "Optional style guidance for the generated voice."));
        } else if (provider === "azure") {
            fields.push(field("Azure speech key", input("speech.azure_speech_key", { placeholder: "Leave blank to keep saved key", type: "password" }), "Only enter a value when rotating or adding the saved key."));
            fields.push(field("Azure region", input("speech.azure_speech_region", { placeholder: "eastus" })));
            fields.push(field("Azure voice", input("speech.azure_voice", { placeholder: "en-US-AvaMultilingualNeural" })));
            fields.push(field("Azure endpoint ID", input("speech.azure_endpoint_id", { placeholder: "Optional custom endpoint" })));
        }
        var providerNote = provider === "off"
            ? "Text-to-speech is disabled. Speech recognition controls remain available below for calls and voice notes."
            : (provider === "custom"
                ? "Custom cloned voice uses local VITS artifacts prepared by the Voice Training app."
                : (provider === "emotivoice"
                ? "EmotiVoice synthesizes locally through AutoYou's existing call and voice-note audio paths."
                : (provider === "system"
                ? "System speech keeps synthesis fully local to this machine."
                : (provider === "auto" || provider === "native" ? "Speech runs locally. Missing multilingual model data is downloaded when automatic downloads are enabled." : "Cloud text-to-speech stays inactive until you save the selected provider and its credentials."))));
        return renderChoiceCards(TTS_PROVIDER_OPTIONS, provider, "select-tts-provider") + "<div class=\"ayu-note\"><strong>Selected path:</strong> " + escapeHtml(option.label) + ". " + escapeHtml(providerNote) + "</div>" + (fields.length ? ("<div class=\"ayu-grid-2\">" + fields.join("") + "</div>") : "") + "<div class=\"ayu-inline-actions\">" + button("Save speech settings", "save-speech", "primary", "save") + "</div>" + nativeMarkup;
    }

    function renderSpeechRecognitionBody() {
        var statusPayload = state.speechLibrary.status || {};
        var downloads = getByPath(state.speechLibrary, "downloads.jobs", []);
        var models = getByPath(statusPayload, "models", []);
        var installedModels = getByPath(statusPayload, "installed_models", []);
        var recordingPaths = getByPath(state.bootstrap, "metadata.recording_paths", {});
        var voiceTrainingDir = firstNonBlank([
            getByPath(recordingPaths, "voice_training.active_dir", ""),
            getByPath(recordingPaths, "voice_training.default_dir", "")
        ], "Unknown");
        var libraryMarkup = Array.isArray(models) && models.length ? "<div class=\"ayu-list\">" + models.slice(0, 10).map(function (model) {
            if (typeof model === "string") {
                return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(model) + "</strong><small>Available in the local speech library.</small></div><div class=\"ayu-inline-actions\">" + button("Use the model", "speech-use-model:" + modelKey(model), "secondary", "save", "sm", "data-model=\"" + escapeHtml(model) + "\"") + "</div></div>";
            }
            var name = model.label || model.model || model.repo_id || model.reference || "Speech model";
            var summary = model.summary || model.profile || model.repo_path || model.size_on_disk_human || "Available locally";
            var modelName = getByPath(model, "model", name);
            var installed = getByPath(model, "installed", false);
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(name) + "</strong><small>" + escapeHtml(summary) + "</small></div><div class=\"ayu-inline-actions\">" + badge(installed ? "Installed" : "Available", installed ? "green" : "blue") + (installed ? button("Use the model", "speech-use-model:" + modelKey(modelName), "secondary", "save", "sm", "data-model=\"" + escapeHtml(modelName) + "\"") + button("Delete", "speech-delete-model:" + modelKey(modelName), "danger", "trash", "sm", "data-model=\"" + escapeHtml(modelName) + "\"") : button("Download", "speech-download-model:" + modelKey(modelName), "primary", "plus", "sm", "data-model=\"" + escapeHtml(modelName) + "\"")) + "</div></div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">No speech model inventory was reported yet.</div>";
        var downloadsMarkup = Array.isArray(downloads) && downloads.length ? "<div class=\"ayu-list\">" + downloads.map(function (job) {
            var progress = Number(getByPath(job, "progress_percent", 0)) || 0;
            var status = getByPath(job, "status", "queued");
            return "<div class=\"ayu-list-row ayu-list-row-stack\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(job.reference || job.model || job.job_id || "Job") + "</strong><small>" + escapeHtml(getByPath(job, "message", status)) + "</small></div><div class=\"ayu-inline-actions\">" + badge(status, statusTone(status)) + "<span class=\"ayu-hint ayu-mono\">" + escapeHtml(progress.toFixed(1)) + "%</span></div>" + renderProgressTrack(progress, String(status).toLowerCase() === "failed" ? "failed" : "") + (getByPath(job, "error", "") ? "<div class=\"ayu-note ayu-note-red\">" + escapeHtml(getByPath(job, "error", "")) + "</div>" : "") + "</div>";
        }).join("") + "</div>" : "<div class=\"ayu-empty\">No active speech download jobs.</div>";
        return renderStatusRows([
            { label: "Speech library supported", value: getByPath(statusPayload, "supported", true) ? "Yes" : "No", help: getByPath(statusPayload, "supported", true) ? "Speech models can be downloaded and selected on this machine." : "The local speech model helper is not available in this runtime." },
            { label: "Selected STT model", value: getByPath(statusPayload, "selected_model", getByPath(state.forms, "speech.stt_model", "base")) },
            { label: "Voice training capture", value: yesNo(getByPath(state.forms, "speech.voice_training_capture_enabled", false)) },
            { label: "Voice training location", value: voiceTrainingDir, mono: true },
            { label: "Installed models", value: String(Array.isArray(installedModels) ? installedModels.length : 0) },
            { label: "Cache directory", value: getByPath(statusPayload, "cache_dir", "Unknown"), mono: true }
        ]) + "<div class=\"ayu-soft-divider\"></div><div class=\"ayu-note\">Voice-call recording is controlled in <a href=\"#\" data-action=\"nav:permissions\">Permissions</a>. The Voice Training app does not need to be open when capture is enabled.</div><div class=\"ayu-soft-divider\"></div><div class=\"ayu-grid-2\">" + field("STT model", select("speech.stt_model", buildSpeechModelOptions())) + field("STT language", input("speech.stt_language", { placeholder: "auto, or en, ta" }), "Leave blank or use auto to detect any language. List the languages you speak, such as en, ta, so speech heard as a close relative (Malayalam for Tamil, Urdu for Hindi) is transcribed in yours; a single code fixes the language. Small or larger models recognise short phrases and more languages far better than base. English-only .en models switch to multilingual weights for automatic or non-English recognition.") + field("STT device", select("speech.stt_device", buildSimpleOptions(getByPath(statusPayload, "stt_device_suggestions", []), getByPath(state.forms, "speech.stt_device", "cpu")))) + field("STT compute type", select("speech.stt_compute_type", buildSimpleOptions(getByPath(statusPayload, "stt_compute_type_suggestions", []), getByPath(state.forms, "speech.stt_compute_type", "float32")))) + field("Silero sensitivity", input("speech.stt_silero_sensitivity", { placeholder: "0.4" })) + field("Post-speech silence", input("speech.stt_post_speech_silence_duration", { placeholder: "0.6" })) + "</div><div class=\"ayu-inline-actions\">" + button("Save speech settings", "save-speech", "secondary", "save") + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Speech model library</h3>" + libraryMarkup + "<div class=\"ayu-soft-divider\"></div>" + field("Model name", select("speech.download_model", buildSpeechModelOptions()), "Use the library name reported by the speech model helper.") + "<div class=\"ayu-inline-actions\">" + button("Download STT model", "speech-download", "primary", "plus") + button("Open speech guide", "open-guide:/guides/speech", "secondary", "book") + "</div><div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Download jobs</h3>" + downloadsMarkup;
    }

    function renderSpeechScreen() {
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Speech</h1><p>Choose the text-to-speech path for this machine first, then manage local speech recognition models separately so only the relevant settings stay on screen.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh speech data", "speech-refresh", "secondary", "refresh") + "</div></div><div class=\"ayu-grid-2\">" + panel("Speech output", "Choose automatic local multilingual speech, a specific voice provider, or disabled output.", renderSpeechProviderSettingsBody()) + panel("Speech recognition & downloads", "Local faster-whisper selection, runtime tuning, and download jobs for speech-to-text.", renderSpeechRecognitionBody()) + "</div></div>";
    }

    function renderConnectivityScreen() {
        var status = getByPath(state.bootstrap, "status", {});
        var cloud = state.operations.cloudStatus || getByPath(status, "cloud", {});
        var tunnelmole = getByPath(status, "tunnelmole", {});
        var metadata = getByPath(state.bootstrap, "metadata.tunnelmole", {});
        var routes = browserWebsiteRoutes();
        var cloudEnrolled = Boolean(getByPath(cloud, "enrolled", false));
        var cloudTone = getByPath(cloud, "token_rejected", false) ? "red" : (getByPath(cloud, "connected", false) ? "green" : (cloudEnrolled ? "amber" : ""));
        var cloudMessage = getByPath(cloud, "status_message", getByPath(cloud, "detail", getByPath(cloud, "connected", false) ? "Connected to AutoYou Cloud." : (cloudEnrolled ? "Linked to AutoYou Cloud, but not currently connected." : "This server is not linked to AutoYou Cloud yet.")));
        var cloudActiveState = getByPath(cloud, "is_active", null);
        var cloudNeedsRelink = Boolean(getByPath(cloud, "needs_reregister", false));
        var cloudActivateUrl = getByPath(cloud, "activate_url", "");
        var cloudRoutingNote = cloudActiveState === false
            ? "Cloud Pair client requests are going to another linked server. Use Make active here to move new requests to this server."
            : (cloudActiveState === true ? "This is the active cloud server. Other linked servers will not receive new Cloud Pair client requests." : "Active-server routing has not been verified yet.");
        var cloudNotificationMarkup = "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Offline notification test</h3>" + field("Title", input("liveOps.cloud_notify_title", { placeholder: "AutoYou" })) + field("Message", textarea("liveOps.cloud_notify_body", { rows: 4, placeholder: "Notification from your AutoYou server." }), "Sends through the linked AutoYou account. Client devices must opt in, and background push requires the offline notification tier.") + field("Category", input("liveOps.cloud_notify_category", { placeholder: "admin" })) + "<div class=\"ayu-inline-actions\">" + button("Send notification", "cloud-notify-client", "primary", "msg", "sm", cloudEnrolled ? "" : "disabled") + "</div>";
        var cloudActionButtons = [];
        if (!cloudEnrolled) {
            cloudActionButtons.push("<a class=\"ayu-link-btn ayu-btn ayu-btn-primary\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Link to AutoYou Cloud</span></a>");
        } else if (cloudNeedsRelink) {
            cloudActionButtons.push("<a class=\"ayu-link-btn ayu-btn ayu-btn-primary\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Reconnect AutoYou account</span></a>");
            cloudActionButtons.push("<form method=\"post\" action=\"/api/cloud/unregister\"><button class=\"ayu-form-btn ayu-btn ayu-btn-danger ayu-btn-sm\" type=\"submit\">" + icon("trash") + "<span>Unlink server</span></button></form>");
        } else {
            if (cloudActiveState !== true && cloudActivateUrl) {
                cloudActionButtons.push(button("Make active here", "cloud-activate", "primary", "bolt", "sm"));
            }
            cloudActionButtons.push(button("Reconnect cloud link", "cloud-reregister", "ghost", "refresh", "sm"));
            cloudActionButtons.push("<a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/api/cloud/link-start\" target=\"_blank\" rel=\"noopener noreferrer\">" + icon("cloud") + "<span>Switch account</span></a>");
            cloudActionButtons.push("<form method=\"post\" action=\"/api/cloud/unregister\"><button class=\"ayu-form-btn ayu-btn ayu-btn-danger ayu-btn-sm\" type=\"submit\">" + icon("trash") + "<span>Unlink server</span></button></form>");
        }
        var cloudActionsMarkup = "<div class=\"ayu-inline-actions\">" + cloudActionButtons.join("") + "</div>";
        var cloudMarkup = "<div class=\"ayu-note" + (cloudTone ? " ayu-note-" + escapeHtml(cloudTone) : "") + "\">" + escapeHtml(cloudMessage) + "</div>" + renderStatusRows([
            { label: "Linked account", value: firstNonBlank([getByPath(cloud, "email", "")], "No linked account") },
            { label: "Linked server", value: displayServerId(cloud), mono: true },
            { label: "Cloud link", value: getByPath(cloud, "sse_connected", false) ? "Connected" : "Disconnected", help: "Cloud Pair requests can reach this server when the link is connected." },
            { label: "Receives client requests", value: cloudActiveState === null ? "Unknown" : (cloudActiveState ? "Yes" : "No") },
            { label: "Needs reconnect", value: cloudNeedsRelink ? "Yes" : "No" }
        ]) + "<div class=\"ayu-note ayu-note-blue\">" + escapeHtml(cloudRoutingNote) + "</div>" + (cloudNeedsRelink ? "<div class=\"ayu-note ayu-note-amber\">This account link was rejected. Use Reconnect AutoYou account above to sign in and replace it.</div>" : "") + cloudActionsMarkup + "<div class=\"ayu-note ayu-note-gray\">Linking signs this server in. Making it active is what moves Cloud Pair client requests away from other linked servers.</div>" + cloudNotificationMarkup;
        cloudMarkup += renderCloudDevicesMarkup();
        var sessionMarkup = "<div class=\"ayu-note\">" + escapeHtml("Connected clients " + String(getByPath(state.operations, "datachannel.connected_clients", getByPath(state.operations, "datachannel.active_sessions", 0))) + ".") + "</div>" + renderDatachannelSessionList(state.operations.datachannel || {}) + renderBluetoothPairPanelMarkup();
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Connectivity</h1><p>Cloud link state, public link pairing modes, connected clients, scheduler queue status, and connection helpers used by paired clients.</p></div><div class=\"ayu-inline-actions\">" + button("Refresh status", "ops-refresh", "secondary", "refresh") + button("Open messaging", "nav:messaging", "ghost", "msg") + "<a class=\"ayu-link-btn ayu-btn ayu-btn-secondary\" href=\"/guides/connectivity\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Connectivity Guide</span></a></div></div><div class=\"ayu-grid-2\">" + panel("AutoYou Cloud", "Only the active linked server receives Cloud Pair client requests. Link signs this server in; Make active moves routing here.", cloudMarkup) + panel("Public link", "Give this server a public link so clients outside your LAN can pair. Configure pair-code and connection modes here.", field("Status", "<div class=\"ayu-note ayu-note-" + escapeHtml(statusTone(tunnelmole.status || "")) + "\">" + escapeHtml(tunnelmole.status || "Unknown") + "</div>") + field("Public URL", "<div class=\"ayu-note ayu-note-green ayu-mono\">" + escapeHtml(tunnelmole.public_url || "No public URL") + "</div>") + field("Pair URL", "<div class=\"ayu-note ayu-note-amber ayu-mono\">" + escapeHtml(tunnelmole.pair_url || "No pair URL") + "</div>") + checkbox("connectivity.tunnelmole.enabled", "Enable public link") + "<div class=\"ayu-grid-2\">" + field("Timed lifetime (minutes)", input("connectivity.tunnelmole.timeout_minutes", { type: "number" })) + field("Pairing code timeout", input("connectivity.tunnelmole.otp_timeout_minutes", { type: "number" })) + field("Pair-code mode", select("connectivity.tunnelmole.pair_code_mode", getByPath(metadata, "pair_code_modes", []).map(function (item) { return { value: item.id, label: item.label }; }))) + field("Connection mode", select("connectivity.tunnelmole.connection_mode", getByPath(metadata, "connection_modes", []).map(function (item) { return { value: item.id, label: item.label }; }))) + "</div>" + checkbox("connectivity.tunnelmole.otp_multiuse", "Allow pairing code reuse within the configured timeout window") + checkbox("connectivity.tunnelmole.url_only_pair", "Share URL only (most secure)", "Secure Professional + Authenticator pair-code mode: AutoYou sends only the public link. Clients sign in with the shared 2FA setup key and password you handed over separately - nothing secret travels over the message.") + checkbox("connectivity.tunnelmole.auto_start_on_boot", "Auto-connect public URL on startup", "Brings your persistent public link back online automatically each time AutoYou starts. Requires a Public Proxy plan; free servers skip this and keep using on-demand links.") + "<div class=\"ayu-inline-actions\">" + button("Save link settings", "save-tunnelmole", "primary", "save") + button("Start", "service:tunnelmole:start", "green", "play", "sm") + button("Stop", "service:tunnelmole:stop", "secondary", "stop", "sm") + button("Refresh", "service:tunnelmole:refresh", "ghost", "refresh", "sm") + "</div>") + "</div><div class=\"ayu-grid-2\">" + panel("Connected clients", "Client reachability and one-click selection for messaging and playback.", sessionMarkup) + panel("Notification queue", "Queued reminder and task deliveries waiting for a connection or retry window.", renderSchedulerQueue(state.operations.queue)) + "</div><div class=\"ayu-grid-2\">" + panel("Connection helpers", "Paste provider details or edit the resolved helper list directly. Use Add to merge with existing entries or Replace to overwrite them from the pasted input.", field("Quick import", textarea("connectivity.iceImportText", { rows: 6, extraClass: "ayu-mono", placeholder: "Paste provider details, connection helper JSON, or connection server URLs" }), "Accepts provider details, connection helper JSON, or connection server URLs.") + "<div class=\"ayu-inline-actions\">" + button("Add to existing", "ice-parse-append", "secondary", "plus", "sm") + button("Replace from input", "ice-parse-replace", "ghost", "refresh", "sm") + "<a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/guides/connectivity\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Connectivity Guide</span></a></div><div class=\"ayu-soft-divider\"></div>" + field("Connection helper JSON", textarea("connectivity.iceServersText", { rows: 12, extraClass: "ayu-mono" }), "AutoYou saves the full list and preserves your exact structure.") + "<div class=\"ayu-inline-actions\">" + button("Save helpers", "save-ice", "primary", "save") + "</div>") + panel("Browser routes", "Path-routed agent websites and explicit same-port routes visible to AutoYou browser clients. Set which one connected clients open by default.", renderBrowserRoutesPanelBody(routes, getByPath(status, "browser", {}))) + "</div></div>";
    }

    function renderCloudDevicesMarkup() {
        var data = state.operations.cloudDevices || {};
        var approval = asBoolean(getByPath(data, "require_device_approval", false), false);
        var pending = getByPath(data, "pending", []) || [];
        var devices = getByPath(data, "devices", []) || [];
        function deviceRow(entry, actions) {
            return "<div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(entry.name || "Unnamed device") + "</strong><p>Key " + escapeHtml(entry.key_fingerprint || "") + "...</p></div><div class=\"ayu-inline-actions\">" + actions + "</div></div>";
        }
        var pendingMarkup = pending.map(function (entry) {
            return deviceRow(entry, button("Approve", "cloud-device-approve:" + entry.device_id, "primary", "check", "sm") + button("Remove", "cloud-device-forget:" + entry.device_id, "ghost", "trash", "sm"));
        }).join("");
        var deviceMarkup = devices.map(function (entry) {
            return deviceRow(entry, button("Remove", "cloud-device-forget:" + entry.device_id, "ghost", "trash", "sm"));
        }).join("");
        return "<div class=\"ayu-soft-divider\"></div><h3 style=\"margin:0 0 10px;font-size:15px;\">Cloud Pair devices</h3>"
            + "<div class=\"ayu-note ayu-note-gray\">Each device's security key is saved the first time it pairs through AutoYou Cloud, so the cloud cannot swap it later. "
            + (approval ? "New devices wait here until you approve them." : "Turn on approval so AutoYou Cloud cannot add a new device without you.") + "</div>"
            + (pendingMarkup ? "<h4 style=\"margin:10px 0 6px;font-size:13px;\">Waiting for approval</h4><div class=\"ayu-list\">" + pendingMarkup + "</div>" : "")
            + (deviceMarkup ? "<div class=\"ayu-list\">" + deviceMarkup + "</div>" : "<div class=\"ayu-note\">No device has paired through AutoYou Cloud yet.</div>")
            + "<div class=\"ayu-inline-actions\">" + (approval
                ? button("Stop asking for approval", "cloud-device-approval:off", "ghost", "shield", "sm")
                : button("Approve new devices here", "cloud-device-approval:on", "secondary", "shield", "sm")) + "</div>";
    }

    function renderPasswordManagementBody() {
        var maximus = savedSecurityMode() === "secure_professional_maximus";
        return renderPasswordDraftFields() + renderPasswordGeneratorTools() + "<div class=\"ayu-inline-actions\">" + button("Update password", "security-save-password", "primary", "key") + button("Rotate Maximus storage key", "security-rotate-storage-key", "secondary", "shield", "sm", maximus ? "" : "disabled title=\"Switch to Secure Professional Maximus first\"") + "</div><div class=\"ayu-note ayu-note-blue\">" + escapeHtml(maximus ? "Re-encrypts protected files and databases with a new data key. Use after suspected exposure or on a planned rotation schedule." : "Storage-key rotation is available after Secure Professional Maximus is enabled.") + "</div>";
    }

    function renderTotpManagementBody() {
        var totp = getByPath(state.bootstrap, "status.totp", {});
        var configured = Boolean(getByPath(totp, "totp_configured", false));
        return "<div class=\"ayu-note ayu-note-" + escapeHtml(configured ? "green" : "amber") + "\">" + escapeHtml(configured ? "Shared authenticator is configured." : "No shared authenticator setup is configured yet.") + "</div><div class=\"ayu-helper-row\"><div><strong>Shared authenticator</strong><div class=\"ayu-hint\">" + escapeHtml(configured ? "1 shared setup available" : "No shared setup available") + "</div></div>" + badge(configured ? "Configured" : "Missing", configured ? "green" : "amber") + "</div>" + field("Import authenticator setup link or key", input("security.import_totp", { placeholder: "Paste setup link or setup key" }), "Use an existing shared authenticator setup when migrating from another machine.") + "<div class=\"ayu-inline-actions\">" + button("Generate setup", "totp-generate", "primary", "plus") + button("Show authenticator QR", "totp-show-secret", "secondary", "qr") + button("Show current code", "totp-show-code", "ghost", "key") + button("Import setup", "totp-import", "secondary", "save") + button("Delete setup", "totp-delete", "danger", "trash") + "</div>";
    }

    function renderZeroTouchPairingBody() {
        return '<div class="ayu-mobile-setup"><ol>'
            + '<li><strong>Link your account.</strong> Sign in to the same AutoYou account on this computer and your phone. Cloud Pair and QR setup are included with a paid account.</li>'
            + '<li><strong>Keep defaults or scan once.</strong> Factory Secure/Enhanced Cloud settings work with the same paid account. For custom settings or all pairing modes, open Settings → Automatic Configuration → Scan QR on your phone.</li>'
            + '<li><strong>Connect.</strong> Cloud Pair uses Enhanced pairing. If you change the computer password later, scan again or enter the same password on your phone.</li>'
            + '</ol><p class="ayu-hint">The QR is created on this computer and contains its pairing credentials. Keep it private.</p>'
            + '<div class="ayu-inline-actions">' + button("Live QR connect", "live-pair", "primary", "camera") + button("Show phone setup QR", "settings-export-qr", "secondary", "qr") + '</div></div>';
    }

    function buildTotpSecretModalHtml(payload) {
        return "<div class=\"ayu-grid\"><div class=\"ayu-note ayu-note-green\"><strong>Manual setup key</strong><div class=\"ayu-mono\">" + escapeHtml(getByPath(payload, "secret", "")) + "</div></div><div class=\"ayu-note ayu-note-gray\"><strong>Authenticator setup link</strong><div class=\"ayu-mono\">" + escapeHtml(getByPath(payload, "otpauth", "")) + "</div></div></div>"
            + "<div class=\"ayu-inline-actions\" style=\"margin-top:14px;justify-content:center;\">" + button("Show current code", "totp-show-code", "ghost", "key", "sm") + "</div>";
    }

    function showTotpSecretModal(payload, title, description) {
        var qrUrl = getByPath(payload, "qr_url", "") || getByPath(payload, "qr_data_url", "");
        setModal({
            title: title,
            description: description,
            imageUrl: qrUrl,
            html: buildTotpSecretModalHtml(payload),
            copyValue: getByPath(payload, "secret", "")
        });
    }

    function buildTotpCodeModalHtml(code, secondsRemaining, period) {
        var safePeriod = Number(period) || 30;
        var safeSeconds = Math.max(0, Number(secondsRemaining) || safePeriod);
        var pct = Math.max(0, Math.min(100, Math.round((safeSeconds / safePeriod) * 100)));
        return "<div class=\"ayu-totp-live\"><div class=\"ayu-kicker\">Current authenticator code</div><div id=\"ayu-totp-live-code\" class=\"ayu-totp-code\">" + escapeHtml(code) + "</div><div class=\"ayu-totp-meta\"><div class=\"ayu-progress\"><div id=\"ayu-totp-code-bar\" class=\"ayu-progress-fill\" style=\"width:" + escapeHtml(String(pct)) + "%\"></div></div><span id=\"ayu-totp-code-secs\" class=\"ayu-hint ayu-mono\">" + escapeHtml(String(safeSeconds)) + "s</span></div></div>"
            + "<div class=\"ayu-inline-actions\" style=\"margin-top:14px;justify-content:center;\">" + button("Show authenticator QR", "totp-show-secret", "secondary", "qr", "sm") + "</div>";
    }

    async function showTotpCodeModal() {
        clearTotpCodeTimer();

        async function fetchAndRenderCode() {
            var payload = await requestJson("/admin/security/totp/current-code");
            var secondsRemaining = Number(getByPath(payload, "seconds_remaining", 30)) || 30;
            var period = Number(getByPath(payload, "period", 30)) || 30;
            setModal({
                title: "Current authenticator code",
                description: "This live code refreshes automatically until you close the dialog.",
                html: buildTotpCodeModalHtml(getByPath(payload, "code", ""), secondsRemaining, period),
                copyValue: getByPath(payload, "code", "")
            });
            liveTimers.totpCode = window.setInterval(function () {
                secondsRemaining -= 1;
                if (!state.modal) {
                    clearTotpCodeTimer();
                    return;
                }
                if (secondsRemaining <= 0) {
                    clearTotpCodeTimer();
                    fetchAndRenderCode().catch(function (error) {
                        setModal({
                            title: "Current authenticator code",
                            description: "No live code is available right now.",
                            text: error.message || String(error)
                        });
                    });
                    return;
                }
                var pct = Math.max(0, Math.min(100, Math.round((secondsRemaining / period) * 100)));
                var bar = document.getElementById("ayu-totp-code-bar");
                var secs = document.getElementById("ayu-totp-code-secs");
                if (bar) {
                    bar.style.width = pct + "%";
                }
                if (secs) {
                    secs.textContent = secondsRemaining + "s";
                }
            }, 1000);
        }

        await fetchAndRenderCode();
    }

    function assignableAgentWebsites() {
        var overview = getByPath(state.bootstrap, "agents.agent_overview", []) || [];
        return overview.filter(function (item) {
            return Boolean(item && item.installed && item.has_frontend);
        });
    }

    function renderAgentSecurityEnrolment(enrol) {
        var pid = getByPath(enrol, "profile_id", "");
        var verified = Boolean(state.agentSecurity.enrolmentVerified);
        var qrDataUrl = getByPath(enrol, "qr_data_url", "");
        var qrMarkup = qrDataUrl
            ? "<div class=\"ayu-2fa-enrol-qr\"><img src=\"" + escapeHtml(qrDataUrl) + "\" alt=\"Scan with Google Authenticator, Microsoft Authenticator, Authy, or any TOTP app\" width=\"220\" height=\"220\"></div>"
            : "<div class=\"ayu-note ayu-note-amber\">QR rendering isn't available on this server. Enter the manual key below in your authenticator app instead.</div>";
        var verifyErrorMarkup = state.agentSecurity.verifyError
            ? "<div class=\"ayu-note ayu-note-red\" style=\"margin-top:8px\">" + escapeHtml(state.agentSecurity.verifyError) + "</div>"
            : "";
        var confirmStepMarkup = verified
            ? "<div class=\"ayu-note ayu-note-green\" style=\"margin-top:8px\"><strong>Code verified.</strong> The authenticator matches  -  click Done to clear the secret and finish.</div>"
                + "<div class=\"ayu-inline-actions\">" + button("Done", "agent-2fa-finish:" + pid, "primary", "check", "sm")
                + button("Discard profile", "agent-2fa-discard:" + pid, "danger", "trash", "sm") + "</div>"
            : field("Enter the 6-digit code to confirm", input("agentSecurity.verifyCode", { placeholder: "123456", extraAttrs: "inputmode=\"numeric\" autocomplete=\"one-time-code\" maxlength=\"6\"" }))
                + verifyErrorMarkup
                + "<div class=\"ayu-inline-actions\">" + button("Verify code", "agent-2fa-verify:" + pid, "primary", "check", "sm")
                + button("Discard profile", "agent-2fa-discard:" + pid, "danger", "trash", "sm")
                + button("Done", "agent-2fa-finish:" + pid, "primary", "check", "sm", "disabled") + "</div>";
        return "<div class=\"ayu-note ayu-note-green\">"
            + "<strong>New profile  -  " + escapeHtml(getByPath(enrol, "label", "")) + "</strong>"
            + "<p style=\"margin:6px 0 12px\">1. Open Google Authenticator, Microsoft Authenticator, Authy, or any TOTP-compatible app. 2. Scan the QR code below (or enter the manual key). 3. Type the 6-digit code it shows and click Verify code. Done stays greyed out until that code actually matches  -  the secret is derived on demand, never stored, and is only erased from this page once you confirm Done.</p>"
            + qrMarkup
            + "<div class=\"ayu-hint\" style=\"margin-top:10px;text-align:center;word-break:break-all\">Manual entry key: <code>" + escapeHtml(getByPath(enrol, "manual_entry_secret", "")) + "</code></div>"
            + confirmStepMarkup
            + "</div>";
    }

    function renderAgentSecurityChips(profile, websiteOptions) {
        var assignedAgents = getByPath(profile, "assigned_agents", []) || [];
        if (!assignedAgents.length) {
            return "<div class=\"ayu-hint\">Not assigned to any agent website yet.</div>";
        }
        var knownNames = {};
        websiteOptions.forEach(function (item) { knownNames[item.agent_name] = item.display_name || item.agent_name; });
        return "<div class=\"ayu-2fa-chip-row\">" + assignedAgents.map(function (name) {
            var known = Boolean(knownNames[name]);
            var chipLabel = known ? knownNames[name] : (name + " (not installed)");
            return "<span class=\"ayu-2fa-chip" + (known ? "" : " ayu-2fa-chip-orphan") + "\"><span>" + escapeHtml(chipLabel) + "</span>"
                + "<button type=\"button\" class=\"ayu-2fa-chip-remove\" data-action=\"" + escapeHtml("agent-2fa-unassign:" + name) + "\" title=\"Remove 2FA from " + escapeHtml(name) + "\" aria-label=\"Remove 2FA from " + escapeHtml(name) + "\">&times;</button></span>";
        }).join("") + "</div>";
    }

    function renderAgentSecurityAssignRow(profile, websiteOptions) {
        var pid = getByPath(profile, "profile_id", "");
        var assignedAgents = getByPath(profile, "assigned_agents", []) || [];
        var assignedSet = {};
        assignedAgents.forEach(function (name) { assignedSet[name] = true; });
        var placeholder = websiteOptions.length ? "Choose an agent website..." : "No agent websites installed";
        var options = [{ value: "", label: placeholder, disabled: true }].concat(websiteOptions.map(function (item) {
            return {
                value: item.agent_name,
                label: (item.display_name || item.agent_name) + (assignedSet[item.agent_name] ? " (assigned)" : ""),
                disabled: Boolean(assignedSet[item.agent_name])
            };
        }));
        return "<div class=\"ayu-2fa-assign-row\">"
            + field("Assign to agent website", select("agentSecurity.assign_" + pid, options))
            + "<div class=\"ayu-inline-actions\">" + button("Assign", "agent-2fa-assign:" + pid, "secondary", "bolt", "sm", websiteOptions.length ? "" : "disabled") + "</div>"
            + "</div>";
    }

    function renderAgentSecurityProfilesBody() {
        var sec = state.agentSecurity || {};
        if (!sec.available) {
            return "<div class=\"ayu-note ayu-note-amber\"><strong>Unlock required</strong><p style=\"margin:6px 0 0\">Per-agent 2FA profiles need the server unlocked." + (sec.error ? " " + escapeHtml(sec.error) : "") + "</p></div>";
        }
        var enrol = sec.lastEnrolment;
        var enrolMarkup = enrol ? renderAgentSecurityEnrolment(enrol) : "";
        var createMarkup = enrol ? "" : (field("New profile label", input("agentSecurity.createLabel", { placeholder: "e.g. Persona login" }))
            + "<div class=\"ayu-inline-actions\">" + button("Create 2FA profile", "agent-2fa-create", "primary", "plus") + "</div>");
        var websiteOptions = assignableAgentWebsites();
        var profiles = sec.profiles || [];
        var listMarkup = profiles.length
            ? "<div class=\"ayu-list\">" + profiles.map(function (p) {
                var pid = getByPath(p, "profile_id", "");
                var verified = Boolean(getByPath(p, "last_verified_at", null));
                return "<div class=\"ayu-list-row\"><div class=\"ayu-2fa-profile-card\">"
                    + "<div class=\"ayu-2fa-profile-head\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(getByPath(p, "label", pid)) + "</strong>"
                    + "<small>Created " + escapeHtml(formatTimestamp(getByPath(p, "created_at", null))) + "</small></div>"
                    + badge(verified ? "Verified" : "Not verified yet", verified ? "green" : "amber") + "</div>"
                    + renderAgentSecurityChips(p, websiteOptions)
                    + renderAgentSecurityAssignRow(p, websiteOptions)
                    + "<div class=\"ayu-inline-actions\">" + button("Wipe profile", "agent-2fa-wipe-profile:" + pid, "danger", "trash", "sm") + "</div>"
                    + "</div></div>";
            }).join("") + "</div>"
            : "<div class=\"ayu-empty\">No 2FA profiles yet. Create one, then assign it to an agent website (e.g. profile_agent).</div>";
        return enrolMarkup + createMarkup + listMarkup;
    }

    function renderSecurityScreen() {
        var cfg = bootstrapConfig();
        var securityModes = getByPath(state.bootstrap, "metadata.security_modes", []);
        var jailbreakStatus = state.jailbreak.status || {};
        var selectedSecurityMode = getByPath(state.forms, "security.mode", getByPath(cfg, "security.mode", "secure"));
        var securityHelp = SECURITY_MODE_HELP[selectedSecurityMode] || SECURITY_MODE_HELP.normal;
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Security</h1><p>Security mode, password rotation, authenticator sharing, Automatic Configuration export, and prompt override controls.</p></div></div><div class=\"ayu-grid-2\">" + panel("Security mode", "Switch between Normal, Secure Mode, Secure Professional, and Secure Professional Maximus.", field("Current mode", select("security.mode", securityModes.map(function (mode) { return { value: mode.id, label: mode.label }; })), securityHelp.description) + "<div class=\"ayu-note\">Current mode: <strong>" + escapeHtml(prettyLabel(getByPath(cfg, "security.mode", "secure"))) + "</strong></div><div class=\"ayu-inline-actions\">" + button("Save security mode", "security-save-mode", "primary", "save") + "</div>" + field("Pairing security tier", select("security.tier", SECURITY_TIER_OPTIONS), SECURITY_TIER_HELP[normalizeSecurityTier(getByPath(state.forms, "security.tier", getByPath(cfg, "security.tier", "B")))]) + "<div class=\"ayu-note\">Current tier: <strong>" + escapeHtml(savedSecurityTier() === "A" ? "Enhanced Pairing" : "Quick Pairing") + "</strong></div><div class=\"ayu-inline-actions\">" + button("Save pairing tier", "security-save-tier", "primary", "save") + "</div>") + panel("Password", "Rotate the admin server password used by pairing and secure-mode flows.", renderPasswordManagementBody()) + "</div><div class=\"ayu-grid-2\">" + panel("Authenticator QR", "Share the shared pairing authenticator setup as a QR or manual import.", renderTotpManagementBody()) + panel("Automatic Configuration Setup", "Create a client setup QR for supported Android and iOS flows.", renderZeroTouchPairingBody()) + "</div>" + panel("Prompt Override", "Advanced root prompt override management for locked runtimes.", "<div class=\"ayu-note ayu-note-" + escapeHtml(getByPath(jailbreakStatus, "active", false) ? "red" : "amber") + "\">" + escapeHtml(getByPath(jailbreakStatus, "active", false) ? "Prompt Override is active. Prompt overrides can change root behavior immediately after restart." : "Prompt Override is inactive.") + "</div>" + field("Override prompt", textarea("agentWorkbench.jailbreak_prompt", { rows: 10, extraClass: "ayu-mono" }), "This prompt only applies when Prompt Override is active.") + "<div class=\"ayu-inline-actions\">" + button("Activate", "jailbreak-activate", "danger", "bolt") + button("Deactivate", "jailbreak-deactivate", "secondary", "stop") + button("Save prompt", "jailbreak-save", "primary", "save") + "</div>") + panel("Per-Agent 2FA Profiles", "Issue independent 2FA profiles (derive-from-password, no stored secret, no 'show secret') and assign them to individual agent websites such as profile_agent. Recovery is by wipe + re-create.", renderAgentSecurityProfilesBody()) + "</div>";
    }

    function bootSweepBoardEl() {
        return document.getElementById("ayu-boot-sweep-board");
    }

    function normalizeBootSweepRun(entry) {
        return {
            id: Number(getByPath(entry, "id", 0)) || 0,
            score: Math.max(0, Math.round(Number(getByPath(entry, "score", 0)) || 0)),
            clicks: Math.max(0, Math.round(Number(getByPath(entry, "clicks", 0)) || 0)),
            seconds: Math.max(0, Number(getByPath(entry, "seconds", 0)) || 0),
            recorded_at: String(getByPath(entry, "recorded_at", "") || "")
        };
    }

    function updateBootSweepScore() {
        var scoreEl = document.getElementById("ayu-boot-sweep-score");
        if (scoreEl) {
            scoreEl.textContent = String(bootSweepState.score || 0);
        }
    }

    function updateBootSweepBest() {
        var bestEl = document.getElementById("ayu-boot-sweep-best");
        if (bestEl) {
            bestEl.textContent = bootSweepState.bestScore > 0 ? String(bootSweepState.bestScore) : "0";
        }
    }

    function setBootSweepStatus(text) {
        var statusEl = document.getElementById("ayu-boot-sweep-status");
        if (statusEl) {
            statusEl.textContent = text || "";
        }
    }

    function setBootSweepResetStatus(text) {
        var resetEl = document.getElementById("ayu-boot-sweep-reset-status");
        if (!resetEl) {
            return;
        }
        resetEl.textContent = text || "";
        if (!text) {
            return;
        }
        window.setTimeout(function () {
            if (resetEl.textContent === text) {
                resetEl.textContent = "";
            }
        }, 2600);
    }

    function syncBootSweepControls() {
        var startBtn = document.querySelector('[data-action="boot-sweep-start"]');
        var stopBtn = document.querySelector('[data-action="boot-sweep-stop"]');
        if (startBtn) {
            startBtn.disabled = Boolean(bootSweepState.running);
        }
        if (stopBtn) {
            stopBtn.disabled = !bootSweepState.running;
        }
    }

    function renderBootSweepHistory() {
        var body = document.getElementById("ayu-boot-sweep-history-body");
        if (!body) {
            return;
        }
        if (!Array.isArray(bootSweepState.highScores) || !bootSweepState.highScores.length) {
            body.innerHTML = "<tr class=\"ayu-boot-sweep-empty\"><td colspan=\"4\">No saved high scores yet.</td></tr>";
            return;
        }
        body.innerHTML = bootSweepState.highScores.map(function (entry) {
            var when = getByPath(entry, "recorded_at", "");
            var parsed = when ? new Date(when) : null;
            var label = parsed && !isNaN(parsed.getTime()) ? parsed.toLocaleString() : (when || "Unknown");
            return "<tr><td>" + escapeHtml(String(getByPath(entry, "score", 0))) + "</td><td>" + escapeHtml(label) + "</td><td>" + escapeHtml(String(getByPath(entry, "clicks", 0))) + "</td><td>" + escapeHtml((Number(getByPath(entry, "seconds", 0)) || 0).toFixed(1)) + "</td></tr>";
        }).join("");
    }

    async function ensureBootSweepScores(force) {
        if (!force && bootSweepState.bestLoaded) {
            updateBootSweepBest();
            renderBootSweepHistory();
            return bootSweepState.bestScore;
        }
        try {
            var payload = await requestJson("/api/login-minigame/high-score");
            bootSweepState.highScores = Array.isArray(payload.high_scores) ? payload.high_scores.map(normalizeBootSweepRun) : [];
            bootSweepState.bestScore = Math.max(0, Number(payload.high_score) || 0, bootSweepState.highScores.length ? Number(bootSweepState.highScores[0].score) || 0 : 0);
            bootSweepState.bestLoaded = true;
        } catch (error) {
            bootSweepState.highScores = bootSweepState.highScores || [];
            bootSweepState.bestScore = bootSweepState.bestScore || 0;
        }
        updateBootSweepBest();
        renderBootSweepHistory();
        return bootSweepState.bestScore;
    }

    async function persistBootSweepRun(scoreValue, clickCount, elapsedSeconds) {
        try {
            var payload = await postJson("/api/login-minigame/high-score", {
                score: scoreValue,
                clicks: clickCount,
                seconds: Number(elapsedSeconds || 0)
            });
            bootSweepState.highScores = Array.isArray(payload.high_scores) ? payload.high_scores.map(normalizeBootSweepRun) : bootSweepState.highScores;
            bootSweepState.bestScore = Math.max(scoreValue, Number(payload.high_score) || 0);
            bootSweepState.bestLoaded = true;
        } catch (error) {
            // Score persistence is auxiliary UI state only.
        }
        updateBootSweepBest();
        renderBootSweepHistory();
        return bootSweepState.bestScore;
    }

    function removeBootSweepNode(node) {
        if (node && node.parentNode) {
            node.parentNode.removeChild(node);
        }
    }

    function spawnBootSweepNode() {
        var board = bootSweepBoardEl();
        if (!board || !bootSweepState.running) {
            return;
        }
        var existing = Array.from(board.querySelectorAll(".ayu-boot-sweep-node")).map(function (node) {
            return {
                x: parseFloat(node.style.left),
                y: parseFloat(node.style.top)
            };
        });
        var left;
        var top;
        var attempt = 0;
        do {
            left = 8 + Math.random() * 82;
            top = 8 + Math.random() * 76;
            attempt += 1;
        } while (attempt < 12 && existing.some(function (entry) {
            return Math.abs(entry.x - left) < 14 && Math.abs(entry.y - top) < 18;
        }));
        var node = document.createElement("button");
        node.type = "button";
        node.className = "ayu-boot-sweep-node";
        node.style.left = left + "%";
        node.style.top = top + "%";
        node.title = "Catch signal ping";
        var hitNode = function (event) {
            if (event) {
                event.preventDefault();
                if (typeof event.stopPropagation === "function") {
                    event.stopPropagation();
                }
            }
            bootSweepState.score += 1;
            updateBootSweepScore();
            removeBootSweepNode(node);
            spawnBootSweepNode();
            spawnBootSweepNode();
        };
        node.addEventListener("click", hitNode);
        node.addEventListener("touchend", hitNode, { passive: false });
        board.appendChild(node);
        window.setTimeout(function () {
            removeBootSweepNode(node);
        }, 2200 + Math.random() * 1600);
    }

    async function startBootSweep() {
        var board = bootSweepBoardEl();
        if (!board || bootSweepState.running) {
            return;
        }
        board.innerHTML = "";
        bootSweepState.score = 0;
        bootSweepState.rampTick = 0;
        bootSweepState.running = true;
        bootSweepState.startTime = Date.now();
        updateBootSweepScore();
        updateBootSweepBest();
        setBootSweepStatus("Running - click the pings.");
        syncBootSweepControls();
        for (var index = 0; index < 5; index += 1) {
            window.setTimeout(spawnBootSweepNode, index * 160);
        }
        bootSweepState.timer = window.setInterval(function () {
            var liveBoard = bootSweepBoardEl();
            if (!liveBoard || !bootSweepState.running) {
                return;
            }
            bootSweepState.rampTick += 1;
            var maxNodes = bootSweepState.rampTick < 6 ? 6 + bootSweepState.rampTick : 14;
            var deficit = maxNodes - liveBoard.childElementCount;
            for (var idx = 0; idx < Math.min(deficit, 3); idx += 1) {
                spawnBootSweepNode();
            }
        }, 400);
    }

    async function stopBootSweep(options) {
        var settings = options || {};
        var shouldReport = settings.report !== false;
        if (!bootSweepState.running && !bootSweepState.timer && !bootSweepState.startTime) {
            syncBootSweepControls();
            return 0;
        }
        bootSweepState.running = false;
        if (bootSweepState.timer) {
            window.clearInterval(bootSweepState.timer);
            bootSweepState.timer = null;
        }
        var board = bootSweepBoardEl();
        if (board) {
            board.innerHTML = "";
        }
        syncBootSweepControls();
        if (bootSweepState.startTime > 0 && bootSweepState.score > 0) {
            var elapsedSeconds = Math.max(1, (Date.now() - bootSweepState.startTime) / 1000);
            var finalScore = Math.round((bootSweepState.score / elapsedSeconds) * 100);
            var clickCount = bootSweepState.score;
            bootSweepState.startTime = 0;
            if (shouldReport) {
                setBootSweepStatus("Score: " + finalScore + " (" + clickCount + " clicks in " + elapsedSeconds.toFixed(1) + "s)");
            }
            if (finalScore > 0) {
                await persistBootSweepRun(finalScore, clickCount, Number(elapsedSeconds.toFixed(3)));
            }
            return finalScore;
        }
        bootSweepState.startTime = 0;
        if (shouldReport) {
            setBootSweepStatus("Stopped.");
        }
        return 0;
    }

    async function resetBootSweepBest() {
        try {
            await requestJson("/api/login-minigame/high-score", { method: "DELETE" });
            bootSweepState.bestScore = 0;
            bootSweepState.highScores = [];
            bootSweepState.bestLoaded = true;
            updateBootSweepBest();
            renderBootSweepHistory();
            setBootSweepResetStatus("Score reset.");
        } catch (error) {
            setBootSweepResetStatus("Failed to reset score.");
        }
    }

    function syncBootSweepUi() {
        if (state.screen !== "guides") {
            return;
        }
        bootSweepState.mounted = true;
        updateBootSweepScore();
        updateBootSweepBest();
        renderBootSweepHistory();
        syncBootSweepControls();
        if (bootSweepState.running && bootSweepBoardEl() && bootSweepBoardEl().childElementCount === 0) {
            for (var index = 0; index < 3; index += 1) {
                window.setTimeout(spawnBootSweepNode, index * 120);
            }
        }
    }

    function guideCatalog() {
        var list = getByPath(state.bootstrap, "metadata.guides", []);
        return Array.isArray(list) ? list : [];
    }

    async function ensureGuideContent(id, force, renderCached) {
        if (!id) {
            return;
        }
        if (!force && state.guides.byId[id]) {
            if (renderCached) {
                renderApp();
            }
            return;
        }
        state.guides.loading = true;
        state.guides.loadingId = id;
        renderApp();
        try {
            var doc = await requestJson("/admin/guides/content?id=" + encodeURIComponent(id));
            state.guides.byId[id] = doc;
        } catch (error) {
            state.guides.byId[id] = {
                id: id,
                title: "Guide unavailable",
                subtitle: "",
                html: "<div class=\"ayu-empty\">This guide could not be loaded. " + escapeHtml(error.message || String(error)) + "</div>"
            };
        } finally {
            if (state.guides.loadingId === id) {
                state.guides.loading = false;
                state.guides.loadingId = "";
                renderApp();
            }
        }
    }

    function ensureDefaultGuide() {
        var catalog = guideCatalog();
        if (!catalog.length) {
            return;
        }
        var current = state.guides.selectedId;
        var exists = catalog.some(function (g) { return g.id === current; });
        if (!current || !exists) {
            state.guides.selectedId = catalog[0].id;
        }
        ensureGuideContent(state.guides.selectedId, false);
    }

    function renderGuideReader() {
        var catalog = guideCatalog();
        if (!catalog.length) {
            return "<div class=\"ayu-empty\">No guides were returned by the server.</div>";
        }
        var selectedId = state.guides.selectedId || catalog[0].id;
        var order = [];
        var groups = {};
        catalog.forEach(function (g) {
            var cat = g.category || "Guides";
            if (!groups[cat]) {
                groups[cat] = [];
                order.push(cat);
            }
            groups[cat].push(g);
        });
        var toc = order.map(function (cat) {
            return "<div class=\"ayu-guide-toc-group\"><div class=\"ayu-kicker\">" + escapeHtml(cat) + "</div>" + groups[cat].map(function (g) {
                return "<button type=\"button\" class=\"ayu-guide-toc-item" + (g.id === selectedId ? " active" : "") + "\" data-action=\"guide-open:" + escapeHtml(g.id) + "\"><strong>" + escapeHtml(g.title) + "</strong><span>" + escapeHtml(g.description || "") + "</span></button>";
            }).join("") + "</div>";
        }).join("");
        var selectedEntry = catalog.filter(function (g) { return g.id === selectedId; })[0] || catalog[0];
        var doc = state.guides.byId[selectedId];
        var content;
        if (state.guides.loading && state.guides.loadingId === selectedId && !doc) {
            content = "<div class=\"ayu-empty\">Loading guide…</div>";
        } else if (doc) {
            content = "<div class=\"ayu-guide-content-head\"><div class=\"ayu-list-copy\"><strong>" + escapeHtml(doc.title) + "</strong><p>" + escapeHtml(doc.subtitle || "") + "</p></div><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"" + escapeHtml(selectedEntry.href) + "\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open in new tab</span></a></div><div class=\"ayu-guide-doc\">" + doc.html + "</div>";
        } else {
            content = "<div class=\"ayu-empty\">Select a topic to read it here.</div>";
        }
        return "<div id=\"ayu-guide-reader\" class=\"ayu-scroll-target ayu-guide-reader\"><aside class=\"ayu-guide-toc\">" + toc + "</aside><div id=\"ayu-guide-content-anchor\" class=\"ayu-guide-content ayu-scroll-target\">" + content + "</div></div>";
    }

    function renderGuidesScreen() {
        var runtime = getByPath(state.bootstrap, "status.runtime", {});
        var bootSweepMarkup = "<div class=\"ayu-note ayu-note-green\">Catch as many signal pings as you can before the board overwhelms you. Score is clicks per second multiplied by 100.</div><div class=\"ayu-boot-sweep-stats\"><div><strong>Score</strong><div id=\"ayu-boot-sweep-score\" class=\"ayu-boot-sweep-number\">" + escapeHtml(String(bootSweepState.score || 0)) + "</div></div><div><strong>Best</strong><div id=\"ayu-boot-sweep-best\" class=\"ayu-boot-sweep-number\">" + escapeHtml(String(bootSweepState.bestScore || 0)) + "</div></div></div><div id=\"ayu-boot-sweep-board\" class=\"ayu-boot-sweep-board\" aria-label=\"Boot Sweep mini game\"></div><div class=\"ayu-inline-actions\">" + button("Start run", "boot-sweep-start", "primary", "play") + button("Stop run", "boot-sweep-stop", "secondary", "stop") + button("Reset best", "boot-sweep-reset", "ghost", "trash") + "</div><div id=\"ayu-boot-sweep-status\" class=\"ayu-note ayu-note-gray\">Waiting to start.</div><div id=\"ayu-boot-sweep-reset-status\" class=\"ayu-hint\"></div><div class=\"ayu-soft-divider\"></div><table class=\"ayu-boot-sweep-table\"><thead><tr><th>Score</th><th>Recorded</th><th>Clicks</th><th>Seconds</th></tr></thead><tbody id=\"ayu-boot-sweep-history-body\"><tr class=\"ayu-boot-sweep-empty\"><td colspan=\"4\">No saved high scores yet.</td></tr></tbody></table>";
        var publicGuideMarkup = "<div class=\"ayu-list\"><div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>Community Relay submission</strong><p>Ready-to-submit checklist for coturn, provider-agent, ports, and approval.</p></div><div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/guides/doc/community-relay-submission\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Read locally</span></a><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"https://www.autoyou.me/guides/community-relay/\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open interactive</span></a></div></div><div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>Home and private network</strong><p>Docker, LAN binding, local HTTPS, private STUN/TURN, and app selection.</p></div><div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/guides/doc/home-private-network\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Read locally</span></a><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"https://www.autoyou.me/guides/home-private-network/\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open interactive</span></a></div></div><div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>iOS and Android mobile pairing</strong><p>Local, Auto, Telegram, Signal, Bluetooth, and OTP pairing modes.</p></div><div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/guides/doc/mobile-pairing\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Read locally</span></a><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"https://www.autoyou.me/guides/mobile-pairing/\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open interactive</span></a></div></div><div class=\"ayu-list-row\"><div class=\"ayu-list-copy\"><strong>Computer pairing with AutoYou Connect</strong><p>Install AutoYou Connect, pair Chrome over LAN, VPN, Auto Pair, OTP, Cloud, or Bluetooth, then verify Browser and Chat.</p></div><div class=\"ayu-inline-actions\"><a class=\"ayu-link-btn ayu-btn ayu-btn-secondary ayu-btn-sm\" href=\"/guides/doc/chrome-pairing\" target=\"_blank\" rel=\"noreferrer\">" + icon("book") + "<span>Read locally</span></a><a class=\"ayu-link-btn ayu-btn ayu-btn-ghost ayu-btn-sm\" href=\"https://www.autoyou.me/guides/computer-pairing/\" target=\"_blank\" rel=\"noreferrer\">" + icon("external") + "<span>Open interactive</span></a></div></div></div>";
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero\"><div class=\"ayu-hero-copy\"><h1>Help & Guides</h1><p>Built-in documentation for setup, agents, connectivity, security, speech, and troubleshooting - no internet required. The first-run checklist lives in Setup & Boot.</p></div><div class=\"ayu-inline-actions\">" + button("Open setup", "nav:setup", "secondary", "bolt") + button("Open connectivity", "nav:connectivity", "ghost", "wifi") + "</div></div>" + panel("Documentation", "Pick a topic on the left to read it here, or open it in a new tab.", renderGuideReader()) + panel("Public field guides", "Interactive guides for relay contribution, private hosting, and mobile pairing.", publicGuideMarkup) + "<div class=\"ayu-grid-2\">" + panel("Runtime snapshot", "Useful environment details for debugging packaged vs source deployments.", "<pre class=\"ayu-note ayu-note-green ayu-mono\">" + escapeHtml(JSON.stringify(runtime, null, 2)) + "</pre>") + panel("Boot Sweep", "Legacy dashboard minigame, now restored in the shell with the shared score API.", bootSweepMarkup) + "</div></div>";
    }

    function renderInteractScreen() {
        var data = state.interact.payload || {};
        var people = Array.isArray(data.participants) ? data.participants : [];
        var inputs = Array.isArray(data.inputs) ? data.inputs : [];
        var mode = data.mode || "off";
        var selected = data.selected || [];
        var canListen = people.some(function (person) { return person.mode === "interactive"; });
        var requested = people.filter(function (person) { return person.control_state === "requested"; }).length;
        var receiving = data.receiving || [];
        var rows = people.slice().sort(function (a, b) {
            return Number(b.control_state === "requested") - Number(a.control_state === "requested")
                || Number(Boolean(b.hand_raised)) - Number(Boolean(a.hand_raised));
        }).map(function (person) {
            var id = String(person.id || "");
            var name = person.name || "Connected device";
            var interactive = person.mode === "interactive";
            var listening = interactive && (mode === "all" || (mode === "selected" && selected.indexOf(id) !== -1));
            var mic = person.muted ? (listening ? "Muted on device. Ready when they unmute." : "Microphone muted on device")
                : receiving.indexOf(id) !== -1 ? "Playing on this computer" : listening ? "Waiting for microphone audio" : "Microphone on";
            var target = ":" + encodeURIComponent(id) + ":" + encodeURIComponent(person.control_id || "");
            var control = "";
            if (person.control_state === "requested") {
                control = "<div class=\"ayu-interact-decision\"><strong>Wants to use your mouse and keyboard</strong><div class=\"ayu-inline-actions\">"
                    + button("Allow once", "interact-control:approve" + target, "primary", "check", "sm")
                    + button("Allow until disconnect", "interact-control:approve_client" + target, "secondary", "", "sm")
                    + button("Decline", "interact-control:deny" + target, "ghost", "close", "sm")
                    + "</div></div>";
            } else if (person.control_state === "approved") {
                control = button("End desktop control", "interact-control:revoke" + target, "secondary", "stop", "sm");
            }
            var listenButton = interactive ? button(listening ? "Stop listening" : "Listen", "interact-listen:device:" + encodeURIComponent(id),
                listening ? "secondary" : "primary", "", "sm", 'aria-label="' + escapeHtml((listening ? "Stop listening to " : "Listen to ") + name) + '"') : "";
            var status = (person.hand_raised ? badge("Hand raised", "amber") : "")
                + (person.control_state === "approved" ? badge("Has desktop control", "blue") : "")
                + (person.always_allow ? badge("Auto-approved until disconnect", "green")
                    + button("Remove connection approval", "interact-control:forget_client" + target, "ghost", "", "sm") : "")
                + (person.control_state !== "requested" ? control : "");
            var text = person.typing || person.recent_text;
            return "<article class=\"ayu-interact-person\"><div class=\"ayu-interact-person-head\"><span aria-hidden=\"true\" class=\"ayu-interact-avatar\">"
                + escapeHtml(Array.from(name).slice(0, 2).join("").toUpperCase())
                + "</span><div class=\"ayu-list-copy\"><strong>" + escapeHtml(name)
                + "</strong><p>" + escapeHtml(interactive ? mic : person.mode === "game" ? "Playing a game" : "Watching only")
                + "</p></div>" + listenButton + "</div>"
                + (status ? "<div class=\"ayu-inline-actions\">" + status + "</div>" : "")
                + (person.control_state === "requested" ? control : "")
                + (text ? "<div class=\"ayu-interact-text\"><small>" + (person.typing ? "Typing…" : "Recently sent")
                    + "</small><p dir=\"auto\">" + escapeHtml(text) + "</p></div>" : "")
                + "</article>";
        }).join("");
        var feed = inputs.slice(-30).reverse().map(function (input) {
            var text = input.kind === "text" ? input.value : input.kind === "choice" ? "Chose " + input.value : "Sent " + (input.value || "an input");
            var time = new Date(Number(input.timestamp || 0) * 1000);
            return "<div class=\"ayu-interact-event\"><div><strong>" + escapeHtml(input.name || "A device")
                + "</strong><small>" + escapeHtml(time.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })) + "</small></div>"
                + "<p>" + escapeHtml(text) + "</p></div>";
        }).join("");
        var audio = mode === "all" ? "Listening to everyone" : mode === "selected" && selected.length
            ? "Listening to " + selected.length + (selected.length === 1 ? " participant" : " participants") : "Listening is off";
        var listen = (canListen && mode !== "all" ? button("Listen to everyone", "interact-listen:all", "secondary", "", "sm") : "")
            + (mode !== "off" ? button("Stop all audio", "interact-listen:off", "ghost", "", "sm") : "");
        var policy = !state.interact.payload ? "Checking permissions" : !data.control_enabled ? "Control unavailable"
            : data.meet_auto_approve ? "Auto-approval on" : "Approval required";
        var policyHelp = data.control_enabled
            ? (data.meet_auto_approve ? "Paired devices get control when they request it. Requiring approval applies to future requests."
                : "Review individual requests below. Enabling auto-approval grants pending and future requests from paired devices.")
            : "Check Desktop permissions to enable control and see whether this computer supports it.";
        var policyButton = data.control_enabled ? button(data.meet_auto_approve ? "Require approval" : "Auto-approve paired devices",
            "interact-control:" + (data.meet_auto_approve ? "ask" : "approve_all"), "secondary", "shield", "sm") : "";
        var error = state.interact.error || data.error;
        return "<div class=\"ayu-screen\"><div class=\"ayu-hero ayu-interact-hero\"><div class=\"ayu-hero-copy\"><span class=\"ayu-interact-kicker\">REMOTE DESKTOP MEET</span><h1>Interact</h1><p>Listen to participants, view their cameras, and review requests to control this computer.</p></div><div class=\"ayu-inline-actions\">"
            + button("Desktop permissions", "nav:permissions:desktop", "secondary", "shield") + button("Refresh", "interact-refresh", "ghost", "refresh") + "</div></div>"
            + (error ? "<div class=\"ayu-note ayu-note-red\" role=\"alert\">" + escapeHtml(error) + "</div>" : "")
            + "<div class=\"ayu-interact-status\"><div class=\"ayu-list-copy\"><strong>Desktop control</strong><p><b>" + escapeHtml(policy) + ".</b> "
            + escapeHtml(policyHelp) + "</p></div><div class=\"ayu-inline-actions\">"
            + (requested ? badge(requested + (requested === 1 ? " request waiting" : " requests waiting"), "amber") : "")
            + policyButton + "</div></div>"
            + "<div class=\"ayu-interact-grid\">"
            + panel("Participants", "Participants unmute on their own devices. Listen plays their microphones on this computer.", "<div class=\"ayu-interact-listen\"><strong>" + audio + "</strong><div class=\"ayu-inline-actions\">" + listen + "</div></div>"
                + "<div class=\"ayu-interact-people\">" + (rows || "<div class=\"ayu-empty\">No participants yet. Open Remote Desktop Meet on a paired device.</div>") + "</div>")
            + panel("Activity", "Messages, choices, and gamepad inputs appear here when participants send them.", "<div class=\"ayu-interact-feed\" data-keep-scroll=\"interact-inputs\">" + (feed || "<div class=\"ayu-empty\">No messages or inputs yet.</div>") + "</div>")
            + "</div>" + renderInteractVideoPanel() + "</div>";
    }

    // My Content lives in its own modules (content-store.js, content-screen.js, content-screen.css),
    // loaded the first time the screen opens. The module keeps its own state and DOM, so the shell
    // only hands it a place to sit and re-attaches it after each render instead of rebuilding it.
    var CONTENT_SCREEN_VERSION = "20261125b";
    var contentScreenLoad = null;

    function contentApiBase() {
        return window.AUTOYOU_CONTENT_API_BASE || "/api/admin/content";
    }

    function contentAssetBase() {
        return window.AUTOYOU_CONTENT_ASSET_BASE || "/api/admin/content/assets/";
    }

    function renderContentScreen() {
        return "<div class=\"ayu-screen ayu-content-screen\"><div data-content-host><div class=\"ayu-empty\" role=\"status\">Loading My Content…</div></div></div>";
    }

    function loadContentScreen() {
        if (contentScreenLoad) {
            return contentScreenLoad;
        }
        var base = contentAssetBase();
        var version = "?v=" + CONTENT_SCREEN_VERSION;
        var link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = base + "content-screen.css" + version;
        document.head.appendChild(link);
        function loadScript(name) {
            return new Promise(function (resolve, reject) {
                var element = document.createElement("script");
                element.src = base + name + version;
                element.onload = resolve;
                element.onerror = function () { reject(new Error(name + " could not be loaded.")); };
                document.head.appendChild(element);
            });
        }
        contentScreenLoad = loadScript("content-store.js").then(function () {
            return loadScript("content-screen.js");
        }).catch(function (error) {
            contentScreenLoad = null;
            throw error;
        });
        return contentScreenLoad;
    }

    function contentScreenContext() {
        return {
            assetBase: contentAssetBase(),
            url: function (path) { return typeof window.AUTOYOU_CONTENT_URL === "function" ? window.AUTOYOU_CONTENT_URL(path) : contentApiBase() + path; },
            request: function (path, options) {
                return fetch(contentApiBase() + path, Object.assign({ credentials: "same-origin" }, options || {}));
            },
            notice: function (kind, message) { setNotice(kind, message); },
            navigate: function (screen, section) {
                if (section) { setScreen(screen, { section: section }); return; }
                var target = root && root.querySelector("[data-action=\"nav:" + screen + "\"]");
                if (target) { target.click(); }
            }
        };
    }

    function detachContentScreen() {
        if (window.AutoYouContent) {
            window.AutoYouContent.detach();
        }
    }

    function syncContentScreen() {
        if (state.screen !== "content") {
            if (window.AutoYouContent) {
                window.AutoYouContent.unmount();
            }
            return;
        }
        var host = root.querySelector("[data-content-host]");
        if (!host) {
            return;
        }
        if (window.AutoYouContent) {
            window.AutoYouContent.mount(host, contentScreenContext());
            return;
        }
        loadContentScreen().then(function () {
            var current = root.querySelector("[data-content-host]");
            if (state.screen === "content" && current && window.AutoYouContent) {
                window.AutoYouContent.mount(current, contentScreenContext());
            }
        }).catch(function (error) {
            return contentServerPredatesScreen().then(function (outdated) {
                var current = root.querySelector("[data-content-host]");
                if (!current) {
                    return;
                }
                current.innerHTML = outdated
                    ? "<div class=\"ayu-note ayu-note-amber\" role=\"alert\"><strong>Restart AutoYou to load My Content.</strong><p>This screen was updated after the running server started, and the server does not have its routes yet. Restart AutoYou, then reload this page.</p></div>"
                    : "<div class=\"ayu-note ayu-note-red\" role=\"alert\">My Content could not load. " + escapeHtml(error && error.message || "") + "</div>";
            });
        });
    }

    // The console's files are read from disk on every request, but its routes only when the
    // server starts. A server started before an update serves the new screen and answers 404
    // for the routes it does not have yet.
    function contentServerPredatesScreen() {
        return fetch(contentApiBase() + "/summary", { credentials: "same-origin", cache: "no-store" }).then(function (response) {
            return response.status === 404;
        }, function () {
            return false;
        });
    }

    function renderCurrentScreen() {
        var markup = renderCurrentScreenContent();
        if (state.screen === "connectivity") {
            markup = markup.slice(0, -6) + panel("Local access & unlock", "Home network binding, local pairing and system credential unlock.", renderOverviewAccessPanel()) + "</div>";
        }
        if (state.screen === "permissions") {
            markup = markup.slice(0, -6) + panel("Media & capture status", "Current sharing and recording state. Change permissions above or choose sources in Video & Calls.", renderOverviewMediaPanel()) + "</div>";
        }
        return markup;
    }

    function renderContextBar() {
        var name = getByPath(state.bootstrap, "admin.server_name", "AutoYou-Server");
        var theme = getByPath(state.forms, "overview.adminTheme", "light");
        return "<header class=\"ayu-contextbar\"><span>Server / <strong>" + escapeHtml(currentTitle()) + "</strong></span><div class=\"ayu-inline-actions\"><span class=\"ayu-context-name\">" + escapeHtml(shortText(name, 30)) + "</span>" + button(theme === "dark" ? "Light theme" : "Dark theme", "toggle-admin-theme", "ghost", "eye", "sm") + "</div></header>";
    }

    function renderCurrentScreenContent() {
        var markup = "";
        if (state.screen === "overview") {
            markup = renderOverview();
        } else if (state.screen === "chat") {
            markup = renderChatHistoryScreen();
        } else if (state.screen === "live") {
            markup = renderLiveViewScreen();
        } else if (state.screen === "interact") {
            markup = renderInteractScreen();
        } else if (state.screen === "setup") {
            markup = renderSetupScreen();
        } else if (state.screen === "ai") {
            markup = renderAiScreen();
        } else if (state.screen === "agents") {
            markup = renderAgentScreen();
        } else if (state.screen === "content") {
            markup = renderContentScreen();
        } else if (state.screen === "page") {
            markup = renderPageScreen();
        } else if (state.screen === "messaging") {
            markup = renderMessagingScreen();
        } else if (state.screen === "video") {
            markup = renderVideoScreen();
        } else if (state.screen === "permissions") {
            markup = renderPermissionsScreen();
        } else if (state.screen === "speech") {
            markup = renderSpeechScreen();
        } else if (state.screen === "connectivity") {
            markup = renderConnectivityScreen();
        } else if (state.screen === "security") {
            markup = renderSecurityScreen();
        } else {
            markup = renderGuidesScreen();
        }
        return injectScreenBanner(markup, renderSetupLinkedBanner(state.screen));
    }

    function renderNotice() {
        if (!state.notice) {
            return "";
        }
        return "<div class=\"ayu-toast " + escapeHtml(state.notice.kind || "info") + "\">" + escapeHtml(state.notice.message || "") + "</div>";
    }

    function renderModal() {
        if (state.profileCropper) {
            return renderProfileCropperModal();
        }
        if (!state.modal) {
            return "";
        }
        var imageMarkup = state.modal.imageUrl ? "<div class=\"ayu-modal-qr\"><img src=\"" + escapeHtml(state.modal.imageUrl) + "\" alt=\"QR code\"></div>" : "";
        var htmlMarkup = state.modal.html ? "<div class=\"ayu-modal-html\">" + state.modal.html + "</div>" : "";
        var textMarkup = state.modal.text ? "<pre class=\"ayu-note ayu-note-green ayu-mono\">" + escapeHtml(state.modal.text) + "</pre>" : "";
        var helperMarkup = state.modal.helper ? "<div class=\"ayu-hint\">" + escapeHtml(state.modal.helper) + "</div>" : "";
        var refreshButtonMarkup = isPairingQrModal(state.modal) ? "<div class=\"ayu-inline-actions\">" + button("Refresh QR code", "refresh-pairing-qr", "ghost", "refresh", "sm") + "</div>" : "";
        return "<div class=\"ayu-modal\" role=\"presentation\"><button type=\"button\" class=\"ayu-modal-dismiss\" data-action=\"close-modal\" aria-label=\"Close dialog\"></button><div class=\"ayu-modal-card\" role=\"dialog\" aria-modal=\"true\" aria-label=\"" + escapeHtml(state.modal.title || "Details") + "\"><div class=\"ayu-modal-head\"><div><h2>" + escapeHtml(state.modal.title || "Details") + "</h2>" + (state.modal.description ? "<p>" + escapeHtml(state.modal.description) + "</p>" : "") + "</div>" + button("Close", "close-modal", "secondary", "close", "sm") + "</div>" + imageMarkup + htmlMarkup + textMarkup + helperMarkup + refreshButtonMarkup + (state.modal.copyValue ? "<div class=\"ayu-inline-actions\">" + button("Copy value", "modal-copy", "primary", "copy") + "</div>" : "") + "</div></div>";
    }

    function renderSecureStorageAlert() {
        // Surfaced on every screen: protected stores left sealed by a Secure
        // Professional Maximus downgrade read closed everywhere until the
        // services that hold them are restarted, so a Security-page-only notice
        // would be missed by a user staring at a broken agent somewhere else.
        var recovery = getByPath(state.bootstrap, "status.secure_storage_recovery", {});
        var recovered = Number(getByPath(recovery, "recovered", 0)) || 0;
        var unrecoverable = Number(getByPath(recovery, "unrecoverable", 0)) || 0;
        if (recovered < 1 && unrecoverable < 1) {
            return "";
        }
        var names = getByPath(recovery, "unrecoverable_names", []) || [];
        var tone = unrecoverable > 0 ? "red" : "amber";
        var heading = unrecoverable > 0
            ? "Protected data stores cannot be unsealed"
            : "Restart required to finish unsealing protected data";
        var body = escapeHtml(String(getByPath(recovery, "message", "")));
        var fileList = names.length
            ? "<ul class=\"ayu-storage-alert-files\">" + names.map(function (name) {
                return "<li><code>" + escapeHtml(String(name)) + "</code></li>";
            }).join("") + "</ul>"
            : "";
        var shutdownAction = "<form method=\"post\" action=\"/shutdown\">"
            + "<button class=\"ayu-form-btn ayu-btn ayu-btn-danger ayu-btn-sm\" type=\"submit\">"
            + icon("power") + "<span>Shutdown Server</span></button></form>";
        return "<div class=\"ayu-storage-alert ayu-note ayu-note-" + escapeHtml(tone) + "\" role=\"alert\">"
            + "<strong>" + escapeHtml(heading) + "</strong>"
            + "<p>" + body + "</p>"
            + fileList
            + "<div class=\"ayu-inline-actions ayu-storage-alert-actions\">" + shutdownAction + "</div>"
            + "</div>";
    }

    function renderApp(options) {
        options = options || {};
        if (!root) {
            return;
        }
        if (options.passive && !options.force && hasActiveAdminControl()) {
            renderState.passiveQueued = true;
            return;
        }
        renderState.passiveQueued = false;
        var activeSnapshot = captureActiveControl();
        var activeTab = captureActiveTab();
        var scrollSnapshot = captureScrollState();
        if (!state.bootstrap) {
            renderState.markup = null;
            root.innerHTML = "<div class=\"ayu-screen-loading\"><div class=\"ayu-loading-card\"><div class=\"ayu-spinner\"></div><h1>Loading admin shell</h1><p>Fetching the live bootstrap snapshot from the server.</p></div></div>";
            return;
        }
        var markup = assistantSetupView
            ? '<main class="ayu-assistant-embed">' + assistantPanelMarkup() + '</main>' + renderNotice() + renderModal()
            : "<div class=\"ayu-shell" + (state.navOpen ? " nav-open" : "") + "\" data-screen=\"" + escapeHtml(state.screen) + "\">" + renderSidebar() + "<div class=\"ayu-backdrop\" data-action=\"close-nav\"></div><div class=\"ayu-main-wrap\">" + renderMobileBar() + "<main class=\"ayu-main\">" + renderSecureStorageAlert() + renderContextBar() + renderCurrentScreen() + "</main></div></div>" + renderNotice() + renderModal();
        // Polling often changes data that is not visible on the current screen.
        // Keep its DOM, scrolling, images, and file inputs mounted in that case.
        // Only a background render may be skipped. A render someone asked for must
        // always apply: the section tab strip, its hidden panels, and the agent
        // toolbar are built from state on the live DOM below, so a tab click leaves
        // this markup string unchanged while the screen still has to change.
        if (!options.passive || markup !== renderState.markup) {
            renderState.markup = markup;
            detachContentScreen();
            root.innerHTML = markup;
            root.querySelectorAll('input[type="file"]').forEach(function (input) {
                input.tabIndex = -1;
                input.setAttribute("aria-hidden", "true");
            });
            organizeSettingsSections();
            syncContentScreen();
            if (state.screen === "agents" && (state.sections.agents || "library") === "library") {
                var sectionNav = root.querySelector(".ayu-section-nav");
                var libraryToolbar = document.createElement("div");
                libraryToolbar.innerHTML = renderAgentLibraryToolbar(getByPath(state.bootstrap, "agents.agent_overview", []));
                if (sectionNav) sectionNav.insertAdjacentElement("afterend", libraryToolbar);
            }
            root.querySelectorAll("details[data-disclosure]").forEach(function (element) {
                element.addEventListener("toggle", function () {
                    if (!root.contains(element)) return;
                    var id = element.getAttribute("data-disclosure");
                    state.disclosure[id] = element.open;
                    // Native disclosure toggles already changed the DOM. Keep the
                    // cached markup aligned so the next poll does not remount it.
                    var attribute = 'data-disclosure="' + escapeHtml(id) + '"';
                    renderState.markup = renderState.markup.replace(
                        attribute + (element.open ? ">" : " open>"),
                        attribute + (element.open ? " open>" : ">"));
                });
            });
            root.querySelectorAll("img[data-admin-profile-image]").forEach(function (element) {
                element.addEventListener("error", function () {
                    var parent = element.parentElement;
                    parent.classList.remove("has-image");
                    var initials = document.createElement("span");
                    initials.textContent = avatarText(getByPath(state.bootstrap, "admin.server_name", "AutoYou-Server"));
                    element.replaceWith(initials);
                });
            });
            if (state.screen === "interact") interactVideoSync();
            restoreScrollState(scrollSnapshot);
            restoreActiveControl(activeSnapshot);
            syncChatTurnControls();
            scheduleChatViewport();
            restoreActiveTab(activeTab);
        }
        syncBootSweepUi();
        syncCropper();
        syncTelegramSenderPolling();
        syncChatFollowUpPolling();
        syncAdminProfileImage();
        if (state.screen === "guides") {
            ensureBootSweepScores(false).catch(function () {});
        }
    }

    async function handleServiceAction(action) {
        if (action === "service:ai:start") {
            await requestJson("/ai-agent-server/start", { method: "POST" });
            state.agentWorkbench.aiRestartRequired = false;
            state.agentWorkbench.aiRestartMessage = "";
            return refreshBootstrap("AI agent runtime started.");
        }
        if (action === "service:ai:stop") {
            await requestJson("/ai-agent-server/stop", { method: "POST" });
            return refreshBootstrap("AI agent runtime stopped.");
        }
        if (action === "service:ai:restart") {
            await requestJson("/ai-agent-server/restart", { method: "POST" });
            state.agentWorkbench.aiRestartRequired = false;
            state.agentWorkbench.aiRestartMessage = "";
            return refreshBootstrap("AI agent runtime restarted.");
        }
        if (action === "service:page:start") {
            await requestJson("/autoyou-page-service/start", { method: "POST" });
            return refreshBootstrap("Websites & Browser started.");
        }
        if (action === "service:page:stop") {
            await requestJson("/autoyou-page-service/stop", { method: "POST" });
            return refreshBootstrap("Websites & Browser stopped.");
        }
        if (action === "service:page:restart") {
            await requestJson("/autoyou-page-service/restart", { method: "POST" });
            return refreshBootstrap("Websites & Browser restarted.");
        }
        if (action === "service:tunnelmole:start") {
            await requestJson("/tunnelmole/start", { method: "POST" });
            return refreshBootstrap("Public link started.");
        }
        if (action === "service:tunnelmole:stop") {
            await requestJson("/tunnelmole/stop", { method: "POST" });
            return refreshBootstrap("Public link stopped.");
        }
        if (action === "service:tunnelmole:refresh") {
            await requestJson("/tunnelmole/refresh", { method: "POST" });
            return refreshBootstrap("Public link status refreshed.");
        }
    }

    function aiProviderPayload() {
        var source = getByPath(state.forms, "aiProvider", {});
        var payload = {
            ai_provider: {
                provider: source.provider,
                openclaw_port: source.openclaw_port,
                openclaw_model: source.openclaw_model,
                openclaw_agent_port: source.openclaw_agent_port,
                openclaw_agent_model: source.openclaw_agent_model,
                hermes_port: source.hermes_port,
                hermes_model: source.hermes_model,
                pi_port: source.pi_port,
                pi_model: source.pi_model,
                pi_path: source.pi_path,
                coding_backend: source.coding_backend,
                pi_timeout_seconds: source.pi_timeout_seconds,
                custom_api_base: source.custom_api_base,
                custom_model: source.custom_model,
                custom_format: source.custom_format,
                litellm_model: source.litellm_model,
                litellm_api_base: source.litellm_api_base,
                openrouter_model: source.openrouter_model,
                odysseus_api_base: source.odysseus_api_base,
                odysseus_model: source.odysseus_model
            },
            ollama: {
                enabled: source.ollama_enabled,
                api_base: source.ollama_api_base,
                model: source.ollama_model,
                use_google_api: source.provider === "google",
                google_model: source.google_model
            }
        };
        if (hasValue(source.openclaw_token)) {
            payload.ai_provider.openclaw_token = source.openclaw_token;
        }
        if (hasValue(source.openclaw_agent_token)) {
            payload.ai_provider.openclaw_agent_token = source.openclaw_agent_token;
        }
        if (hasValue(source.hermes_token)) {
            payload.ai_provider.hermes_token = source.hermes_token;
        }
        if (hasValue(source.pi_token)) {
            payload.ai_provider.pi_token = source.pi_token;
        }
        if (hasValue(source.custom_token)) {
            payload.ai_provider.custom_token = source.custom_token;
        }
        if (hasValue(source.litellm_api_key)) {
            payload.ai_provider.litellm_api_key = source.litellm_api_key;
        }
        if (hasValue(source.openrouter_api_key)) {
            payload.ai_provider.openrouter_api_key = source.openrouter_api_key;
        }
        if (hasValue(source.odysseus_token)) {
            payload.ai_provider.odysseus_token = source.odysseus_token;
        }
        if (hasValue(source.google_api_key)) {
            payload.ollama.google_api_key = source.google_api_key;
        }
        return payload;
    }

    function speechPayload() {
        var source = getByPath(state.forms, "speech", {});
        var payload = {
            speech: {
                tts: {
                    provider: source.tts_provider,
                    rate: source.tts_rate,
                    system_voice: source.system_voice,
                    language: source.tts_language,
                    native: {
                        model: source.native_model,
                        voice: source.native_voice,
                        auto_download: asBoolean(source.native_auto_download, true)
                    },
                    openai: {
                        base_url: source.openai_base_url,
                        model: source.openai_model,
                        voice: source.openai_voice,
                        instructions: source.openai_instructions
                    },
                    azure: {
                        speech_region: source.azure_speech_region,
                        voice: source.azure_voice,
                        endpoint_id: source.azure_endpoint_id
                    },
                    emotivoice: {
                        speaker: source.emotivoice_speaker,
                        conversation_emotion: asBoolean(source.emotivoice_conversation_emotion, true)
                    }
                },
                stt: {
                    model: source.stt_model,
                    language: source.stt_language,
                    device: source.stt_device,
                    compute_type: source.stt_compute_type,
                    silero_sensitivity: source.stt_silero_sensitivity,
                    post_speech_silence_duration: source.stt_post_speech_silence_duration
                },
            }
        };
        if (hasValue(source.openai_api_key)) {
            payload.speech.tts.openai.api_key = source.openai_api_key;
        }
        if (hasValue(source.azure_speech_key)) {
            payload.speech.tts.azure.speech_key = source.azure_speech_key;
        }
        return payload;
    }

    function videoCallFormPayload() {
        var source = getByPath(state.forms, "videoCall", {});
        var payload = JSON.parse(JSON.stringify(source || {}));
        [
            "enabled", "audio_enabled", "ai_audio_replies_enabled", "disable_autoyou_agents",
            "background_mode_enabled", "silent_recording_enabled", "record_audio_only_calls", "location_recording_enabled",
            "wuift_enabled", "record_my_video", "audio_sources", "capture_audio",
            "outbound_sources", "outbound_source", "audio_microphone", "audio_speaker_loopback",
            "outbound_remote_desktop", "outbound_api", "outbound_video_file", "outbound_camera"
        ].forEach(function (key) { delete payload[key]; });
        if (payload.remote_desktop && typeof payload.remote_desktop === "object") {
            ["enabled", "send_screen", "control_enabled", "meet_auto_approve", "game_enabled"].forEach(function (key) {
                delete payload.remote_desktop[key];
            });
        }
        return payload;
    }

    async function savePermissions(fields, successMessage) {
        var formPaths = {
            video_call_enabled: "videoCall.enabled",
            audio_call_enabled: "videoCall.audio_enabled",
            audio_playback_enabled: "audioPlayback.enabled",
            computer_microphone: "videoCall.audio_microphone",
            computer_sound: "videoCall.audio_speaker_loopback",
            ai_audio_replies_enabled: "videoCall.ai_audio_replies_enabled",
            autoyou_agents_disabled: "videoCall.disable_autoyou_agents",
            voice_call_recording_enabled: "speech.voice_training_capture_enabled",
            background_mode_enabled: "videoCall.background_mode_enabled",
            safety_recording_enabled: "videoCall.silent_recording_enabled",
            audio_only_call_recording_enabled: "videoCall.record_audio_only_calls",
            location_recording_enabled: "videoCall.location_recording_enabled",
            wuift_enabled: "videoCall.wuift_enabled",
            video_call_recording_enabled: "videoCall.record_my_video",
            webcam_sharing_enabled: "videoCall.outbound_camera",
            screen_capture_enabled: "videoCall.remote_desktop.enabled",
            screen_send_enabled: "videoCall.remote_desktop.send_screen",
            screen_source_enabled: "videoCall.outbound_remote_desktop",
            api_video_input_enabled: "videoCall.outbound_api",
            video_file_playback_enabled: "videoCall.outbound_video_file",
            remote_desktop_control_enabled: "videoCall.remote_desktop.control_enabled",
            meet_auto_approve: "videoCall.remote_desktop.meet_auto_approve",
            game_mode_enabled: "videoCall.remote_desktop.game_enabled",
            chat_memory_enabled: "aiAgent.record_messages_in_database",
            ai_agent_lan_access_enabled: "aiAgent.lan_access_enabled",
            admin_frontend_enabled: "page.admin_frontend_enabled",
            remote_access_role: "page.remote_access_role"
        };
        var payload = {};
        fields.forEach(function (fieldName) {
            var path = formPaths[fieldName];
            if (!path) return;
            var value = getByPath(state.forms, path, false);
            payload[fieldName] = fieldName === "remote_access_role"
                ? normalizeRemoteAccessRole(value)
                : Boolean(value);
        });
        await postJson("/api/admin/permissions", payload);
        await refreshBootstrap(successMessage);
    }

    async function handleAction(action, element) {
        if (action === "live-pair") { await openLivePairing(); return; }
        if (action && action.indexOf("assistant-") === 0) { await handleAssistantAction(action); return; }
        if (!action) {
            return;
        }
        if (action === "contact-refresh") { await ensureOperationsData(true); return; }
        if (action === "contact-settings" || action.indexOf("contact-access:") === 0) {
            if (state.operations.contactSaving) return;
            var draft = state.forms.contactPolicy || {};
            var payload = { action: "settings", enabled: Boolean(draft.enabled), trigger: draft.trigger };
            if (action !== "contact-settings") {
                var [, capability, key] = action.split(":");
                var current = state.operations.messagingContacts.approved.find(function (row) { return row.key === key; }) || {};
                payload = { action: "access", key: key, pair: Boolean(current.pair), chat: Boolean(current.chat) };
                if (capability === "revoke") payload.pair = payload.chat = false;
                else payload[capability] = !payload[capability];
            }
            state.operations.contactSaving = true;
            try {
                var saved = await postJson("/api/admin/messaging-contacts", payload);
                state.operations.messagingContacts = saved;
                state.forms.contactPolicy = { enabled: saved.enabled, trigger: saved.trigger };
                setNotice("success", action === "contact-settings" ? "Contact settings saved." : "Contact access updated.");
            } finally { state.operations.contactSaving = false; }
            return;
        }
        if (action.indexOf("nav:") === 0) {
            var destination = action.split(":");
            setScreen(destination[1], { section: destination[2] });
            return;
        }
        if (action === "interact-refresh") { await refreshInteract(); return; }
        if (action.indexOf("interact-control:") === 0) {
            var decision = action.split(":");
            var globalDecision = decision[1] === "ask" || decision[1] === "approve_all";
            if (state.interact.saving || (!globalDecision && decision.length !== 4)) return;
            var review = { action: decision[1] };
            if (!globalDecision) {
                review.session_id = decodeURIComponent(decision[2]);
                review.control_id = decodeURIComponent(decision[3]);
            }
            state.interact.saving = true;
            state.interact.revision += 1;
            try {
                await postJson("/api/screen-listen/control", review);
                if (globalDecision) {
                    var allowAll = decision[1] === "approve_all";
                    setByPath(state.forms, "videoCall.remote_desktop.meet_auto_approve", allowAll);
                    setByPath(state.bootstrap, "config.video_call.remote_desktop.meet_auto_approve", allowAll);
                }
            } finally {
                state.interact.saving = false;
                await refreshInteract();
            }
            return;
        }
        if (action === "interact-video-toggle") {
            interactVideoPrefs().on = !interactVideo.on;
            saveInteractVideoPrefs();
            renderApp();
            interactVideoSync();
            return;
        }
        if (action.indexOf("interact-video-rate:") === 0) {
            var rate = action.slice("interact-video-rate:".length);
            if (!INTERACT_VIDEO_RATES[rate]) return;
            interactVideoPrefs().rate = rate;
            saveInteractVideoPrefs();
            renderApp();
            return;
        }
        if (action.indexOf("interact-listen:") === 0) {
            if (state.interact.saving) return;
            var listen = action.split(":");
            var mode = listen[1];
            var selected = [];
            if (mode === "device") {
                var data = state.interact.payload || {};
                var chosen = decodeURIComponent(listen[2] || "");
                var connected = (data.participants || []).filter(function (person) {
                    return person.mode === "interactive";
                }).map(function (person) { return person.id; });
                if (connected.indexOf(chosen) === -1) return;
                if (data.mode === "all") selected = connected;
                if (data.mode === "selected") {
                    selected = (data.selected || []).filter(function (id) { return connected.indexOf(id) !== -1; });
                }
                selected = selected.indexOf(chosen) === -1 ? selected.concat(chosen) : selected.filter(function (id) { return id !== chosen; });
                mode = selected.length ? "selected" : "off";
            } else if (mode !== "off" && mode !== "all") return;
            state.interact.saving = true;
            state.interact.revision += 1;
            try {
                var saved = await postJson("/api/screen-listen", { mode: mode, selected: selected });
                state.interact.payload = saved;
                state.interact.error = "";
                renderApp();
            } finally { state.interact.saving = false; }
            return;
        }
        if (action === "open-prompt-builder") {
            var promptBuilderTarget = promptBuilderLaunchTarget();
            if (!promptBuilderTarget.url) {
                setNotice("error", promptBuilderTarget.message);
                return;
            }
            window.open(promptBuilderTarget.url, "_blank", "noopener,noreferrer");
            return;
        }
        if (action === "toggle-nav") {
            state.navOpen = !state.navOpen;
            renderApp();
            return;
        }
        if (action === "close-nav") {
            state.navOpen = false;
            renderApp();
            return;
        }
        if (action === "close-modal") {
            setModal(null);
            return;
        }
        if (action === "toggle-profile-menu") {
            state.profileMenuOpen = !state.profileMenuOpen;
            renderApp();
            return;
        }
        if (action === "profile-image-select") {
            var profileInput = root ? root.querySelector('[data-role="profile-image-input"]') : null;
            if (profileInput) {
                profileInput.click();
            }
            return;
        }
        if (action === "cropper-cancel") {
            state.profileCropper = null;
            renderApp();
            return;
        }
        if (action === "cropper-choose-other") {
            var profileInput = root ? root.querySelector('[data-role="profile-image-input"]') : null;
            if (profileInput) {
                profileInput.click();
            }
            return;
        }
        if (action === "cropper-save") {
            saveCroppedProfileImage();
            return;
        }
        if (action === "cropper-center") {
            if (state.profileCropper) {
                state.profileCropper.offsetX = 0;
                state.profileCropper.offsetY = 0;
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-reset") {
            if (state.profileCropper) {
                state.profileCropper.zoom = 1.0;
                state.profileCropper.offsetX = 0;
                state.profileCropper.offsetY = 0;
                updateCropperZoomUi();
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-zoom-in") {
            if (state.profileCropper) {
                state.profileCropper.zoom = Math.min(state.profileCropper.maxZoom, Number((state.profileCropper.zoom + 0.15).toFixed(2)));
                updateCropperZoomUi();
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-zoom-out") {
            if (state.profileCropper) {
                state.profileCropper.zoom = Math.max(state.profileCropper.minZoom, Number((state.profileCropper.zoom - 0.15).toFixed(2)));
                updateCropperZoomUi();
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-nudge-up") {
            if (state.profileCropper) {
                state.profileCropper.offsetY -= 14;
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-nudge-down") {
            if (state.profileCropper) {
                state.profileCropper.offsetY += 14;
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-nudge-left") {
            if (state.profileCropper) {
                state.profileCropper.offsetX -= 14;
                drawCropperCanvas();
            }
            return;
        }
        if (action === "cropper-nudge-right") {
            if (state.profileCropper) {
                state.profileCropper.offsetX += 14;
                drawCropperCanvas();
            }
            return;
        }
        if (action === "video-file-select") {
            var videoInput = root ? root.querySelector('[data-role="video-file-input"]') : null;
            if (videoInput) {
                videoInput.click();
            }
            return;
        }
        if (action === "chat-new") {
            chatNewConversation();
            return;
        }
        if (action === "chat-refresh") {
            await ensureChatData(true);
            return;
        }
        if (action === "chat-file-select") {
            var chatFileInput = root ? root.querySelector('[data-role="chat-file-input"]') : null;
            if (chatFileInput) chatFileInput.click();
            return;
        }
        if (action === "chat-record-toggle") {
            await chatToggleRecording();
            return;
        }
        if (action === "chat-call-toggle") {
            if (state.chat.call.phase === "idle") {
                await startAdminCall();
            } else {
                await endAdminCall(true);
            }
            return;
        }
        if (action === "chat-call-mute") {
            var activeCall = state.chat.call;
            if (activeCall.phase !== "idle") {
                activeCall.muted = !activeCall.muted;
                if (activeCall.localStream) {
                    activeCall.localStream.getAudioTracks().forEach(function (track) { track.enabled = !activeCall.muted; });
                }
                chatSendCallControl({ muted: activeCall.muted });
                renderApp({ passive: true });
            }
            return;
        }
        if (action === "chat-call-stop") {
            chatSendCallControl({ event: "stop_tts" });
            return;
        }
        if (action === "chat-call-end") {
            await endAdminCall(true);
            return;
        }
        if (action === "chat-history-toggle") {
            state.chat.mobileHistoryOpen = !state.chat.mobileHistoryOpen;
            renderApp();
            return;
        }
        if (action === "chat-stop") {
            await stopChatTurn();
            return;
        }
        if (action.indexOf("chat-remove-queued:") === 0) {
            var queuedId = action.slice("chat-remove-queued:".length);
            var queued = state.chat.turns.find(function (item) { return item.id === queuedId && !item.dispatched; });
            if (queued) {
                queued.message.pending = false;
                chatUpdateTurn(queued, "stopped");
                state.chat.turns = state.chat.turns.filter(function (item) { return item !== queued; });
            }
            return;
        }
        if (action === "chat-send") {
            await sendChatTurn();
            return;
        }
        if (action === "chat-reply-device") {
            await sendChatDeviceReply();
            return;
        }
        if (action.indexOf("chat-filter:") === 0) {
            state.chat.filter = action.slice("chat-filter:".length);
            renderApp();
            return;
        }
        if (action === "chat-open-training") {
            await loadChatTrainingLibrary();
            return;
        }
        if (action === "chat-files-toggle") {
            state.chat.filesOpen = !state.chat.filesOpen;
            renderApp();
            return;
        }
        if (action === "chat-title-edit") {
            chatStartRename();
            return;
        }
        if (action === "chat-title-cancel") {
            chatCancelRename();
            return;
        }
        if (action === "chat-title-save" || action === "chat-title-reset") {
            try {
                await chatSaveTitle(action === "chat-title-reset");
            } catch (error) {
                setNotice("error", error.message || "The name could not be saved.");
            }
            return;
        }
        if (action === "chat-rename-session") {
            var renameUser = element && element.getAttribute("data-user-id");
            var renameSession = element && element.getAttribute("data-session-id");
            var alreadyOpen = state.chat.view !== "training" && state.chat.selected && state.chat.selected.user_id === renameUser && state.chat.selected.session_id === renameSession;
            if (renameUser && renameSession && !alreadyOpen) {
                await loadChatSession(renameUser, renameSession);
            }
            chatStartRename();
            return;
        }
        if (action === "chat-open-session" || action.indexOf("chat-open-session:") === 0) {
            var sessionUser = element && element.getAttribute("data-user-id");
            var sessionId = element && element.getAttribute("data-session-id");
            if (!sessionUser || !sessionId) {
                var sessionParts = action.slice("chat-open-session:".length).split(":");
                sessionUser = sessionParts.shift() || chatDefaultUserId();
                sessionId = sessionParts.join(":");
            }
            await loadChatSession(sessionUser, sessionId);
            return;
        }
        if (action.indexOf("chat-discard-attachment:") === 0) {
            var attachmentIndex = Number(action.slice("chat-discard-attachment:".length));
            if (Number.isFinite(attachmentIndex)) {
                var removed = state.chat.attachments.splice(attachmentIndex, 1);
                chatRevokeAttachmentUrls(removed);
                renderApp();
            }
            return;
        }
        if (action === "modal-copy") {
            if (state.modal && state.modal.copyValue) {
                await copyText(state.modal.copyValue);
                setNotice("success", "Copied to clipboard.");
            }
            return;
        }
        if (action === "boot-sweep-start") {
            await ensureBootSweepScores(false);
            await startBootSweep();
            return;
        }
        if (action === "boot-sweep-stop") {
            await stopBootSweep();
            return;
        }
        if (action === "boot-sweep-reset") {
            await resetBootSweepBest();
            return;
        }
        if (action === "refresh-bootstrap") {
            await refreshBootstrap("Snapshot refreshed.");
            return;
        }
        if (action === "software-update-open") {
            setScreen("overview");
            window.setTimeout(function () { scrollIntoViewIfPresent("#ayu-software-update", { behavior: "smooth", block: "start" }); }, 0);
            return;
        }
        if (action === "software-update-save") {
            var updatesEnabled = asBoolean(getByPath(state.forms, "overview.softwareUpdatesEnabled", true), true);
            await patchConfig({ software_update: { enabled: updatesEnabled } }, updatesEnabled ? "Software update checks enabled." : "Software update checks disabled; AutoYou will not query its update service.");
            state.softwareUpdate.checked = !updatesEnabled;
            state.softwareUpdate.payload = getByPath(state.bootstrap, "status.software_update", {});
            if (updatesEnabled) {
                await checkSoftwareUpdate(true);
            }
            return;
        }
        if (action === "software-update-check") {
            await checkSoftwareUpdate(true);
            return;
        }
        if (action === "software-update-apply") {
            var selectedUpdate = state.softwareUpdate.payload || {};
            var updatePrompt = getByPath(selectedUpdate, "store_managed", false)
                ? "Open the platform Store to update this AutoYou installation?"
                : "Download the verified AutoYou update and start the platform install now?";
            if (!window.confirm(updatePrompt)) {
                return;
            }
            var updateResult = await postJson("/api/software-update/apply", {});
            state.softwareUpdate.payload = Object.assign({}, state.softwareUpdate.payload || {}, updateResult || {});
            if (!getByPath(updateResult, "success", false)) {
                throw new Error(getByPath(updateResult, "error", "The update could not be installed."));
            }
            if (getByPath(updateResult, "command", "")) {
                setModal({ title: "Finish the AutoYou update", description: getByPath(updateResult, "message", "Run this command to finish the update."), text: updateResult.command, copyValue: updateResult.command });
            } else {
                setNotice("success", getByPath(updateResult, "message", "The update is ready. Restart AutoYou when prompted."));
            }
            return;
        }
        if (action === "profile-image-remove") {
            var removeResponse = await requestJson("/api/admin/profile-image", { method: "DELETE" });
            applyBootstrap(removeResponse.bootstrap ? removeResponse.bootstrap : removeResponse);
            setNotice("success", "Profile image removed.");
            return;
        }
        if (action.indexOf("open-guide:") === 0) {
            // Guides are pages on this server; any other target is ignored.
            var guide = action.slice("open-guide:".length);
            if (/^\/guides\/[A-Za-z0-9_\-\/]*$/.test(guide)) {
                window.location.assign("/guides/" + guide.slice("/guides/".length));
            }
            return;
        }
        if (state.setup.applying && /^(setup-profile:|setup-answer:|setup-permission:|setup-apply-)/.test(action)) {
            throw new Error("Wait for the current setup plan to finish applying before changing it.");
        }
        if (action.indexOf("agent-category:") === 0) {
            state.agentCategory = action.slice("agent-category:".length);
            renderApp();
            return;
        }
        if (action.indexOf("settings-section:") === 0) {
            state.sections[state.screen] = action.slice("settings-section:".length);
            renderApp();
            var activeSection = root.querySelector(".ayu-section-nav .ayu-tab.active");
            if (activeSection) activeSection.focus({ preventScroll: true });
            return;
        }
        if (action === "toggle-admin-theme") {
            var nextTheme = getByPath(state.forms, "overview.adminTheme", "light") === "dark" ? "light" : "dark";
            await patchConfig({ ui_theme: nextTheme }, "Appearance updated.");
            return;
        }
        if (action.indexOf("setup-mode:") === 0) {
            state.setup.mode = action.slice("setup-mode:".length);
            renderApp();
            if (state.setup.mode === "boot") assistantLoadStatus(false).catch(function () {});
            return;
        }
        if (action.indexOf("setup-guided-step:") === 0) {
            setGuidedSetupStep(action.split(":")[1]);
            return;
        }
        if (action === "setup-guided-continue" || action === "setup-install-local-model") {
            if (action === "setup-install-local-model" && (state.setup.guidedStep !== 2 || !guidedUsesLocalModel())) return;
            if (state.setup.guidedStep === 2 && guidedUsesLocalModel() && !await saveGuidedLocalModel({ install: action === "setup-install-local-model" })) return;
            setGuidedSetupStep((state.setup.guidedStep || 0) + 1);
            return;
        }
        if (action === "setup-model-later") {
            state.setup.applied = false;
            state.setup.recipe = null;
            setGuidedSetupStep(3);
            return;
        }
        if (action === "setup-check-local-model") {
            await refreshGuidedLocalModels();
            renderApp();
            return;
        }
        if (action.indexOf("setup-permission:") === 0) {
            var key = action.slice("setup-permission:".length);
            if (!GUIDED_PERMISSION_COPY.some(function (item) { return item[0] === key; })) return;
            if (guidedPermissionBlocked(key)) return;
            var permissions = guidedPermissions();
            permissions[key] = !permissions[key];
            state.setup.recipe = null;
            state.setup.applied = false;
            renderApp();
            return;
        }
        if (action === "setup-save-local-model") {
            if (await saveGuidedLocalModel()) setNotice("success", "Local response model saved.");
            return;
        }
        if (action === "setup-save-startup") {
            await patchConfig({ ai_agent: { auto_start: getByPath(state.forms, "aiAgent.auto_start", true) }, autoyou_page: { auto_start: getByPath(state.forms, "page.auto_start", true) }, video_call: { remote_desktop: { keep_awake: getByPath(state.forms, "videoCall.remote_desktop.keep_awake", "off") } } }, "Startup choices saved.");
            return;
        }
        if (action === "setup-telegram-discover" || action === "setup-telegram-save-ids") {
            var telegramForm = clone(getByPath(state.forms, "messaging.telegram", {}));
            if (!String(telegramForm.bot_token || "").trim()) throw new Error("Paste your Telegram Bot token first.");
            telegramForm.access_gate_enabled = true;
            telegramForm.silent_unapproved_messages = true;
            telegramForm.acl_usernames = [];
            if (action === "setup-telegram-save-ids" && !splitListValue(telegramForm.acl_sender_ids).length) throw new Error("Enter your numeric Telegram sender ID first.");
            await patchConfig({ telegram: telegramForm }, "Telegram saved with sender approval required.");

            await refreshTelegramSenders(false);
            return;
        }
        if (action === "setup-guided-apply") {
            await applyGuidedSetup();
            return;
        }
        if (action === "setup-guided-boot") {
            if (state.setup.applying) return;
            state.setup.applying = true;
            state.setup.applyError = "";
            try {
                await bootGuidedSetup();
            } catch (error) {
                state.setup.progress = "";
                state.setup.applyError = "Startup stopped: " + error.message + ". Your applied settings are saved. Review service status and retry.";
                throw error;
            } finally {
                state.setup.applying = false;
                renderApp();
            }
            return;
        }
        if (action === "setup-refresh") {
            await refreshBootstrap();
            await ensureSetupData(true);
            if (state.setup.mode === "guided" && guidedUsesLocalModel() && !await refreshGuidedLocalModels()) {
                setNotice("error", "Setup refreshed, but installed models could not be checked. Retry on Responses.");
            } else {
                setNotice("success", "Setup status refreshed.");
            }
            return;
        }
        if (action.indexOf("setup-step:") === 0) {
            setSetupStep(action.split(":")[1]);
            return;
        }
        if (action.indexOf("setup-profile:") === 0) {
            selectSetupProfile(action.slice("setup-profile:".length));
            return;
        }
        if (action.indexOf("setup-answer:") === 0) {
            var setupAnswerParts = action.split(":");
            updateSetupAnswer(setupAnswerParts[1] || "", setupAnswerParts.slice(2).join(":"));
            return;
        }
        if (action === "setup-preview-recipe") {
            await previewSetupRecipe();
            return;
        }
        if (action === "setup-apply-recipe") {
            await applySetupRecipe(false);
            return;
        }
        if (action === "setup-apply-guarded-recipe") {
            if (state.setup.mode === "guided" && !state.setup.applied) throw new Error("Apply the reviewed settings and agent choices before widening network access.");
            await applySetupRecipe(true);
            return;
        }
        if (action === "setup-prev") {
            setSetupStep((state.setup.activeStep || 0) - 1);
            return;
        }
        if (action === "setup-next") {
            setSetupStep((state.setup.activeStep || 0) + 1);
            return;
        }
        if (action.indexOf("setup-open-screen:") === 0) {
            openSetupLinkedScreen(action.split(":")[1], action.split(":")[2]);
            return;
        }
        if (action === "setup-return") {
            returnToSetupLinkedStep();
            return;
        }
        if (action === "setup-complete" || action === "setup-reopen") {
            var completed = action === "setup-complete";
            await postJson("/api/wizard/complete", { completed: completed });
            syncSetupCompletion(completed);
            renderApp();
            setNotice("success", completed ? "Bootstrap checklist marked complete." : "Bootstrap checklist reopened.");
            return;
        }
        if (action === "overview-bind-home" || action === "overview-bind-local") {
            var bindHost = action === "overview-bind-home" ? "0.0.0.0" : "127.0.0.1";
            if (bindHost === "0.0.0.0") {
                // Home network access comes with HTTPS and the safest website
                // route: only the admin port opens, website apps stay behind
                // its sign-in, pages and notes never travel over plain HTTP.
                await patchConfig({ server: { bind_host: bindHost, https_enabled: true, home_network_websites: "path_proxy" } }, "Saved: home network access with HTTPS starts when AutoYou restarts. Website apps stay behind the admin sign-in. Install this server's CA certificate (/ca.crt) once on each device.");
                return;
            }
            await patchConfig({ server: { bind_host: bindHost } }, "Saved: AutoYou becomes local-only when it restarts.");
            return;
        }
        if (action === "overview-bind-keep") {
            // Undo a pending change: save the access this process already has,
            // without touching the HTTPS choice that came with it.
            var keepHost = normalizeOverviewBindHost(getByPath(state.bootstrap, "status.instance.bind_host", getByPath(bootstrapConfig(), "server.bind_host", "127.0.0.1")));
            var keepPatch = { bind_host: keepHost };
            var savedHttps = getByPath(bootstrapConfig(), "server.https_enabled", null);
            if (savedHttps !== null && savedHttps !== undefined) {
                keepPatch.https_enabled = asBoolean(savedHttps, false);
            }
            await patchConfig({ server: keepPatch }, keepHost === "0.0.0.0" ? "Home network access stays on after restart." : "AutoYou stays local-only after restart.");
            return;
        }
        if (action === "overview-https:enable" || action === "overview-https:disable") {
            var httpsOn = action === "overview-https:enable";
            var exposedToNetwork = normalizeOverviewBindHost(getByPath(bootstrapConfig(), "server.bind_host", "127.0.0.1")) === "0.0.0.0"
                || asBoolean(getByPath(state.bootstrap, "status.home_network.enabled", false), false);
            if (!httpsOn && exposedToNetwork && !window.confirm("Turn HTTPS off while home network access is on?\n\nOther devices on your network would then open pages, notes and the sign-in page over plain HTTP, readable by anyone on the same Wi-Fi.")) {
                return;
            }
            var httpsRunning = asBoolean(getByPath(state.bootstrap, "status.home_network.https_listener", getByPath(state.bootstrap, "status.home_network.https", false)), false);
            await patchConfig({ server: { https_enabled: httpsOn } }, httpsOn === httpsRunning
                ? (httpsOn ? "HTTPS stays on after restart." : "HTTPS stays off after restart.")
                : (httpsOn ? "Saved: HTTPS starts when AutoYou restarts. Install this server's CA certificate (/ca.crt) on each device to trust it." : "Saved: HTTPS stops when AutoYou restarts."));
            return;
        }
        if (action.indexOf("overview-home-websites:") === 0) {
            var websitesMode = normalizeHomeNetworkWebsitesMode(action.split(":")[1]);
            await patchConfig({ server: { home_network_websites: websitesMode } }, websitesMode === "direct_forward" ? "Paired devices open website apps directly; other browsers need a device pass from the admin sign-in." : "Website apps open only through the admin sign-in.");
            return;
        }
        if (action.indexOf("overview-vpn:") === 0) {
            var vpnOn = action.split(":")[1] === "enable";
            await patchConfig({ server: { vpn_addresses: vpnOn } }, vpnOn ? "VPN addresses will be served after restart." : "VPN addresses will stop being served after restart.");
            return;
        }
        if (action === "cloud-device-approval:on" || action === "cloud-device-approval:off") {
            state.operations.cloudDevices = await postJson("/api/cloud/devices/approval", { required: action === "cloud-device-approval:on" });
            setNotice("success", action === "cloud-device-approval:on" ? "New Cloud Pair devices now wait for your approval here." : "New Cloud Pair devices no longer need approval.");
            renderApp();
            return;
        }
        if (action.indexOf("cloud-device-approve:") === 0 || action.indexOf("cloud-device-forget:") === 0) {
            var deviceParts = action.split(":");
            var deviceVerb = deviceParts[0] === "cloud-device-approve" ? "approve" : "forget";
            if (deviceVerb === "forget" && !window.confirm("Remove this device's saved key?\n\nIt will have to pair through AutoYou Cloud again.")) {
                return;
            }
            state.operations.cloudDevices = await postJson("/api/cloud/devices/" + encodeURIComponent(deviceParts[1]) + "/" + deviceVerb, {});
            setNotice("success", deviceVerb === "approve" ? "Device approved." : "Device removed.");
            renderApp();
            return;
        }
        if (action.indexOf("overview-discovery:") === 0) {
            var discoveryOn = action.split(":")[1] === "enable";
            await patchConfig({ server: { discovery_enabled: discoveryOn } }, discoveryOn ? "Nearby AutoYou apps can find this computer on the home network." : "Nearby discovery is off. Devices connect by address instead.");
            return;
        }
        if (action.indexOf("overview-native-unlock:") === 0) {
            var nativeUnlockEnabled = action.split(":")[1] === "enable";
            await patchConfig({ security: { native_unlock_enabled: nativeUnlockEnabled } }, nativeUnlockEnabled ? "The sign-in page now offers system credential unlock." : "The sign-in page no longer offers system credential unlock.");
            return;
        }
        if (action.indexOf("overview-remote-permissions:") === 0) {
            var remotePermsOn = action.split(":")[1] === "enable";
            await patchConfig({ server: { allow_remote_admin_permissions: remotePermsOn } }, remotePermsOn ? "Network admin permissions are on. Admins signed in over HTTPS from WSL, Docker, or the home network can now edit hardware permissions." : "Network admin permissions are off. Permissions can now be changed only from this computer.");
            return;
        }
        if (action.indexOf("service:") === 0) {
            await handleServiceAction(action);
            return;
        }
        if (action === "save-overview") {
            await patchConfig({
                server: { name: getByPath(state.forms, "overview.serverName", "AutoYou-Server") },
                ui_theme: getByPath(state.forms, "overview.adminTheme", "light")
            }, "Server identity updated.");
            return;
        }
        if (action === "save-messaging-server-name") {
            await patchConfig({
                server: { name: getByPath(state.forms, "overview.serverName", "AutoYou-Server") }
            }, "Server name updated.");
            return;
        }
        if (action === "save-ai-provider") {
            await patchConfig(aiProviderPayload(), "AI provider settings updated.");
            await ensureAiData(true);
            return;
        }
        if (action.indexOf("select-ai-provider:") === 0) {
            var selectedProvider = action.split(":")[1] || "ollama";
            setByPath(state.forms, "aiProvider.provider", selectedProvider);
            renderApp();
            if (isOllamaProvider(selectedProvider) && !state.aiLibrary.catalog && !state.aiLibrary.catalogLoading) {
                await loadModelCatalog(false);
            }
            if (selectedProvider === "ollama_gateway" || selectedProvider === "odysseus") {
                await ensureAiData(true);
            }
            return;
        }
        if (action.indexOf("select-tts-provider:") === 0) {
            var selectedTtsProvider = action.split(":")[1] || "system";
            setByPath(state.forms, "speech.tts_provider", selectedTtsProvider);
            renderApp();
            return;
        }
        if (action === "save-ai-agent") {
            var aiAgentSettings = clone(getByPath(state.forms, "aiAgent", {}));
            delete aiAgentSettings.record_messages_in_database;
            delete aiAgentSettings.lan_access_enabled;
            await patchConfig({
                ai_agent: aiAgentSettings,
                client_identity: getByPath(state.forms, "clientIdentity", {})
            }, "AutoYou AI settings updated.");
            return;
        }
        if (action === "ai-toggle-internet") {
            var enabled = !Boolean(getByPath(state.forms, "aiAgent.internet_search_enabled", true));
            await postJson("/api/ai/internet/search_enabled", { enabled: enabled });
            setByPath(state.forms, "aiAgent.internet_search_enabled", enabled);
            await refreshBootstrap("Internet search setting updated.");
            return;
        }
        if (action === "save-model-behavior") {
            await postJson("/api/model-behavior", buildModelBehaviorPayload());
            await ensureAiData(true);
            setNotice("success", "Model behavior updated.");
            return;
        }
        if (action === "local-ai-setup") {
            state.localAi.status = await postJson("/api/local-ai/setup", { consent: true });
            scheduleLocalAiPoll();
            renderApp();
            return;
        }
        if (action === "local-ai-cancel") {
            state.localAi.status = await postJson("/api/local-ai/setup/cancel", {});
            scheduleLocalAiPoll();
            renderApp();
            return;
        }
        if (action === "local-ai-dismiss") {
            state.localAi.status = await postJson("/api/local-ai/prompt/dismiss", {});
            renderApp();
            return;
        }
        if (action === "local-ai-refresh") {
            await refreshLocalAi();
            return;
        }
        if (action === "ai-refresh" || action === "ai-refresh-local") {
            await ensureAiData(true);
            setNotice("success", "AI data refreshed.");
            return;
        }
        if (action === "ai-search-catalog") {
            await loadModelCatalog(false);
            return;
        }
        if (action.indexOf("ai-catalog-detail:") === 0) {
            var detailSource = element ? (element.getAttribute("data-source") || state.aiLibrary.source || "ollama") : (state.aiLibrary.source || "ollama");
            var detailReference = element ? (element.getAttribute("data-reference") || "") : "";
            var catalogKey = catalogDetailKey(detailSource, detailReference);
            if (state.aiLibrary.selectedCatalogKey === catalogKey) {
                state.aiLibrary.selectedCatalogKey = "";
                renderApp();
                return;
            }
            state.aiLibrary.selectedCatalogKey = catalogKey;
            renderApp();
            await ensureCatalogDetail(detailSource, detailReference);
            return;
        }
        if (action === "ai-source") {
            state.aiLibrary.source = element ? element.value : state.aiLibrary.source;
            state.aiLibrary.catalog = null;
            state.aiLibrary.catalogPage = 1;
            state.aiLibrary.catalogHasMore = false;
            state.aiLibrary.catalogError = "";
            state.aiLibrary.selectedCatalogKey = "";
            renderApp();
            await loadModelCatalog(false);
            return;
        }
        if (action === "ai-load-more") {
            await loadModelCatalog(true);
            return;
        }
        if (action.indexOf("ai-select-local:") === 0 || action.indexOf("ai-select:") === 0) {
            var selectedReference = element ? element.getAttribute("data-model") || element.getAttribute("data-reference") : "";
            var selectedModel = selectedReference || action.split(":").slice(1).join(":");
            var selectedResult = await postJson("/api/model-library/select", { model: selectedModel });
            applySelectedOllamaModel(selectedResult, selectedModel);
            await refreshBootstrap("Model selection updated.");
            await ensureAiData(true);
            return;
        }
        if (action.indexOf("ai-delete-local:") === 0) {
            var deleteReference = element ? (element.getAttribute("data-model") || element.getAttribute("data-reference") || "") : "";
            deleteReference = deleteReference || action.split(":").slice(1).join(":");
            if (!window.confirm("Delete local model \"" + deleteReference + "\"? This removes it from disk and cannot be undone.")) {
                return;
            }
            var deleteResult = await postJson("/api/model-library/delete", { model: deleteReference });
            await ensureAiData(true);
            if (getByPath(deleteResult, "warning", "")) {
                setNotice("warning", getByPath(deleteResult, "warning", ""));
            } else {
                setNotice("success", getByPath(deleteResult, "message", "Model deleted."));
            }
            return;
        }
        if (action.indexOf("ai-detail-select:") === 0) {
            var selectModel = element ? (element.getAttribute("data-model") || element.getAttribute("data-reference") || "") : "";
            var alreadyInstalled = element && element.getAttribute("data-installed") === "1";
            if (alreadyInstalled) {
                var detailSelectionResult = await postJson("/api/model-library/select", { model: selectModel });
                applySelectedOllamaModel(detailSelectionResult, selectModel);
                await refreshBootstrap("Model selection updated.");
                await ensureAiData(true);
                return;
            }
            await startModelDownload(buildModelDownloadRequest(element), {
                model: selectModel,
                reference: element ? (element.getAttribute("data-reference") || selectModel) : selectModel
            });
            setNotice("success", "Model download started. AutoYou will switch to it when the download completes.");
            return;
        }
        if (action.indexOf("ai-download:") === 0) {
            var downloadRef = element ? element.getAttribute("data-reference") : "";
            await postJson("/api/model-library/download", { source: state.aiLibrary.source || "ollama", reference: downloadRef || action.split(":").slice(1).join(":") });
            await ensureAiData(true);
            setNotice("success", "Model download started.");
            return;
        }
        if (action.indexOf("ai-detail-download:") === 0) {
            await startModelDownload(buildModelDownloadRequest(element));
            setNotice("success", "Model download started.");
            return;
        }
        if (action === "desktop-assets-refresh") {
            state.desktopAssets.error = "";
            await ensureDesktopAssets(true);
            if (state.desktopAssets.error) {
                throw new Error(state.desktopAssets.error);
            }
            setNotice("success", "Desktop agent templates and local packs refreshed.");
            return;
        }
        if (action === "desktop-asset-save-preferences") {
            await saveDesktopAssetPreferences();
            return;
        }
        if (action === "desktop-asset-generate-prompt") {
            await generateDesktopAssetSetupPrompt();
            return;
        }
        if (action === "desktop-pack-select") {
            var desktopPackInput = root ? root.querySelector('[data-role="desktop-pack-input"]') : null;
            if (desktopPackInput) {
                desktopPackInput.click();
            }
            return;
        }
        if (action === "desktop-pack-remove") {
            await removeDesktopAssetPack(element && element.getAttribute("data-agent"), element && element.getAttribute("data-storage-id"));
            return;
        }
        if (action.indexOf("select-agent:") === 0) {
            state.sections.agents = "studio";
            state.selectedAgentName = action.split(":")[1];
            state.agentWorkbench.detail = null;
            state.agentWorkbench.stale = true;
            renderApp();
            await ensureAgentWorkbenchDetail(true, true);
            scrollIntoViewIfPresent("#ayu-agent-studio-anchor", { behavior: "smooth", block: "start" });
            return;
        }
        if (action.indexOf("guide-open:") === 0) {
            state.guides.selectedId = action.slice("guide-open:".length);
            renderApp();
            await ensureGuideContent(state.guides.selectedId, false, true);
            if (window.matchMedia && window.matchMedia("(max-width: 900px)").matches) {
                scrollIntoViewIfPresent("#ayu-guide-content-anchor", { behavior: "smooth", block: "start" });
            }
            return;
        }
        if (action.indexOf("agent-install:") === 0) {
            var installName = action.split(":")[1];
            state.selectedAgentName = installName;
            applyAgentWorkbenchResponse(await postJson("/api/agents/install", { agent_name: installName }));
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action === "agent-install-builder-suite") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/install-builder-suite", { restart_ai: true }), "Builder suite installed.");
            await refreshBootstrap("Builder suite installed.");
            if (state.selectedAgentName) {
                await ensureAgentWorkbenchDetail(true, true);
            }
            return;
        }
        if (action.indexOf("agent-uninstall:") === 0) {
            var uninstallName = action.split(":")[1];
            state.selectedAgentName = uninstallName;
            applyAgentWorkbenchResponse(await postJson("/api/agents/uninstall", { agent_name: uninstallName }));
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action.indexOf("agent-frontend:") === 0) {
            var agentName = action.split(":")[1];
            var detail = getByPath(state.bootstrap, "agents.agent_details." + agentName, {});
            var current = Boolean(getByPath(detail, "frontend_control.enabled", false));
            state.selectedAgentName = agentName;
            applyAgentWorkbenchResponse(await postJson("/api/agents/frontend", { agent_name: agentName, enabled: !current }), "Website state updated.");
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action.indexOf("set-default-website:") === 0) {
            var defaultWebsiteName = action.substring("set-default-website:".length);
            if (!defaultWebsiteName) {
                return;
            }
            var defaultResp = await postJson("/api/agent-websites/default", { agent_name: defaultWebsiteName });
            if (defaultResp && defaultResp.success) {
                await refreshBootstrap("Default website set to " + (getByPath(defaultResp, "default_website.title", defaultWebsiteName) || defaultWebsiteName) + ".");
            } else {
                setNotice("error", getByPath(defaultResp, "error", "Failed to set the default website."));
            }
            return;
        }
        if (action.indexOf("agent-website-auth:") === 0) {
            var authParts = action.substring("agent-website-auth:".length).split(":");
            var authAgentName = authParts[0] || "";
            var authMode = authParts[1] || "";
            if (!authAgentName || !["totp", "open", "default"].includes(authMode)) {
                return;
            }
            var authDraft = snapshotPageForm();
            var authResp = await postJson("/api/agent-websites/" + encodeURIComponent(authAgentName) + "/auth", { mode: authMode });
            if (authResp && authResp.success) {
                await refreshBootstrap(authMode === "totp" ? "OTP is required for " + authAgentName + "." : (authMode === "open" ? "OTP is not required for " + authAgentName + "." : "Default OTP policy restored for " + authAgentName + "."));
                restorePageDraft(authDraft);
                renderApp();
            } else {
                setNotice("error", getByPath(authResp, "error", "Agent website OTP setting failed."));
            }
            return;
        }
        if (action === "hosting-save" || action === "hosting-start" || action === "hosting-disable") {
            var hostingDraft = clone(getByPath(state.forms, "page", {}));
            delete hostingDraft.websiteHosting;
            var hostingPayload = {
                agent_name: getByPath(state.forms, "page.websiteHosting.agent_name", ""),
                enabled: action === "hosting-disable" ? false : Boolean(getByPath(state.forms, "page.websiteHosting.enabled", true)),
                auto_start_on_boot: Boolean(getByPath(state.forms, "page.websiteHosting.auto_start_on_boot", false)),
                start: action === "hosting-start"
            };
            if (action === "hosting-start") {
                hostingPayload.enabled = true;
            }
            var hostingResp = await postJson("/api/tunnelmole/website-hosting", hostingPayload);
            if (hostingResp && hostingResp.success) {
                await refreshBootstrap(action === "hosting-disable" ? "Public website turned off." : (action === "hosting-start" ? "Public website is starting." : "Website choice saved."));
                restorePageDraft(hostingDraft);
                renderApp();
            } else {
                setNotice("error", getByPath(hostingResp, "error", "Website management update failed."));
            }
            return;
        }
        if (action === "agent-websites-security-save") {
            var securityDraft = snapshotPageForm();
            var secResp = await postJson("/api/agent-websites/security", {
                require_otp: Boolean(getByPath(state.forms, "page.agentWebsitesSecurity.require_otp", false)),
                disable_otp: Boolean(getByPath(state.forms, "page.agentWebsitesSecurity.disable_otp", false)),
                shared_session_enabled: Boolean(getByPath(state.forms, "page.agentWebsitesSecurity.shared_session_enabled", false)),
                shared_session_ttl_days: Number(getByPath(state.forms, "page.agentWebsitesSecurity.shared_session_ttl_days", 30))
            });
            if (secResp && secResp.success) {
                await refreshBootstrap("Agent website security settings saved.");
                restorePageDraft(securityDraft);
                renderApp();
            } else {
                setNotice("error", getByPath(secResp, "error", "Failed to save agent website security settings."));
            }
            return;
        }
        if (action === "agent-sessions-sign-out-all") {
            var signOutResp = await postJson("/api/agent-websites/sessions/sign-out-all", {});
            if (signOutResp && signOutResp.success) {
                setNotice("success", "Signed out of " + String(getByPath(signOutResp, "sessions_invalidated", 0)) + " agent session(s).");
            } else {
                setNotice("error", getByPath(signOutResp, "error", "Failed to sign out agent sessions."));
            }
            return;
        }
        if (action === "agent-frontend-route") {
            var routeAgentName = state.selectedAgentName;
            if (!routeAgentName) {
                return;
            }
            applyAgentWorkbenchResponse(await postJson("/api/agents/frontend", {
                agent_name: routeAgentName,
                route_mode: getByPath(state.forms, "agentWorkbench.frontend_route_mode", "path_proxy")
            }), "Website route mode updated.");
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action === "agent-scaffold") {
            applyAgentWorkbenchResponse(await postJson("/api/builder/create", {
                name: getByPath(state.forms, "agentWorkbench.name", ""),
                description: getByPath(state.forms, "agentWorkbench.description", ""),
                tool_name: getByPath(state.forms, "agentWorkbench.tool_name", "handle_request"),
                tool_description: getByPath(state.forms, "agentWorkbench.tool_description", "")
            }), "Workspace agent draft created.");
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action === "agent-workbench-reload") {
            await ensureAgentWorkbenchDetail(true, true);
            setNotice("success", "Agent studio reloaded.");
            return;
        }
        if (action.indexOf("agent-workbench-tab:") === 0) {
            state.agentWorkbench.activeTab = action.split(":")[1] || "builder";
            renderApp();
            return;
        }
        if (action === "agent-workbench-copy-path") {
            var selectedWorkbenchDetail = state.agentWorkbench.detail;
            var copyPath = agentFrontendCopyPath(selectedWorkbenchDetail || {});
            if (copyPath) {
                await copyText(copyPath);
                setNotice("success", "Website path copied to clipboard.");
            }
            return;
        }
        if (action === "agent-workbench-clone") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/clone", {}), "Workspace draft cloned.");
            return;
        }
        if (action === "agent-workbench-save-instructions") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/instructions", {
                description: getByPath(state.forms, "agentWorkbench.draft_description", ""),
                instructions: getByPath(state.forms, "agentWorkbench.draft_instructions", "")
            }), "Draft instructions saved.");
            return;
        }
        if (action === "agent-workbench-scaffold-frontend") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/frontend/scaffold", {
                ui_purpose: getByPath(state.forms, "agentWorkbench.frontend_ui_purpose", ""),
                app_title: getByPath(state.forms, "agentWorkbench.frontend_app_title", ""),
                local_port: getByPath(state.forms, "agentWorkbench.frontend_local_port", 8094),
                frontend_stack: getByPath(state.forms, "agentWorkbench.frontend_stack", "fastapi_static"),
                backend_stack: getByPath(state.forms, "agentWorkbench.backend_stack", "python_fastapi")
            }), "Draft website scaffold created.");
            return;
        }
        if (action === "agent-workbench-save-manifest") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/frontend/manifest", {
                title: getByPath(state.forms, "agentWorkbench.frontend_title", ""),
                description: getByPath(state.forms, "agentWorkbench.frontend_description", ""),
                entry_path: getByPath(state.forms, "agentWorkbench.frontend_entry_path", "/"),
                recommended_port: getByPath(state.forms, "agentWorkbench.frontend_recommended_port", ""),
                requires_proxy_registration: getByPath(state.forms, "agentWorkbench.frontend_requires_proxy", true),
                frontend_stack: getByPath(state.forms, "agentWorkbench.frontend_stack", "fastapi_static"),
                backend_stack: getByPath(state.forms, "agentWorkbench.backend_stack", "python_fastapi")
            }), "Draft website details saved.");
            return;
        }
        if (action === "agent-workbench-test") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/test", {}), "Draft structural check completed.");
            return;
        }
        if (action === "agent-workbench-publish") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/publish", {
                install_after_publish: getByPath(state.forms, "agentWorkbench.install_after_publish", false)
            }), "Draft published. Restart AutoYou AI to load it.");
            return;
        }
        if (action === "agent-workbench-discard") {
            applyAgentWorkbenchResponse(await postJson("/api/agents/workbench/" + encodeURIComponent(state.selectedAgentName) + "/discard", {}), "Workspace draft discarded.");
            await ensureAgentWorkbenchDetail(true, true);
            return;
        }
        if (action === "instructions-reload") {
            await ensureInstructions(true);
            setNotice("success", "Prompt instructions reloaded.");
            return;
        }
        if (action === "instructions-revert") {
            await requestJson("/api/agent-instructions/revert", { method: "POST" });
            await ensureInstructions(true);
            setNotice("success", "Prompt instructions reverted to fallback.");
            return;
        }
        if (action === "instructions-save-raw") {
            await postJson("/api/agent-instructions", { instructions: getByPath(state.forms, "agentWorkbench.raw_instructions", "") });
            await ensureInstructions(true);
            setNotice("success", "Raw prompt updated.");
            return;
        }
        if (action === "instructions-save-sections") {
            var sectionPayload = (getByPath(state.instructions, "payload.sections", []) || []).map(function (section) {
                return { variable: section.variable, value: getByPath(state.forms, "agentWorkbench.section_" + section.variable, "") };
            });
            await postJson("/api/agent-instructions/sections", { sections: sectionPayload });
            await ensureInstructions(true);
            setNotice("success", "Prompt sections updated.");
            return;
        }
        if (action.indexOf("instructions-section:") === 0) {
            state.instructions.selectedVariable = action.split(":")[1];
            renderApp();
            return;
        }
        if (action.indexOf("instructions-mode:") === 0) {
            state.instructions.mode = action.split(":")[1];
            renderApp();
            return;
        }
        if (action === "save-page") {
            await patchConfig({
                autoyou_page: {
                    port: getByPath(state.forms, "page.port", 8067),
                    auto_start: getByPath(state.forms, "page.auto_start", true),
                    feed_window_days: getByPath(state.forms, "page.feed_window_days", 0),
                    theme: getByPath(state.forms, "page.theme", "light"),
                    custom_forward_enabled: getByPath(state.forms, "page.custom_forward_enabled", false),
                    custom_forward_port: getByPath(state.forms, "page.custom_forward_port", 8067),
                    advertised_websites: getByPath(state.forms, "page.advertisedWebsites", []),
                    bookmarks: getByPath(state.forms, "page.bookmarks", [])
                }
            }, "Page settings updated.");
            return;
        }
        if (action === "save-page-access") {
            await patchConfig({
                autoyou_page: {
                    custom_forward_enabled: getByPath(state.forms, "page.custom_forward_enabled", false),
                    custom_forward_port: getByPath(state.forms, "page.custom_forward_port", 8067)
                }
            }, "Browser forwarding updated.");
            return;
        }
        if (action === "save-permissions-audio") {
            await savePermissions([
                "video_call_enabled", "audio_call_enabled", "audio_playback_enabled", "computer_microphone", "computer_sound",
                "ai_audio_replies_enabled", "autoyou_agents_disabled", "voice_call_recording_enabled",
                "background_mode_enabled", "safety_recording_enabled", "location_recording_enabled", "wuift_enabled"
            ], "Audio permissions updated.");
            return;
        }
        if (action === "save-permissions-video") {
            await savePermissions([
                "video_call_recording_enabled", "webcam_sharing_enabled", "api_video_input_enabled", "video_file_playback_enabled"
            ], "Video permissions updated.");
            return;
        }
        if (action === "save-permissions-desktop") {
            await savePermissions([
                "screen_capture_enabled", "screen_send_enabled", "screen_source_enabled",
                "remote_desktop_control_enabled", "meet_auto_approve", "game_mode_enabled"
            ], "Remote Desktop permissions updated.");
            return;
        }
        if (action === "save-permissions-data") {
            await savePermissions(["chat_memory_enabled", "ai_agent_lan_access_enabled"], "Chat and developer access updated.");
            return;
        }
        if (action === "save-permissions-web") {
            await savePermissions(["remote_access_role", "admin_frontend_enabled"], "Paired browser permissions updated.");
            return;
        }
        if (action === "page-add-website") {
            var pageDraft = snapshotPageForm();
            var draft = clone(getByPath(state.forms, "page.newWebsite", {}));
            if (!hasValue(draft.port)) {
                throw new Error("Port is required before adding an advertised website.");
            }
            getByPath(state.forms, "page.advertisedWebsites", []).push(draft);
            setByPath(state.forms, "page.newWebsite", { port: "", label: "", description: "", target_url: "", websocket_enabled: false, enabled: true });
            pageDraft.newWebsite = getByPath(state.forms, "page.newWebsite", {});
            await persistAdvertisedWebsites("Advertised website added.", pageDraft);
            return;
        }
        if (action.indexOf("page-preset-website:") === 0) {
            var presetParts = action.split(":");
            var presetPort = presetParts[1] || "";
            var presetLabel = presetParts[2] || "";
            setByPath(state.forms, "page.newWebsite.port", presetPort);
            setByPath(state.forms, "page.newWebsite.label", presetLabel);
            setNotice("info", "Preset loaded for port " + presetPort + " (" + presetLabel + "). Click 'Add & save website' to save.");
            render();
            return;
        }
        if (action === "page-discover-localhost") {
            state.pageLocalScan = { running: true, discovered: [], checked: true };
            render();
            var portsToProbe = [
                { port: 3000, label: "Next.js / Node" },
                { port: 3001, label: "React / Node" },
                { port: 4321, label: "Astro" },
                { port: 5000, label: "Flask / Python" },
                { port: 5173, label: "Vite / React / Svelte" },
                { port: 8000, label: "FastAPI / Django" },
                { port: 8080, label: "Express / HTTP" },
                { port: 8081, label: "Metro / React Native" },
                { port: 8888, label: "Jupyter / Web" }
            ];
            var discovered = [];
            var probes = portsToProbe.map(function (item) {
                return new Promise(function (resolve) {
                    var img = new Image();
                    var timer = setTimeout(function () {
                        img.src = "";
                        resolve();
                    }, 450);
                    img.onload = function () {
                        clearTimeout(timer);
                        discovered.push(item);
                        resolve();
                    };
                    img.onerror = function () {
                        clearTimeout(timer);
                        discovered.push(item);
                        resolve();
                    };
                    img.src = "http://127.0.0.1:" + item.port + "/favicon.ico?_ay_probe=" + Date.now();
                });
            });
            await Promise.all(probes);
            state.pageLocalScan = {
                running: false,
                discovered: discovered,
                checked: true
            };
            setNotice("info", discovered.length ? ("Discovered " + discovered.length + " active localhost server(s).") : "Scan finished. No common dev servers were responding.");
            render();
            return;
        }
        if (action.indexOf("page-add-discovered:") === 0) {
            var discParts = action.split(":");
            var discPort = discParts[1] || "";
            var discLabel = discParts[2] || ("Local Dev " + discPort);
            var pageDraftForDisc = snapshotPageForm();
            getByPath(state.forms, "page.advertisedWebsites", []).push({
                port: discPort,
                label: discLabel,
                description: "Auto-discovered local developer web application",
                target_url: "",
                websocket_enabled: true,
                enabled: true
            });
            await persistAdvertisedWebsites("Added " + discLabel + " (port " + discPort + ") to advertised websites.", pageDraftForDisc);
            return;
        }
        if (action.indexOf("page-share-website:") === 0) {
            var shareIndex = Number(action.split(":")[1]);
            var siteToShare = getByPath(state.forms, "page.advertisedWebsites." + shareIndex, {});
            var sharePort = siteToShare.port || "";
            var shareLabel = siteToShare.label || ("Local App " + sharePort);
            var shareUrl = "autoyou://share?type=website&port=" + sharePort + "&label=" + encodeURIComponent(shareLabel);
            if (navigator.share) {
                try {
                    await navigator.share({
                        title: shareLabel + " - AutoYou Peer Website",
                        text: "Connect to my localhost web application (" + shareLabel + ") securely via AutoYou P2P:",
                        url: shareUrl
                    });
                    setNotice("success", "Shared " + shareLabel + " via native share.");
                    return;
                } catch (_) { }
            }
            await copyText(shareUrl);
            setNotice("success", "P2P WebRTC share link for " + shareLabel + " copied to clipboard! (" + shareUrl + ")");
            return;
        }
        if (action.indexOf("page-remove-website:") === 0) {
            var pageDraftForRemove = snapshotPageForm();
            var removeIndex = Number(action.split(":")[1]);
            getByPath(state.forms, "page.advertisedWebsites", []).splice(removeIndex, 1);
            await persistAdvertisedWebsites("Advertised website removed.", pageDraftForRemove);
            return;
        }
        if (action === "page-add-bookmark") {
            var pageDraftForBookmark = snapshotPageForm();
            var bookmarkDraft = clone(getByPath(state.forms, "page.newBookmark", {}));
            if (!hasValue(bookmarkDraft.url)) {
                throw new Error("URL is required before adding a bookmark.");
            }
            getByPath(state.forms, "page.bookmarks", []).push(bookmarkDraft);
            setByPath(state.forms, "page.newBookmark", { title: "", url: "", description: "", enabled: true });
            pageDraftForBookmark.newBookmark = getByPath(state.forms, "page.newBookmark", {});
            await persistBookmarks("Bookmark added.", pageDraftForBookmark);
            return;
        }
        if (action.indexOf("page-remove-bookmark:") === 0) {
            var pageDraftForBookmarkRemove = snapshotPageForm();
            var bookmarkRemoveIndex = Number(action.split(":")[1]);
            getByPath(state.forms, "page.bookmarks", []).splice(bookmarkRemoveIndex, 1);
            await persistBookmarks("Bookmark removed.", pageDraftForBookmarkRemove);
            return;
        }
        if (action === "apps-copy-link") {
            var appsLink = agentAppsUrl();
            if (appsLink) {
                await copyText(/^[a-z][a-z0-9+.-]*:/i.test(appsLink) ? appsLink : window.location.origin + appsLink);
                setNotice("success", "Agent Apps link copied to clipboard.");
            }
            return;
        }
        if (action.indexOf("page-copy-bookmark:") === 0) {
            var bookmarkCopyIndex = Number(action.split(":")[1]);
            var bookmarkCopyUrl = getByPath(state.forms, "page.bookmarks." + bookmarkCopyIndex + ".url", "");
            if (bookmarkCopyUrl) {
                await copyText(bookmarkCopyUrl);
                setNotice("success", "Bookmark URL copied to clipboard.");
            }
            return;
        }
        if (action === "page-clear-bookmarks") {
            var pageDraftForBookmarkClear = snapshotPageForm();
            setByPath(state.forms, "page.bookmarks", []);
            await persistBookmarks("Bookmarks cleared.", pageDraftForBookmarkClear);
            return;
        }
        if (action === "save-telegram") {
            await patchConfig({ telegram: getByPath(state.forms, "messaging.telegram", {}) }, "Telegram Bot settings updated.");
            await refreshTelegramSenders(false);
            return;
        }
        if (action === "telegram-start-discovery") {
            setByPath(state.forms, "messaging.telegram.access_gate_enabled", true);
            await patchConfig({ telegram: getByPath(state.forms, "messaging.telegram", {}) }, "Telegram Bot discovery started. Send a message to the bot, then refresh senders.");
            await refreshTelegramSenders(false);
            return;
        }
        if (action === "telegram-refresh-senders") {
            await refreshTelegramSenders(true);
            return;
        }
        if (action === "telegram-link-refresh") {
            state.operations.telegramLink = await requestJson("/api/telegram/link");
            delete state.operations.errors.telegramLink;
            setNotice("success", "Telegram Link status refreshed.");
            return;
        }
        if (action === "telegram-link-toggle") {
            var linkOn = Boolean(getByPath(state.operations, "telegramLink.enabled", false));
            await updateTelegramLink({ enabled: !linkOn }, linkOn ? "Telegram Link is off." : "Telegram Link is on.");
            return;
        }
        if (action === "telegram-link-allow-new") {
            var acceptingNew = Boolean(getByPath(state.operations, "telegramLink.allow_new_devices", true));
            await updateTelegramLink({ allow_new_devices: !acceptingNew }, acceptingNew ? "Only the listed device bots can pair now." : "New device bots can pair again.");
            return;
        }
        if (action.indexOf("telegram-link-forget:") === 0) {
            await updateTelegramLink({ remove_device: action.slice("telegram-link-forget:".length) }, "Device bot removed.");
            return;
        }
        if (action === "telegram-approve-selected") {
            var selectedTelegramSenderIds = telegramSenderSelection();
            if (!selectedTelegramSenderIds.length) {
                throw new Error("Select at least one discovered Telegram Bot sender.");
            }
            var telegramApprovalResponse = await postJson("/api/telegram/senders/approve", {
                sender_ids: selectedTelegramSenderIds
            });
            if (telegramApprovalResponse.bootstrap) {
                applyBootstrap(telegramApprovalResponse.bootstrap);
            }
            state.operations.telegramSenders = telegramApprovalResponse;
            state.operations.stale = false;
            delete state.operations.errors.telegramSenders;
            setByPath(state.forms, "messaging.telegram.acl_sender_ids", joinList(getByPath(telegramApprovalResponse, "approved_sender_ids", telegramApprovedSenderIds())));
            setByPath(state.forms, "messaging.telegram.access_gate_enabled", true);
            setNotice("success", getByPath(telegramApprovalResponse, "message", "Telegram Bot sender approval list updated."));
            return;
        }
        if (action === "save-telegram-user") {
            await patchConfig({ telegram_user: telegramUserConfigPayload() }, "Telegram User settings updated.");
            return;
        }
        if (action === "telegram-user-connect") {
            setByPath(state.forms, "messaging.telegramUser.enabled", true);
            await patchConfig({ telegram_user: telegramUserConfigPayload() }, "Telegram User settings saved.");
            var telegramUserQr = await requestJson("/api/telegram-user/qr");
            if (Boolean(getByPath(telegramUserQr, "connected", false)) || normalizeStatusToken(getByPath(telegramUserQr, "status", "")) === "connected") {
                await refreshBootstrap("Telegram User connected.");
                await ensureOperationsData(true);
                return;
            }
            openTelegramUserQrModal(telegramUserQr);
            return;
        }
        if (action === "telegram-user-2fa") {
            var telegramUserPassword = String(getByPath(state.forms, "messaging.telegramUser.password", "") || "").trim();
            if (!telegramUserPassword) {
                throw new Error("Enter your Telegram password to finish connecting.");
            }
            setByPath(state.forms, "messaging.telegramUser.password", "");
            var telegramUserPasswordResult = await postJson("/api/telegram-user/2fa", { password: telegramUserPassword });
            if (Boolean(getByPath(telegramUserPasswordResult, "connected", false)) || normalizeStatusToken(getByPath(telegramUserPasswordResult, "status", "")) === "connected") {
                setModal(null);
                await refreshBootstrap("Telegram User connected.");
                await ensureOperationsData(true);
                return;
            }
            var refreshedTelegramUserQr = await requestJson("/api/telegram-user/qr");
            openTelegramUserQrModal(refreshedTelegramUserQr);
            return;
        }
        if (action === "telegram-user-restart") {
            await requestJson("/api/telegram-user/restart", { method: "POST" });
            await refreshBootstrap("Telegram User restarted.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "telegram-user-disconnect") {
            if (!window.confirm("Disconnect Telegram User from this server? Saved Messages will stop until you connect it again.")) {
                return;
            }
            await requestJson("/api/telegram-user/disconnect", { method: "POST" });
            await refreshBootstrap("Telegram User disconnected.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "save-signal") {
            await patchConfig({ signal: getByPath(state.forms, "messaging.signal", {}) }, "Signal settings updated.");
            return;
        }
        if (action === "save-whatsapp") {
            await patchConfig({ whatsapp: getByPath(state.forms, "messaging.whatsapp", {}) }, "WhatsApp settings updated.");
            return;
        }
        if (action === "mcp-generate-token") {
            var currentMcpStatus = getByPath(state.bootstrap, "status.mcp", {});
            if (getByPath(currentMcpStatus, "configured", false) && !window.confirm("Replace the saved MCP token? The adapter will need the new matching config before it can reconnect.")) {
                return;
            }
            var mcpToken = generateMcpSecret("autoyou_mcp_");
            var mcpConfig = Object.assign({}, clone(getByPath(state.forms, "messaging.mcp", {})) || {}, {
                enabled: true,
                api_token: mcpToken,
                clear_api_token: false
            });
            await patchConfig({ mcp: mcpConfig }, "Secure MCP token saved. Download the matching adapter config to continue.");
            state.mcpSetup.generatedToken = mcpToken;
            state.mcpSetup.configDownloaded = false;
            setByPath(state.forms, "messaging.mcp.enabled", true);
            setByPath(state.forms, "messaging.mcp.api_token", "");
            setByPath(state.forms, "messaging.mcp.clear_api_token", false);
            renderApp();
            return;
        }
        if (action === "mcp-download-config") {
            downloadMcpAdapterConfig();
            setNotice("success", "Private adapter config downloaded. Keep it private, install the adapter package, then start it with the file path.");
            return;
        }
        if (action === "save-mcp") {
            var mcpSavePayload = getByPath(state.forms, "messaging.mcp", {});
            var mcpSaveStatus = getByPath(state.bootstrap, "status.mcp", {});
            var clearingMcpToken = Boolean(getByPath(mcpSavePayload, "clear_api_token", false));
            var replacingMcpToken = Boolean(String(getByPath(mcpSavePayload, "api_token", "") || "").trim());
            if (clearingMcpToken && getByPath(mcpSaveStatus, "configured", false) && !window.confirm("Clear the token saved in AutoYou settings? A token in AutoYou-Server/.env will remain active as a fallback.")) {
                return;
            }
            if (!clearingMcpToken && replacingMcpToken && getByPath(mcpSaveStatus, "configured", false) && !window.confirm("Replace the saved MCP token? The adapter must receive the matching new config before it can reconnect.")) {
                return;
            }
            await patchConfig({ mcp: mcpSavePayload }, "AutoYou MCP settings updated.");
            return;
        }
        if (action === "save-video-call") {
            var videoCallPayload = speechPayload();
            videoCallPayload.video_call = videoCallFormPayload();
            await patchConfig(videoCallPayload, "Video call settings updated.");
            await ensureOperationsData(true);
            await ensureMediaDeviceData(false);
            await ensureSpeechData(true);
            return;
        }
        if (action === "secure-desktop-install") {
            var installResponse = await postJson("/api/webrtc/remote-desktop/secure-desktop/install", {});
            setNotice("success", (installResponse && installResponse.detail) || "Approve the Windows prompt on this computer to finish installing.");
            return;
        }
        if (action === "secure-desktop-check") {
            var checkResponse = await postJson("/api/webrtc/remote-desktop/secure-desktop/status", {});
            await ensureOperationsData(true);
            var checkStatus = (checkResponse && checkResponse.status) || {};
            setNotice(checkStatus.reachable ? "success" : "error", checkStatus.reachable
                ? "The lock screen helper is running."
                : (checkStatus.installed ? "The lock screen helper is installed but not responding. Restart the AutoYouSecureDesktop service." : "The lock screen helper is not installed."));
            return;
        }
        if (action === "video-file-play" || action === "video-file-restart") {
            await postJson("/api/webrtc/video-file/play", { restart: action === "video-file-restart" });
            await ensureOperationsData(true);
            setNotice("success", action === "video-file-restart" ? "Video file restarted." : "Video file playback started.");
            return;
        }
        if (action === "video-file-pause") {
            await postJson("/api/webrtc/video-file/pause", {});
            await ensureOperationsData(true);
            setNotice("success", "Video file playback paused.");
            return;
        }
        if (action === "telegram-allow-code") {
            var allowResponse = await postJson("/api/admin/telegram/allow-code", {});
            setModal({
                title: "Telegram Bot allow code",
                description: "Share this one-time allow code with the user you want to approve.",
                text: getByPath(allowResponse, "allow_code", ""),
                helper: "This also enables the Telegram Bot access gate if it was off.",
                copyValue: getByPath(allowResponse, "allow_code", "")
            });
            return;
        }
        if (action === "signal-restart") {
            await requestJson("/api/signal/restart", { method: "POST" });
            await refreshBootstrap("Signal service restarted.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "signal-cleanup") {
            await requestJson("/api/signal/cleanup", { method: "POST" });
            await refreshBootstrap("Signal pairing cleaned up.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "refresh-pairing-qr" && isPairingQrModal(state.modal)) {
            await refreshPairingQrModal(true);
            return;
        }
        if (action === "signal-qr") {
            var signalQr = await requestJson("/api/signal/qr");
            setModal({
                kind: "pairing-qr",
                platform: "signal",
                title: "Signal QR",
                description: "Scan this QR only with a Signal account you own or control. Signal is optional and unaffiliated; AutoYou processes only Notes-to-Self/self-destination messages for the paired owner.",
                imageUrl: signalQr.qr_url,
                fetchedAt: Date.now(),
                helper: signalQr.error || signalQr.device_name || "Signal pairing"
            });
            return;
        }
        if (action === "whatsapp-qr") {
            var whatsappQr = await requestJson("/api/whatsapp/qr");
            setModal({
                kind: "pairing-qr",
                platform: "whatsapp",
                title: "WhatsApp QR",
                description: "Scan this QR only with your own WhatsApp account. WhatsApp is optional and unaffiliated; AutoYou processes verified self-chat messages for the QR-paired owner and ignores non-self chats.",
                imageUrl: whatsappQr.qr_url,
                fetchedAt: Date.now(),
                helper: whatsappQr.error || whatsappQr.device_name || "WhatsApp pairing"
            });
            return;
        }
        if (action === "whatsapp-restart") {
            await requestJson("/api/whatsapp/restart", { method: "POST" });
            await refreshBootstrap("WhatsApp service restarted.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "whatsapp-reset") {
            await requestJson("/api/whatsapp/reset", { method: "POST" });
            await refreshBootstrap("WhatsApp session reset.");
            await ensureOperationsData(true);
            return;
        }
        if (action === "ops-refresh") {
            await Promise.all([
                ensureOperationsData(true),
                ensureLocalPairInfo(true).catch(function () {})
            ]);
            setNotice("success", "Live View status refreshed.");
            return;
        }
        if (action === "refresh-webrtc-devices") {
            await Promise.all([
                ensureMediaDeviceData(true),
                ensureOperationsData(true)
            ]);
            setNotice("success", "Audio, camera, and display devices refreshed.");
            return;
        }
        if (action.indexOf("live-target-client:") === 0) {
            var targetIndex = Number(action.split(":")[1]);
            var datachannel = state.operations.datachannel || {};
            var connections = getByPath(datachannel, "connections", []);
            var targetSessionId = "";
            if (Array.isArray(connections) && connections[targetIndex]) {
                targetSessionId = String(getByPath(connections[targetIndex], "session_id", ""));
            } else {
                var lastPings = getByPath(datachannel, "last_ping_timestamps", {});
                var sessionIds = Object.keys(lastPings || {}).sort();
                targetSessionId = String(sessionIds[targetIndex] || "");
            }
            if (targetSessionId) {
                setByPath(state.forms, "liveOps.session_id", targetSessionId);
                renderApp();
            }
            return;
        }
        if (action.indexOf("live-target-session:") === 0) {
            var targetSessionId = action.split(":")[1] || "";
            setByPath(state.forms, "liveOps.session_id", targetSessionId);
            renderApp();
            return;
        }
        if (action === "send-telegram-direct") {
            var telegramPayload = {
                chat_id: getByPath(state.forms, "liveOps.telegram_chat_id", ""),
                message: getByPath(state.forms, "liveOps.telegram_message", "")
            };
            var replyToId = getByPath(state.forms, "liveOps.telegram_reply_to_message_id", "");
            if (hasValue(replyToId)) {
                telegramPayload.reply_to_message_id = replyToId;
            }
            await postJson("/api/telegram/send", telegramPayload);
            setByPath(state.forms, "liveOps.telegram_message", "");
            setNotice("success", "Telegram Bot message sent.");
            return;
        }
        if (action === "send-telegram-user-direct") {
            await postJson("/api/telegram-user/send", {
                message: getByPath(state.forms, "liveOps.telegram_user_message", "")
            });
            setByPath(state.forms, "liveOps.telegram_user_message", "");
            await ensureOperationsData(true);
            setNotice("success", "Message sent to Saved Messages.");
            return;
        }
        if (action === "send-signal-direct") {
            await postJson("/api/signal/send", {
                to: getByPath(state.forms, "liveOps.signal_to", ""),
                message: getByPath(state.forms, "liveOps.signal_message", "")
            });
            setByPath(state.forms, "liveOps.signal_message", "");
            await ensureOperationsData(true);
            setNotice("success", "Signal message sent.");
            return;
        }
        if (action === "send-whatsapp-direct") {
            await postJson("/api/whatsapp/send", {
                to: getByPath(state.forms, "liveOps.whatsapp_to", ""),
                message: getByPath(state.forms, "liveOps.whatsapp_message", "")
            });
            setByPath(state.forms, "liveOps.whatsapp_message", "");
            setNotice("success", "WhatsApp message sent.");
            return;
        }
        if (action === "send-webrtc-direct") {
            await postJson("/api/webrtc/send", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", ""),
                message: getByPath(state.forms, "liveOps.webrtc_message", "")
            });
            setByPath(state.forms, "liveOps.webrtc_message", "");
            await ensureOperationsData(true);
            setNotice("success", "Browser message sent.");
            return;
        }
        if (action === "webrtc-playback-status") {
            state.operations.playbackStatus = getByPath(await postJson("/api/webrtc/playback/status", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", "")
            }), "status", {});
            renderApp();
            setNotice("success", "Playback status refreshed.");
            return;
        }
        if (action === "webrtc-playback-play") {
            state.operations.playbackStatus = getByPath(await postJson("/api/webrtc/playback/play", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", ""),
                file_path: getByPath(state.forms, "liveOps.playback_file_path", "")
            }), "status", {});
            renderApp();
            setNotice("success", "Playback started.");
            return;
        }
        if (action === "webrtc-playback-pause") {
            state.operations.playbackStatus = getByPath(await postJson("/api/webrtc/playback/pause", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", "")
            }), "status", {});
            renderApp();
            setNotice("success", "Playback paused.");
            return;
        }
        if (action === "webrtc-playback-resume") {
            state.operations.playbackStatus = getByPath(await postJson("/api/webrtc/playback/resume", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", "")
            }), "status", {});
            renderApp();
            setNotice("success", "Playback resumed.");
            return;
        }
        if (action === "webrtc-playback-stop") {
            state.operations.playbackStatus = getByPath(await postJson("/api/webrtc/playback/stop", {
                session_id: getByPath(state.forms, "liveOps.session_id", ""),
                owner_key: getByPath(state.forms, "liveOps.owner_key", "")
            }), "status", {});
            renderApp();
            setNotice("success", "Playback stopped.");
            return;
        }
        if (action === "save-speech") {
            await patchConfig(speechPayload(), "Speech settings updated.");
            await ensureSpeechData(true);
            return;
        }
        if (action === "speech-refresh") {
            await ensureSpeechData(true);
            setNotice("success", "Speech model status refreshed.");
            return;
        }
        if (action.indexOf("speech-use-model:") === 0) {
            var selectedSpeechModel = element ? (element.getAttribute("data-model") || "") : "";
            setByPath(state.forms, "speech.stt_model", selectedSpeechModel || action.split(":").slice(1).join(":"));
            await patchConfig(speechPayload(), "Speech settings updated.");
            await ensureSpeechData(true);
            return;
        }
        if (action.indexOf("speech-download-model:") === 0) {
            var librarySpeechModel = element ? (element.getAttribute("data-model") || "") : "";
            setByPath(state.forms, "speech.download_model", librarySpeechModel || action.split(":").slice(1).join(":"));
            await postJson("/api/speech-models/download", { model: getByPath(state.forms, "speech.download_model", "") });
            await refreshSpeechDownloads(true);
            setNotice("success", "Speech model download started.");
            return;
        }
        if (action === "speech-download") {
            await postJson("/api/speech-models/download", { model: getByPath(state.forms, "speech.download_model", "") });
            await refreshSpeechDownloads(true);
            setNotice("success", "Speech model download started.");
            return;
        }
        if (action.indexOf("speech-download-native:") === 0) {
            await postJson("/api/speech-models/download", { model: action.slice("speech-download-native:".length) });
            await refreshSpeechDownloads(true);
            setNotice("success", "Native TTS model download started. Installed models work offline.");
            return;
        }
        if (action === "speech-download-emotivoice") {
            var emotivoiceStatus = getByPath(state.speechLibrary, "status.emotivoice", {});
            var emotivoiceModelDir = getByPath(emotivoiceStatus, "model_dir", "the configured voice-model workspace");
            var emotivoiceConsent = "Download the EmotiVoice checkpoints and pronunciation data to " + emotivoiceModelDir + "?\n\nThe checkpoints are not bundled with AutoYou. Their model cards do not clearly state redistribution terms; review those terms before continuing. This download is administrator-initiated.";
            if (!window.confirm(emotivoiceConsent)) {
                return;
            }
            await postJson("/api/speech-models/download", { model: "emotivoice" });
            await refreshSpeechDownloads(true);
            setNotice("success", "EmotiVoice model download started. It may take several minutes.");
            return;
        }
        if (action.indexOf("speech-delete-model:") === 0) {
            var deleteSpeechModel = element ? (element.getAttribute("data-model") || "") : "";
            deleteSpeechModel = deleteSpeechModel || action.split(":").slice(1).join(":");
            if (!window.confirm("Delete cached STT model \"" + deleteSpeechModel + "\"? This removes it from the local cache and cannot be undone.")) {
                return;
            }
            var deleteSpeechResult = await postJson("/api/speech-models/delete", { model: deleteSpeechModel });
            await ensureSpeechData(true);
            if (getByPath(deleteSpeechResult, "warning", "")) {
                setNotice("warning", getByPath(deleteSpeechResult, "warning", ""));
            } else {
                setNotice("success", getByPath(deleteSpeechResult, "message", "Speech model deleted."));
            }
            return;
        }
        if (action === "cloud-activate") {
            await requestJson("/api/cloud/activate", { method: "POST" });
            setNotice("success", "This server is now active for Cloud Pair requests.");
            Promise.all([refreshBootstrap(), ensureOperationsData(true)]).catch(function (error) {
                console.warn("Cloud activation succeeded, but its status refresh failed:", error);
            });
            return;
        }
        if (action === "cloud-reregister") {
            await requestJson("/api/cloud/reregister", { method: "POST" });
            setNotice("success", "Cloud link reconnect requested.");
            Promise.all([refreshBootstrap(), ensureOperationsData(true)]).catch(function (error) {
                console.warn("Cloud reconnect succeeded, but its status refresh failed:", error);
            });
            return;
        }
        if (action === "cloud-push-client") {
            var pushResult = await postJson("/api/cloud/push-client", {});
            await ensureOperationsData(true);
            setNotice("success", getByPath(pushResult, "message", getByPath(pushResult, "detail", "Client connection request sent.")));
            return;
        }
        if (action === "cloud-notify-client") {
            var notifyResult = await postJson("/api/cloud/notify-client", {
                title: getByPath(state.forms, "liveOps.cloud_notify_title", "AutoYou"),
                body: getByPath(state.forms, "liveOps.cloud_notify_body", ""),
                category: getByPath(state.forms, "liveOps.cloud_notify_category", "admin")
            });
            await ensureOperationsData(true);
            var rails = [];
            if (getByPath(notifyResult, "sse_delivered", false)) rails.push("live cloud link");
            if (Number(getByPath(notifyResult, "apns_sent", 0)) > 0) rails.push("Apple devices " + String(getByPath(notifyResult, "apns_sent", 0)));
            if (Number(getByPath(notifyResult, "fcm_sent", 0)) > 0) rails.push("Android devices " + String(getByPath(notifyResult, "fcm_sent", 0)));
            setNotice("success", rails.length ? ("Notification sent via " + rails.join(", ") + ".") : "Notification request accepted by AutoYou Cloud.");
            return;
        }
        if (action === "save-tunnelmole") {
            await patchConfig({ tunnelmole: getByPath(state.forms, "connectivity.tunnelmole", {}) }, "Public link settings updated.");
            return;
        }
        if (action === "save-bluetooth-pairing") {
            await patchConfig({ bluetooth_pairing: getByPath(state.forms, "connectivity.bluetoothPairing", {}) }, "Bluetooth Pair settings updated.");
            return;
        }
        if (action === "ice-parse-append" || action === "ice-parse-replace") {
            var currentIce = [];
            try {
                currentIce = JSON.parse(getByPath(state.forms, "connectivity.iceServersText", "[]"));
            } catch (error) {
                currentIce = [];
            }
            var parseResult = await postJson("/api/rtc/parse", {
                text: getByPath(state.forms, "connectivity.iceImportText", ""),
                mode: action === "ice-parse-replace" ? "replace" : "append",
                existing: { iceServers: currentIce }
            });
            setByPath(state.forms, "connectivity.iceServersText", JSON.stringify(getByPath(parseResult, "config.iceServers", []), null, 2));
            setNotice("success", "Connection helpers updated from pasted input.");
            renderApp();
            return;
        }
        if (action === "save-ice") {
            var rawIce = getByPath(state.forms, "connectivity.iceServersText", "[]");
            var parsedIce = JSON.parse(rawIce);
            await patchConfig({ rtc: { iceServers: parsedIce } }, "Connection helper settings updated.");
            return;
        }
        if (action === "security-generate-password") {
            setSecurityPasswordDraft(generateRandomPassword(24));
            state.securityPasswordVisible = true;
            renderApp();
            setNotice("success", "Generated a new server password draft. Save it when ready.");
            return;
        }
        if (action === "security-toggle-password") {
            state.securityPasswordVisible = !state.securityPasswordVisible;
            renderApp();
            return;
        }
        if (action === "security-copy-password") {
            var passwordDraft = String(getByPath(state.forms, "security.new_password", "") || "");
            if (!passwordDraft) {
                throw new Error("Generate or enter a password before copying.");
            }
            try {
                await copyText(passwordDraft);
                setNotice("success", "Password copied.");
            } catch (error) {
                state.securityPasswordVisible = true;
                setNotice("info", "Clipboard blocked. Password selected; press Ctrl+C or Command+C to copy.");
                window.requestAnimationFrame(selectSecurityPasswordDraft);
            }
            return;
        }
        if (action === "security-save-baseline") {
            var changed = [];
            var desiredSecurityMode = getByPath(state.forms, "security.mode", "secure");
            var shouldUpdateMode = desiredSecurityMode !== savedSecurityMode();
            var desiredSecurityTier = normalizeSecurityTier(getByPath(state.forms, "security.tier", "B"));
            var shouldUpdateTier = desiredSecurityTier !== savedSecurityTier();
            var hasPasswordDraft = hasValue(getByPath(state.forms, "security.new_password", "")) || hasValue(getByPath(state.forms, "security.confirm_password", ""));
            if (hasPasswordDraft) {
                await saveSecurityPasswordSelection();
                changed.push("password");
            }
            if (shouldUpdateMode) {
                await saveSecurityModeSelection(desiredSecurityMode);
                changed.push("security mode");
            }
            if (shouldUpdateTier) {
                await saveSecurityTierSelection(desiredSecurityTier);
                changed.push("pairing tier");
            }
            if (!changed.length) {
                await refreshSetupSecurityStep();
                setNotice("success", "Security baseline already matches the saved settings. Continue to AI & Models when ready.");
                return;
            }
            setNotice("success", "Updated " + changed.join(" and ") + ". Next step: AI & Models.");
            return;
        }
        if (action === "security-save-mode") {
            await saveSecurityModeSelection();
            setNotice("success", "Security mode updated.");
            return;
        }
        if (action === "security-save-tier") {
            await saveSecurityTierSelection();
            setNotice("success", "Pairing security tier updated.");
            return;
        }
        if (action === "security-save-password") {
            await saveSecurityPasswordSelection();
            setNotice("success", "Password updated.");
            return;
        }
        if (action === "security-rotate-storage-key") {
            var storageRotation = await rotateSecureStorageKey();
            var storageStatus = getByPath(storageRotation, "secure_storage", {});
            setNotice("success", "Maximus storage key rotated; " + String(getByPath(storageStatus, "files_rekeyed", 0)) + " protected file(s) re-encrypted.");
            return;
        }
        if (action === "totp-generate") {
            var generated = await postJson("/admin/security/totp/generate", { target: "pairing" });
            showTotpSecretModal(generated, "Authenticator QR ready", "Scan this QR code with your authenticator app or copy the setup link.");
            await refreshBootstrap();
            return;
        }
        if (action === "totp-show-secret") {
            var shown = await postJson("/admin/security/totp/show", { target: "pairing" });
            showTotpSecretModal(shown, "Current authenticator QR", "This QR contains the shared pairing authenticator setup currently saved on the server.");
            return;
        }
        if (action === "totp-show-code") {
            await showTotpCodeModal();
            return;
        }
        if (action === "totp-import") {
            var imported = await postJson("/admin/security/totp/import", { value: getByPath(state.forms, "security.import_totp", ""), target: "pairing" });
            setByPath(state.forms, "security.import_totp", "");
            showTotpSecretModal(imported, "Authenticator imported", "The shared authenticator setup has been updated.");
            await refreshBootstrap();
            return;
        }
        if (action === "totp-delete") {
            await postJson("/admin/security/totp/delete", {});
            await refreshBootstrap("Authenticator setup deleted.");
            return;
        }
        if (action === "settings-export-qr") {
            var qrPayload = await requestJson("/api/settings/export-qr");
            setModal({
                title: "Set up your phone",
                description: "On iOS or Android, open Settings → Automatic Configuration → Scan QR. Confirm the setup, then tap Connect.",
                imageUrl: qrPayload.qr_url,
                helper: "Includes: " + (getByPath(qrPayload, "features.pairing_modes", []).map(function (mode) { return ({ cloud_pair: "Cloud Pair", local_pair: "Local Pair", bluetooth_pair: "Bluetooth Pair", auto_pair: "Auto Pair", otp: "Pair with OTP" })[mode] || ""; }).filter(Boolean).join(", ") || "computer settings") + ". Keep this QR private."
            });
            return;
        }
        if (action === "jailbreak-activate") {
            await requestJson("/api/jailbreak/activate", { method: "POST" });
            await ensureSecurityData(true);
            await ensureInstructions(true);
            setNotice("success", "Prompt Override enabled. The root prompt is now editable at runtime.");
            return;
        }
        if (action === "jailbreak-deactivate") {
            await requestJson("/api/jailbreak/deactivate", { method: "POST" });
            await ensureSecurityData(true);
            await ensureInstructions(true);
            setNotice("success", "Prompt Override disabled.");
            return;
        }
        if (action === "jailbreak-save") {
            await postJson("/api/jailbreak/prompt", { prompt: getByPath(state.forms, "agentWorkbench.jailbreak_prompt", "") });
            await ensureSecurityData(true);
            await ensureInstructions(true);
            setNotice("success", "Prompt Override saved.");
            return;
        }
        if (action === "agent-2fa-create") {
            var label = String(getByPath(state.forms, "agentSecurity.createLabel", "") || "").trim();
            if (!label) {
                setNotice("error", "Enter a label for the new 2FA profile.");
                return;
            }
            var created = await postJson("/api/agent-security/profiles", { label: label });
            state.agentSecurity.lastEnrolment = getByPath(created, "enrolment", null);
            state.agentSecurity.verifyError = null;
            state.agentSecurity.enrolmentVerified = false;
            setByPath(state.forms, "agentSecurity.createLabel", "");
            setByPath(state.forms, "agentSecurity.verifyCode", "");
            await loadAgentSecurityProfiles();
            setNotice("success", "2FA profile created. Scan the QR code, then verify a code to finish.");
            return;
        }
        if (action.indexOf("agent-2fa-verify:") === 0) {
            var verifyProfileId = action.slice("agent-2fa-verify:".length);
            var verifyCode = String(getByPath(state.forms, "agentSecurity.verifyCode", "") || "").trim();
            if (!/^[0-9]{6}$/.test(verifyCode)) {
                state.agentSecurity.verifyError = "Enter the 6-digit code from your authenticator app.";
                state.agentSecurity.enrolmentVerified = false;
                renderApp();
                return;
            }
            var verifyResult = await postJson("/api/agent-security/profiles/" + encodeURIComponent(verifyProfileId) + "/verify", { code: verifyCode });
            if (!getByPath(verifyResult, "verified", false)) {
                state.agentSecurity.verifyError = "That code didn't match. Check your device's clock and try the next code.";
                state.agentSecurity.enrolmentVerified = false;
                renderApp();
                return;
            }
            // Confirmed correct - unlock Done, but keep the secret on screen until
            // the admin explicitly clicks Done. No auto-finish on verify.
            state.agentSecurity.verifyError = null;
            state.agentSecurity.enrolmentVerified = true;
            renderApp();
            setNotice("success", "Code verified. Click Done to finish.");
            return;
        }
        if (action.indexOf("agent-2fa-finish:") === 0) {
            var finishProfileId = action.slice("agent-2fa-finish:".length);
            if (!state.agentSecurity.enrolmentVerified || getByPath(state.agentSecurity.lastEnrolment, "profile_id", "") !== finishProfileId) {
                setNotice("error", "Verify the code first - it has to match before you can finish.");
                return;
            }
            clearAgentSecurityEnrolment();
            setByPath(state.forms, "agentSecurity.verifyCode", "");
            await loadAgentSecurityProfiles();
            setNotice("success", "Authenticator verified. The setup secret has been cleared from this session.");
            return;
        }
        if (action.indexOf("agent-2fa-discard:") === 0) {
            var discardProfileId = action.slice("agent-2fa-discard:".length);
            if (!window.confirm("Discard this 2FA profile? You'll need to scan a new QR code if you continue.")) {
                return;
            }
            await postJson("/api/agent-security/profiles/" + encodeURIComponent(discardProfileId) + "/wipe", {});
            clearAgentSecurityEnrolment();
            setByPath(state.forms, "agentSecurity.verifyCode", "");
            await loadAgentSecurityProfiles();
            setNotice("info", "2FA profile discarded.");
            return;
        }
        if (action.indexOf("agent-2fa-assign:") === 0) {
            var assignId = action.slice("agent-2fa-assign:".length);
            var agentName = String(getByPath(state.forms, "agentSecurity.assign_" + assignId, "") || "").trim();
            if (!agentName) {
                setNotice("error", "Choose an agent website to assign this profile to.");
                return;
            }
            await postJson("/api/agent-security/profiles/" + encodeURIComponent(assignId) + "/assign", { agent_name: agentName });
            setByPath(state.forms, "agentSecurity.assign_" + assignId, "");
            await loadAgentSecurityProfiles();
            setNotice("success", "Profile assigned to " + agentName + ".");
            return;
        }
        if (action.indexOf("agent-2fa-unassign:") === 0) {
            var unassignAgentName = action.slice("agent-2fa-unassign:".length);
            if (!window.confirm("Remove the 2FA requirement for \"" + unassignAgentName + "\"?")) {
                return;
            }
            await postJson("/api/agent-security/agents/" + encodeURIComponent(unassignAgentName) + "/wipe", {});
            await loadAgentSecurityProfiles();
            setNotice("success", "2FA requirement removed from " + unassignAgentName + ".");
            return;
        }
        if (action.indexOf("agent-2fa-wipe-profile:") === 0) {
            var wipeId = action.slice("agent-2fa-wipe-profile:".length);
            if (!window.confirm("Wipe this 2FA profile? Every agent website using it will lose its 2FA requirement, and you'll need to re-enrol from scratch.")) {
                return;
            }
            await postJson("/api/agent-security/profiles/" + encodeURIComponent(wipeId) + "/wipe", {});
            await loadAgentSecurityProfiles();
            setNotice("success", "2FA profile wiped.");
            return;
        }
    }

    document.addEventListener("click", function (event) {
        var actionTarget = event.target.closest("[data-action]");
        if (!actionTarget || !root || !root.contains(actionTarget)) {
            return;
        }
        event.preventDefault();
        syncBoundControls();
        var action = actionTarget.getAttribute("data-action");
        var runner = isImmediateAction(action)
            ? handleAction(action, actionTarget)
            : withPendingAction(action, function () {
                return handleAction(action, actionTarget);
            });
        runner.catch(function (error) {
            setNotice("error", error.message || String(error));
        });
    });

    document.addEventListener("click", function (event) {
        var target = event.target;
        if (!state.profileMenuOpen || !root || !root.contains(target)) {
            return;
        }
        if (target.closest(".ayu-sidebar-profile")) {
            return;
        }
        state.profileMenuOpen = false;
        renderApp();
    });

    function maybeRerenderForPath(path) {
        return [
            "aiProvider.provider",
            "aiProvider.use_google_api",
            "modelBehavior.mode",
            "overview.adminTheme",
            "overview.softwareUpdatesEnabled",
            "page.custom_forward_enabled",
            "page.remote_access_role",
            "page.admin_frontend_enabled",
            "page.newWebsite.websocket_enabled",
            "page.agentWebsitesSecurity.disable_otp",
            "agentWorkbench.frontend_stack",
            "agentWorkbench.backend_stack",
            "security.mode",
            "speech.tts_provider",
            "videoCall.audio_microphone",
            "videoCall.outbound_camera",
            "videoCall.outbound_remote_desktop",
            "videoCall.outbound_api",
            "videoCall.outbound_video_file",
            "videoCall.record_my_video",
            "videoCall.record_audio_only_calls",
            "videoCall.recording_mode",
            "videoCall.silent_recording_enabled",
            "videoCall.remote_desktop.enabled",
            "videoCall.remote_desktop.send_screen"
        ].indexOf(path) !== -1 || path.indexOf("page.advertisedWebsites.") === 0;
    }

    function syncVirtualBind(target) {
        var virtual = target.getAttribute("data-virtual-bind");
        if (!virtual) {
            return;
        }
        if (virtual === "aiLibrary.query") {
            state.aiLibrary.query = target.value;
        }
        if (virtual === "agentQuery") {
            state.agentQuery = target.value;
        }
    }

    function syncBoundControl(target) {
        syncVirtualBind(target);
        if (target.hasAttribute("data-bind")) {
            setByPath(state.forms, target.getAttribute("data-bind"), target.type === "checkbox" ? target.checked : target.value);
        }
    }

    function syncBoundControls() {
        if (!root) {
            return;
        }
        Array.prototype.forEach.call(root.querySelectorAll("[data-bind], [data-virtual-bind]"), syncBoundControl);
    }

    document.addEventListener("input", function (event) {
        var target = event.target;
        if (!root || !root.contains(target)) {
            return;
        }
        if (target.getAttribute("data-role") === "chat-input") {
            state.chat.composer = target.value;
            return;
        }
        if (target.getAttribute("data-assistant-field")) {
            assistantFieldChanged(target);
            if (target.type === "range") renderApp({ passive: true });
            return;
        }
        if (target.getAttribute("data-speaker-field")) {
            var speakerField = target.getAttribute("data-speaker-field");
            if (speakerField.indexOf("text:") === 0) speakerState().text[speakerField.slice(5)] = target.value;
            else speakerState()[speakerField] = target.value;
            return;
        }
        if (target.getAttribute("data-role") === "chat-search") {
            state.chat.search = target.value;
            renderApp({ passive: true });
            return;
        }
        if (target.getAttribute("data-action") === "cropper-zoom-slider") {
            if (state.profileCropper) {
                state.profileCropper.zoom = Math.max(state.profileCropper.minZoom, Math.min(state.profileCropper.maxZoom, parseFloat(target.value) || 1.0));
                updateCropperZoomUi();
                drawCropperCanvas();
            }
            return;
        }
        if (target.getAttribute("data-role") === "chat-title-input") {
            state.chat.titleDraft = target.value;
            return;
        }
        syncBoundControl(target);
        if (target.getAttribute("data-virtual-bind") === "agentQuery") renderApp();
    });

    document.addEventListener("compositionstart", function (event) {
        var target = event.target;
        if (!root || !root.contains(target)) {
            return;
        }
        renderState.composing = true;
    });

    document.addEventListener("compositionend", function (event) {
        var target = event.target;
        renderState.composing = false;
        if (root && root.contains(target)) {
            syncBoundControl(target);
        }
        flushPassiveRenderSoon();
    });

    function releaseAdminPointer() {
        if (renderState.pointerTimer) {
            window.clearTimeout(renderState.pointerTimer);
            renderState.pointerTimer = null;
        }
        if (!renderState.pointerDown) {
            return;
        }
        renderState.pointerDown = false;
        // The click event fires right after pointerup, so flush on the next tick.
        flushPassiveRenderSoon();
    }

    document.addEventListener("pointerdown", function (event) {
        if (!root || !root.contains(event.target)) {
            return;
        }
        renderState.pointerDown = true;
        window.clearTimeout(renderState.pointerTimer);
        // Watchdog: never let a missed pointerup freeze live updates.
        renderState.pointerTimer = window.setTimeout(releaseAdminPointer, 5000);
    }, true);
    document.addEventListener("pointerup", releaseAdminPointer, true);
    document.addEventListener("pointercancel", releaseAdminPointer, true);
    document.addEventListener("dragend", releaseAdminPointer, true);
    window.addEventListener("blur", releaseAdminPointer);

    document.addEventListener("focusout", function (event) {
        if (!root || !root.contains(event.target)) {
            return;
        }
        flushPassiveRenderSoon();
    });

    // Background monitors pause while the tab is hidden; catch up as soon as it is shown.
    document.addEventListener("visibilitychange", function () {
        if (document.hidden) return;
        if (state.screen === "interact") refreshInteract();
        if (liveIntervals.chatFollowUps) refreshChatFollowUps();
        if (liveIntervals.modelJobs) refreshModelDownloads(true).catch(function () {});
        if (liveIntervals.speechJobs) refreshSpeechDownloads(true).catch(function () {});
        if (liveIntervals.telegramSenders && shouldPollTelegramSenders()) refreshTelegramSenders(false).catch(function () {});
    });

    window.addEventListener("beforeunload", function () {
        if (window.URL && typeof URL.revokeObjectURL === "function") {
            chatTrackedObjectUrls.slice().forEach(function (url) {
                try { URL.revokeObjectURL(url); } catch (error) {}
            });
            chatTrackedObjectUrls = [];
        }
    });

    // A refresh waits while text is selected; run it once the selection clears.
    document.addEventListener("selectionchange", function () {
        if (renderState.passiveQueued && !hasActiveTextSelection()) flushPassiveRenderSoon();
    });

    document.addEventListener("change", function (event) {
        var target = event.target;
        if (!root || !root.contains(target)) {
            return;
        }
        if (target.getAttribute("data-assistant-field")) {
            assistantFieldChanged(target);
            if (target.getAttribute("data-assistant-field") === "enabled") {
                assistantSaveSettings().then(function () {
                    setNotice("success", assistantState().status.enabled ? "Assistant mode is on." : "Assistant mode is off.");
                    return assistantState().status.enabled ? assistantRefreshBrowserListener() : assistantStopListening();
                }).catch(function (error) {
                    setNotice("error", error.message || "Assistant mode could not be saved.");
                });
            }
            renderApp({ passive: true });
            return;
        }
        if (target.getAttribute("data-speaker-setting")) { speakerSettingChanged(target); return; }
        if (target.getAttribute("data-speaker-file")) { speakerFirmwareChosen(target); return; }
        if (target.getAttribute("data-speaker-stock")) {
            speakersSend("/api/assistant-devices/settings", { allow_stock_xiaozhi: target.checked }).catch(function (error) {
                setNotice("error", (error && error.message) || "That setting could not be saved.");
            });
            return;
        }
        if (target.getAttribute("data-role") === "chat-file-input") {
            var chatFiles = target.files && target.files.length ? target.files : null;
            target.value = "";
            if (chatFiles) {
                chatReadSelectedFiles(chatFiles).catch(function (error) {
                    setNotice("error", error.message || "Could not attach the selected files.");
                });
            }
            return;
        }
        if (target.getAttribute("data-role") === "profile-image-input") {
            var selectedFile = target.files && target.files[0] ? target.files[0] : null;
            target.value = "";
            if (!selectedFile) {
                return;
            }
            if (String(selectedFile.type || "").toLowerCase() === "image/gif" || /\.gif$/i.test(selectedFile.name || "")) {
                state.profileMenuOpen = false;
                state.profileCropper = null;
                withPendingAction("profile-image-upload", function () {
                    return uploadProfileImage(selectedFile);
                }).catch(function (error) {
                    setNotice("error", error.message || String(error));
                });
                return;
            }
            openProfileCropper(selectedFile);

            return;
        }
        if (target.getAttribute("data-role") === "video-file-input") {
            var selectedVideoFile = target.files && target.files[0] ? target.files[0] : null;
            target.value = "";
            if (!selectedVideoFile) {
                return;
            }
            withPendingAction("video-file-select", function () {
                return uploadVideoFile(selectedVideoFile);
            }).catch(function (error) {
                setNotice("error", error.message || String(error));
            });
            return;
        }
        if (target.getAttribute("data-role") === "desktop-pack-input") {
            var desktopPackFile = target.files && target.files[0] ? target.files[0] : null;
            target.value = "";
            if (!desktopPackFile) {
                return;
            }
            withPendingAction("desktop-pack-import", function () {
                return importDesktopAssetBundle(desktopPackFile);
            }).catch(function (error) {
                setNotice("error", error.message || "Could not import the desktop asset ZIP.");
            });
            return;
        }
        syncBoundControl(target);
        if (target.getAttribute("data-bind") === "desktopAssets.agent_name") {
            activateDesktopAssetAgent(target.value);
            renderApp();
            return;
        }
        if (target.hasAttribute("data-bind")) {
            var path = target.getAttribute("data-bind");
            var value = getByPath(state.forms, path, "");
            if (state.screen === "setup" && path === "aiProvider.ollama_model") {
                state.setup.modelCheckError = "";
                state.setup.recipe = null;
                state.setup.applied = false;
                renderApp();
                return;
            }
            if (path === "modelBehavior.mode") {
                syncModelBehaviorFormFromResponse(state.aiLibrary.behavior);
            }
            if (path === "overview.adminTheme") {
                applyTheme(value);
            }
            if (maybeRerenderForPath(path)) {
                renderApp();
            }
        }
        if (target.getAttribute("data-action") === "ai-source") {
            state.aiLibrary.source = target.value;
        }
    });

    document.addEventListener("input", function (event) {
        if (event.target && event.target.getAttribute("data-role") === "chat-input") syncChatTurnControls();
    });
    document.addEventListener("focusin", scheduleChatViewport);
    document.addEventListener("focusout", scheduleChatViewport);
    window.addEventListener("resize", scheduleChatViewport);
    if (window.visualViewport) {
        window.visualViewport.addEventListener("resize", scheduleChatViewport);
        window.visualViewport.addEventListener("scroll", scheduleChatViewport);
    }

    document.addEventListener("paste", function (event) {
        if (state.screen !== "chat") return;
        var items = (event.clipboardData || {}).items;
        if (!items || !items.length) return;
        var files = [];
        for (var i = 0; i < items.length; i += 1) {
            if (items[i].kind === "file") {
                var file = items[i].getAsFile();
                if (file) files.push(file);
            }
        }
        if (files.length) {
            event.preventDefault();
            chatReadSelectedFiles(files).catch(function (error) {
                setNotice("error", error.message || "Could not read pasted files.");
            });
        }
    });

    document.addEventListener("dragover", function (event) {
        if (event.dataTransfer && event.dataTransfer.types && Array.prototype.indexOf.call(event.dataTransfer.types, "Files") >= 0) {
            var dropzone = event.target && event.target.closest && event.target.closest(".ayu-chat-workspace, .ayu-chat-composer");
            if (dropzone) {
                event.preventDefault();
                dropzone.classList.add("ayu-drop-target");
            }
        }
    });

    document.addEventListener("dragleave", function (event) {
        var dropzone = event.target && event.target.closest && event.target.closest(".ayu-chat-workspace, .ayu-chat-composer");
        if (dropzone) {
            dropzone.classList.remove("ayu-drop-target");
        }
    });

    document.addEventListener("drop", function (event) {
        var dropzone = event.target && event.target.closest && event.target.closest(".ayu-chat-workspace, .ayu-chat-composer");
        if (dropzone && event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files.length) {
            event.preventDefault();
            dropzone.classList.remove("ayu-drop-target");
            chatReadSelectedFiles(event.dataTransfer.files).catch(function (error) {
                setNotice("error", error.message || "Could not read dropped files.");
            });
        }
    });

    document.addEventListener("keydown", function (event) {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.target && event.target.getAttribute("data-role") === "chat-input") {
            event.preventDefault();
            withPendingAction("chat-send", sendChatTurn).catch(function (error) {
                setNotice("error", error.message || String(error));
            });
            return;
        }
        if (event.target && event.target.getAttribute && event.target.getAttribute("data-role") === "chat-title-input" && !event.isComposing) {
            if (event.key === "Enter") {
                event.preventDefault();
                withPendingAction("chat-title-save", function () { return chatSaveTitle(false); }).catch(function (error) {
                    setNotice("error", error.message || "The name could not be saved.");
                });
                return;
            }
            if (event.key === "Escape") {
                event.preventDefault();
                chatCancelRename();
                return;
            }
        }
        if (event.key !== "Escape") {
            return;
        }
        if (state.profileCropper) {
            state.profileCropper = null;
            renderApp();
            return;
        }
        if (state.modal) {
            setModal(null);
            return;
        }
        if (state.navOpen) {
            state.navOpen = false;
            renderApp();
        }
    });

    function resolveHashDestination(rawHash) {
        var cleaned = String(rawHash || "").replace(/^#+/, "").trim().toLowerCase();
        if (!cleaned) {
            return null;
        }
        var aliases = {
            "security": { screen: "security", section: "baseline" },
            "password": { screen: "security", section: "baseline" },
            "pairing-2fa": { screen: "security", section: "pairing" },
            "2fa": { screen: "security", section: "pairing" },
            "authenticator": { screen: "security", section: "pairing" },
            "ai-provider": { screen: "ai", section: "responses" },
            "ai-models": { screen: "ai", section: "models" },
            "models": { screen: "ai", section: "models" },
            "local-network": { screen: "connectivity", section: "local" },
            "lan": { screen: "connectivity", section: "local" },
            "remote-access": { screen: "connectivity", section: "remote" },
            "voice": { screen: "speech", section: "voice" }
        };
        if (aliases[cleaned]) {
            return aliases[cleaned];
        }
        var parts = cleaned.split("/");
        var screenId = parts[0];
        var sectionId = parts[1] || "";
        if (NAV.some(function (item) { return item.id === screenId; })) {
            return sectionId ? { screen: screenId, section: sectionId } : { screen: screenId };
        }
        return null;
    }

    function applyHashRoute() {
        var target = resolveHashDestination(window.location && window.location.hash);
        if (!target) {
            return false;
        }
        setScreen(target.screen, target.section ? { section: target.section } : {});
        return true;
    }

    window.addEventListener("hashchange", function () {
        if (state.bootstrap) {
            applyHashRoute();
        }
    });

    async function boot() {
        if (!root) {
            return;
        }
        renderApp();
        var bootRetryDelays = [350, 900, 1500];
        var lastError = null;
        for (var attempt = 0; attempt <= bootRetryDelays.length; attempt += 1) {
            try {
                await refreshBootstrap();
                lastError = null;
                break;
            } catch (error) {
                lastError = error;
                var status = error && typeof error.status === "number" ? error.status : 0;
                var transient = !status || status === 408 || status >= 500;
                if (!transient || attempt >= bootRetryDelays.length) {
                    break;
                }
                await new Promise(function (resolve) { setTimeout(resolve, bootRetryDelays[attempt]); });
            }
        }
        if (lastError) {
            root.innerHTML = "<div class=\"ayu-screen-loading\"><div class=\"ayu-loading-card\"><h1>Admin shell failed to load</h1><p>" + escapeHtml(lastError.message || String(lastError)) + "</p><p><a href=\"/\">Retry admin shell</a></p></div></div>";
            return;
        }
        if (assistantSetupView) {
            assistantState().open = true;
            await assistantLoadStatus(true);
            return;
        }
        applyHashRoute();
        refreshLocalAi();
        if (state.screen === "ai") {
            ensureAiData(false);
        }
        if (!onboardingCompleted()) {
            ensureSetupData(false);
        }
    }

    boot();
}());
