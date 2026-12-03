# AutoYou device protocol, version 1

The contract between a speaker device - `autoyou-esp32` firmware, or stock
XiaoZhi firmware in compatibility mode - and this device service. Change it
together with the code here and tell firmware maintainers.

No account and no cloud service takes part. Everything is on the home network.

## 1. Listeners

| Listener | Default port | Carries |
|---|---|---|
| Secure (HTTPS, WSS) | 8470 | Pair completion, configuration, voice, control link, firmware |
| Pairing (HTTP) | 8471 | Server information and the first two pairing steps; stock XiaoZhi firmware when compatibility is on |

Both listeners exist only while an administrator on the server computer has
turned the device service on. Requests from public addresses are refused.

The HTTPS certificate is signed by the server's own per-install CA
(`shared/local_tls.py`). The device pins that CA during pairing and verifies the
chain with the expected name `localhost`, which every server certificate
carries, so a changed LAN address never breaks the pin.

## 2. Discovery

The server advertises `_autoyou-device._tcp.local.` over mDNS. The service port
is the pairing port. TXT records:

| Key | Value |
|---|---|
| `v` | `1` |
| `name` | Server display name |
| `id` | Server identifier (hash of the installation id, 24 hex characters) |
| `https` | Secure port |
| `compat` | `1` when stock XiaoZhi firmware is allowed |

A paired device re-discovers by `id` when its saved address stops answering.
Where mDNS does not reach (guest Wi-Fi, Docker, VLANs), the address is typed in
the device's settings page.

## 3. Pairing (autoyou-esp32 firmware)

```text
device                                            server
  | POST http /autoyou/device/v1/pair/start         |
  |   {device_id, client_id, name, board,           |
  |    firmware, secret_hash}                       |
  |------------------------------------------------>|  chooses server_nonce
  |   {pair_id, ca_pem, commit, server_name,        |
  |    server_id, https_port, expires_in}           |
  |<------------------------------------------------|  commit = SHA-256(server_nonce)
  | POST http /autoyou/device/v1/pair/reveal        |
  |   {pair_id, device_nonce}                       |
  |------------------------------------------------>|
  |   {server_nonce}                                |
  |<------------------------------------------------|
  | checks SHA-256(server_nonce) == commit          |
  | both compute the 6-digit code; device shows it  |
  |                                                 |  admin types the code
  | POST https /autoyou/device/v1/pair/complete     |
  |   {pair_id, device_secret}    (CA pinned)       |
  |------------------------------------------------>|
  |   202 {status:"pending"}  ... until approved    |
  |   200 {status:"paired", token, device_id,       |
  |        server_name, server_id, ota_url,         |
  |        link_url}                                |
  |<------------------------------------------------|
```

`device_secret` is 32 random bytes made by the device; `secret_hash` is its
SHA-256. `device_nonce` and `server_nonce` are 16 random bytes. All binary
values are lowercase hexadecimal in JSON.

### Code

```text
lp(x)      = two-byte big-endian length of x, then x
ca_fp      = SHA-256(DER bytes of the CA certificate)
transcript = "autoyou-device-pair-v1\0"
             lp(ca_fp) lp(device_id) lp(client_id) lp(secret_hash)
             lp(device_nonce) lp(server_nonce)
code       = (first 8 bytes of SHA-256(transcript), big-endian) mod 1000000
```

`device_id` is the lowercase MAC address text, `client_id` the board UUID text,
both as UTF-8; the other four fields are raw bytes.

The device computes the code from the CA it received; the server from its own
CA. Someone on the network who swaps the CA gets a different code, so the code
the administrator types matches no pending request. The server commits to its
nonce before seeing the device nonce, so an attacker cannot search for a
colliding code: each attempt succeeds with probability one in a million, and
wrong codes are rate limited.

A shared test vector (ca fingerprint 00..1f, device `02:00:00:aa:bb:01`, client
`11111111-2222-4333-8444-555555555555`, secret hash 20..3f, nonces 00..0f and
10..1f gives `953880`) is checked by both implementations.

### Limits

- A pairing request lives 10 minutes.
- At most 8 pending requests, 3 per client address.
- 8 wrong codes in 10 minutes lock code entry for 10 minutes.
- The token is 32 random bytes. The server stores its SHA-256 only.

## 4. Configuration (XiaoZhi OTA contract)

`POST https://server:8470/xiaozhi/ota/` with `Authorization: Bearer <token>`
and the usual XiaoZhi headers and body. Response:

```json
{
  "websocket": {"url": "wss://192.168.1.20:8470/xiaozhi/v1/", "token": "…", "version": 1},
  "server_time": {"timestamp": 1794448800000, "timezone_offset": 0},
  "firmware": {"version": "2.6.0", "url": ""},
  "autoyou": {"server_name": "Home", "server_id": "…", "link_url": "wss://…/autoyou/device/v1/link"}
}
```

`401` means the pairing was removed: the device erases its token and offers to
pair again. A non-empty `firmware.url` appears only when the administrator chose
an update for this board; the device downloads it over the pinned connection
with the same bearer token. The server accepts an image only if it is for the
ESP32-S3 and names the board the device reported, as a whole word: boards of one
family differ in screen and power wiring.

## 5. Voice (XiaoZhi WebSocket protocol)

`GET /xiaozhi/v1/` exactly as upstream `docs/websocket.md`: text frames carry
JSON (`hello`, `listen`, `abort`, `mcp` from the device; `hello`, `stt`, `llm`,
`tts`, `mcp`, `alert`, `system` from the server), binary frames carry Opus
(version 1 framing; 2 and 3 are accepted). Uplink 16 kHz mono 60 ms, downlink
24 kHz mono 60 ms.

Server behaviour:

- In `auto` and `realtime` listening modes the server finds the end of speech.
- Each question runs as an Assistant mode turn (`metadata.assistant_turn`), so
  it reaches `autoyou_assistant_agent` exactly like a question from a phone.
- After an answer the connection stays open for a follow-up when the Assistant
  setting "follow up" is on; silence closes it.
- A wake word heard by several listeners in the home is answered once
  (`shared/assistant_mode.WakeArbiter`).

## 6. Control link (autoyou-esp32 firmware)

`GET wss://server:8470/autoyou/device/v1/link` with the bearer token. It stays
open while the device is idle, so settings can be changed at any time. JSON
text frames.

Device to server:

| `type` | Fields |
|---|---|
| `hello` | `firmware`, `board`, `name`, `status` |
| `status` | `status`: `volume`, `brightness`, `display`, `theme`, `battery`, `charging`, `rssi`, `ip`, `state`, `free_heap`, `uptime_s` |
| `mcp` | `payload`: a JSON-RPC response |

`hello` and `status` also carry `wake_revision`, the version of the server's
wake word the device listens for (empty before any), and `wake_active` when
the server's detector is active. A speaker supporting appearance sync includes
`appearance_revision` (empty before its first synchronized appearance).
Integrations may also send a `capabilities` object with boolean `controls`,
`announce`, `restart`, and `firmware_update` fields. An omitted field in that
object means unsupported. Older firmware without the object keeps its previous
behavior. The host should advertise a capability only after implementing it.

Server to device:

| `type` | Fields |
|---|---|
| `hello` | `server_name`, `status_interval`, `wake_revision`, `appearance_revision` |
| `mcp` | `payload`: a JSON-RPC request (`tools/list`, `tools/call`) |
| `notify` | `audio_url`, `subtitles`: `[{"start_ms", "text"}]` — spoken announcement |
| `command` | `command`: `reboot`, `check_update`, `unpair`; `name` with `rename`; `wake_revision` with `wake`; `appearance_revision` with `appearance` |

Request ids on the control link start at 1000000 so they never collide with the
ids used on a voice connection.

### Appearance sync

The server renders the active Assistant skin and world locally, coalesces edits,
and advertises a SHA-256 revision when its speaker bundle is ready. An idle
speaker whose `appearance_revision` differs fetches
`GET /autoyou/device/v1/appearance/<revision>` over pinned HTTPS with the paired
device bearer token, device ID, and client ID. No appearance data is served by
the plain pairing listener. The bundle has a 128-byte `AYLOOK01` header and a
bounded archive of 21 GIF clips. The header carries the revision, byte length,
and SHA-256 of the archive.

On supported 8 MB asset partitions the factory assets occupy the first 4 MB.
Two 2 MB slots occupy the second half. The device writes and validates the
inactive slot before committing its header, then restarts while idle. A partial
or invalid slot is ignored at boot and the last valid appearance remains. The
world is a rendered animation; interactive world behavior stays on the website.

## 7. Wake word

A speaker listens for the wake word configured in Assistant mode, using the
reference detector in this repository's `shared/wake_word.py`. When
`wake_revision` differs from its own, an idle speaker fetches
`GET /autoyou/device/v1/wake` (bearer token) on the secure listener:

```json
{"revision": "1f2e...", "model": {"phrase": "Jarvis", "threshold": 0.18, "hop_frames": 5,
  "speech_frame_dbfs": -48.0, "min_speech_frame_ratio": 0.3, "refractory_seconds": 2.0,
  "templates": [{"frames": 55, "mfcc": "<base64 float32 little-endian, 12 per frame>"}]}}
```

`model` is null when Assistant mode is off, the word is not trained, or the
owner chose text-only confirmation: the speaker then keeps its built-in word.
Only acoustic templates leave the server, never recordings.

After hearing the word the speaker opens a voice connection, sends the audio
around it (Opus, as upstream's wake word data) before `listen`/`detect` with
`text` set to the phrase, then listens. The server puts that audio in front of
the question. With confirmation `both` the transcript must start with the phrase,
or the conversation ends without an answer.
If faster-whisper does not initially recognize that prefix, the server retries
with the configured phrase as a vocabulary hint and preserves pauses in the
audio. It still filters implausible speech and requires the prefix.
If that still fails, the server can recognize the captured wake audio on its
own. It requires the same spoken prefix, then uses its word timestamp to keep
and transcribe the question, including any words captured before listening.
Other transcription backends keep the original confirmation behavior.
AutoYou firmware retains the trained model's search window with a short audio
chunk allowance, then keeps the following audio while connecting. This limits
unrelated earlier speech without truncating the detected window.
It buffers live audio during the handoff and sends it after `listen`/`start`,
so words spoken while the wake audio is being sent are not discarded.

## 8. Announcements

`audio_url` in `notify` points at
`GET /autoyou/device/v1/audio/<id>` on the secure listener (one-time id,
valid 5 minutes, no header needed). The body is Ogg Opus.

Reminders and scheduled messages created from a speaker are announced on it
the same way (reply target `{"transport": "speaker", "device": "<id>"}`); the
scheduler retries while the device is offline.

## 9. Stock XiaoZhi firmware (compatibility, off by default)

With "Allow stock XiaoZhi firmware" on, the pairing listener also serves the
upstream contract: `POST /xiaozhi/ota/`, `POST /xiaozhi/ota/activate` and
`GET /xiaozhi/v1/`. In the device's Wi-Fi setup page, set the OTA URL to
`http://<server-address>:8471/xiaozhi/ota/`. The device shows and speaks a
6-digit activation code; the administrator types it in AutoYou. This path is
**not encrypted**: the token and audio cross the home network in clear text.
The `autoyou-esp32` firmware does not use it.
