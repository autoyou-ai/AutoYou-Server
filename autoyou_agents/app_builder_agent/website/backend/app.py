"""Owner-only App Builder controls and a sandboxed imported-app gateway."""

from __future__ import annotations

import asyncio
import html
import json
import mimetypes
import re
import shlex
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import aiohttp
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from yarl import URL

from autoyou_agents.app_builder_agent.browser_assets import (
    ASSET_DIRECTORY, ASSET_ROUTE, ASSET_TYPES, parse_asset, rewrite_app_links, rewrite_browser_assets,
)
from autoyou_agents.app_builder_agent.builds import AppBuilds, AppCookieJar
from autoyou_agents.app_builder_agent.fastapi_project import INITIAL_EMAIL, credentials
from autoyou_agents.app_builder_agent.plan import STREAMLIT_HEALTH_PATH
from autoyou_agents.app_builder_agent.source import BuildError, REMOTE_UPLOAD_CHUNK_BYTES, UPLOAD_CHUNK_BYTES
from autoyou_agents.app_builder_agent.static_site import MAX_PREVIEW_BYTES, served_file
from autoyou_agents.shared_tools.scheduler_mission_control import _describe_chat_auth_state, create_agent_chat_app
from autoyou_agents.website_agent.imported_app import imported_app_page
from shared.remote_access_policy import REMOTE_BROWSER_HEADER, request_can_build_apps


AGENT = "app_builder_agent"
BASE = f"/agent/{AGENT}/"
FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
LAUNCH_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": ("default-src 'none'; style-src 'self'; script-src 'self' 'unsafe-inline'; "
                                "frame-src 'self'; connect-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"),
}
PREVIEW_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": ("sandbox allow-scripts allow-forms allow-downloads; default-src 'none'; "
                                "script-src 'self' 'unsafe-inline' blob:; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; "
                                "connect-src 'self'; form-action 'self'; frame-ancestors 'self'; base-uri 'self'"),
    "Access-Control-Allow-Origin": "*",
}
MAX_APP_REQUEST_BYTES = 2 * 1024 * 1024
MAX_SOCKET_MESSAGE_BYTES = 2 * 1024 * 1024
MAX_NEXT_SCRIPT_BYTES = 2 * 1024 * 1024
PREVIEW_STORAGE_LIMIT = 32 * 1024
PREVIEW_STORAGE_ROUTE = "__autoyou_storage"
APP_AUTHORIZATION_HEADER = "x-autoyou-app-authorization"
APP_BEARER = re.compile(r"Bearer [A-Za-z0-9._~+/-]{1,4096}={0,2}", re.I)
STREAMLIT_XSRF_COOKIE = "_streamlit_xsrf"
STREAMLIT_XSRF_TOKEN = re.compile(r"[A-Za-z0-9._~|+%/=-]{1,512}")
DOWNLOAD_DISPOSITION = re.compile(r"attachment(?:[ \t]*;[^\x00-\x1f\x7f]{0,2048})?", re.I)
TURBOPACK_SCRIPT = re.compile(
    r"""<script\b[^>]*\ssrc=["']((?:/[A-Za-z0-9_.-]+)*/_next/)static/chunks/turbopack-[A-Za-z0-9_.-]+\.js""", re.I,
)
NEXT_FLIGHT_SCRIPT = re.compile(r"(<script\b[^>]*>)(\s*self\.__next_f\.push\([\s\S]*?)(</script>)", re.I)
NEXT_FLIGHT_ROW = re.compile(rb"[a-f0-9]+:")
NEXT_FLIGHT_LENGTH = re.compile(rb"[A-Za-z]([a-f0-9]{1,12}),")
NEXT_STATIC_URL = re.compile(rb'"((?:/[A-Za-z0-9_.-]+)*/_next/static/)')
NEXT_ASSET_PROP = re.compile(rb'("(?:href|src)"\s*:\s*)' + NEXT_STATIC_URL.pattern)
NEXT_SCRIPT_PATH = re.compile(r"(?:/[A-Za-z0-9_.-]+)*/_next/static/chunks/[A-Za-z0-9_.-]+\.js")
NEXT_LOCATION_ASSIGNMENT = re.compile(r"window\.(location)\.href\s*=(?!=|>)")
SAFE_REQUEST_HEADERS = {
    "accept", "accept-language", "content-type", "if-none-match", "if-modified-since", "last-event-id", "range",
    "connect-protocol-version", "connect-timeout-ms",
    "rsc", "next-router-state-tree", "next-router-prefetch", "next-router-segment-prefetch", "next-url",
    "x-requested-with", "x-csrf-token", "x-csrftoken", "hx-boosted", "hx-current-url", "hx-history-restore-request",
    "hx-prompt", "hx-request", "hx-target", "hx-trigger", "hx-trigger-name", "x-xsrftoken",
}
SAFE_RESPONSE_HEADERS = {"content-type", "content-range", "accept-ranges", "etag", "last-modified"}
HTMX_HISTORY_HEADERS = {"hx-push-url", "hx-replace-url"}
HTMX_NAVIGATION_HEADERS = HTMX_HISTORY_HEADERS | {"hx-location", "hx-redirect"}
HTMX_RESPONSE_HEADERS = HTMX_NAVIGATION_HEADERS | {
    "hx-refresh", "hx-reswap", "hx-retarget", "hx-reselect", "hx-trigger", "hx-trigger-after-settle", "hx-trigger-after-swap",
}


def _authorize(request: Request) -> None:
    if not request_can_build_apps(request) or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Open App Builder on this computer or from an owner device with admin access.")
    if not _describe_chat_auth_state(request, AGENT).get("authenticated"):
        raise HTTPException(401, "Unlock App Builder to continue.")


async def _body(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "The request exceeds the size limit.")
        data.extend(chunk)
    return bytes(data)


async def _json(request: Request, *, allow_empty: bool = False) -> dict:
    data = await _body(request, 8192)
    if allow_empty and not data:
        return {}
    try:
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Send a JSON object.") from exc


def _api(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=NO_STORE)


def _upload_chunk_bytes(request: Request) -> int:
    return REMOTE_UPLOAD_CHUNK_BYTES if request.headers.get(REMOTE_BROWSER_HEADER) else UPLOAD_CHUNK_BYTES


def _target_path(path: str) -> str:
    if "\\" in path or any(part in {".", ".."} for part in path.split("/")):
        raise HTTPException(400, "Invalid app path.")
    return "/" + quote(path.lstrip("/"), safe="/!$&'()*+,;=:@")


def _static_document_path(location: str, requested: str) -> str:
    if not location.startswith("/") or location.startswith("//") or len(location) > 2048:
        return requested
    # Managed static servers supply the file they actually served. Preserve the
    # browser's route while resolving relative assets against that file.
    with suppress(HTTPException, ValueError):
        if urlsplit(location).path == location:
            return _target_path(unquote(location, errors="strict"))
    return requested


def _preview_location(prefix: str, original_path: str, location: str, upstream_host: str) -> str:
    target = urlsplit(urljoin(f"http://upstream.invalid{original_path}", location))
    if (target.scheme not in {"http", "https"}
            or target.hostname not in {"upstream.invalid", "127.0.0.1", "localhost", "0.0.0.0", upstream_host}):
        raise HTTPException(502, "This project redirected outside its isolated website.")
    tail = _target_path(unquote(target.path))
    return prefix.rstrip("/") + tail + (f"?{target.query}" if target.query else "") + (f"#{target.fragment}" if target.fragment else "")


def _app_current_url(value: str, prefix: str, upstream_url: str) -> str | None:
    try:
        current = urlsplit(value)
    except ValueError:
        return None
    if current.scheme not in {"http", "https"} or not current.netloc or not current.path.startswith(prefix):
        return None
    return current._replace(scheme="https", netloc=urlsplit(upstream_url).netloc,
                            path="/" + current.path.removeprefix(prefix)).geturl()


def _htmx_response_header(name: str, value: str, prefix: str, original_path: str, host: str) -> str | None:
    if name not in HTMX_NAVIGATION_HEADERS or (name in HTMX_HISTORY_HEADERS and value == "false"):
        return value
    try:
        if name == "hx-location" and value.lstrip().startswith("{"):
            options = json.loads(value)
            if not isinstance(options.get("path"), str):
                return None
            options["path"] = _preview_location(prefix, original_path, options["path"], host)
            return json.dumps(options, separators=(",", ":"))
        return _preview_location(prefix, original_path, value, host)
    except (HTTPException, ValueError, RecursionError):
        return None


def _preview_html(source: str, prefix: str, path: str, upstream_authority: str = "",
                  *, storage: dict | None = None, root_document_base: bool = False, browser_cookie: str = "") -> str:
    # Keep absolute links and common JavaScript requests inside this app. A
    # real browser sandbox supplies the origin boundary, independent of rewriting.
    turbopack = TURBOPACK_SCRIPT.search(source)
    if turbopack:
        asset_url = f'"{turbopack[1]}static/'
        scoped_url = '"' + prefix.rstrip("/") + asset_url[1:]
        source = NEXT_FLIGHT_SCRIPT.sub(lambda chunk: chunk[1] + chunk[2].replace(asset_url, scoped_url) + chunk[3], source)
    source = rewrite_app_links(source, prefix, upstream_authority)
    shim = """<script>(function(){
const base=PREFIX;
const upstream=UPSTREAM_AUTHORITY;
const nextChunks=TURBOPACK_CHUNK_PATH;
const browserOrigin=new URL(location.href).origin;
const authorizationHeader=AUTHORIZATION_HEADER;
const storageValues=JSON.parse(STORAGE_DATA);
Object.defineProperty(window, "__autoyouPreviewPath", {value: base});
// Optional client-library cookie checks must not read the AutoYou origin.
try { void document.cookie; } catch (error) {
  if(error.name==="SecurityError") Object.defineProperty(document,"cookie",{get:()=>APP_BROWSER_COOKIE});
}
const inside=(url)=>{
  if(typeof url!=='string') return url;
  if(url.startsWith('/') && !url.startsWith('//')) return url.startsWith(base)?url:base.slice(0,-1)+url;
  if(url.startsWith('http') || url.startsWith('//')){
    try {
      const absolute=new URL(url,document.baseURI);
      if((absolute.protocol==='http:' || absolute.protocol==='https:')
          && (absolute.origin===browserOrigin || absolute.host===upstream)
          && !absolute.username && !absolute.password){
        const path=absolute.pathname;
        return (path.startsWith(base)?path:base.slice(0,-1)+path)+absolute.search+absolute.hash;
      }
    } catch (_) {}
  }
  return url;
};
Object.defineProperty(window,"__autoyouPreviewRedirect",{value:{
  set href(value){window.location.href=inside(String(value));}
}});
if(nextChunks){
  window.TURBOPACK_CHUNK_BASE_PATH=inside(nextChunks);
  const scopedAsset=(value)=>{
    try{
      const target=new URL(value,document.baseURI);
      if(target.origin===browserOrigin && target.pathname.startsWith(nextChunks)) return inside(target.href);
    }catch(_){}
    return value;
  };
  // The runtime and React preload hints can both create lazy asset elements.
  for(const [prototype,key] of [[HTMLScriptElement.prototype,"src"],[HTMLLinkElement.prototype,"href"]]){
    const property=Object.getOwnPropertyDescriptor(prototype,key);
    Object.defineProperty(prototype,key,{...property,set(value){
      return property.set.call(this,scopedAsset(value));
    }});
  }
  const attr=Element.prototype.setAttribute;
  Element.prototype.setAttribute=function(name,value){
    if((this instanceof HTMLScriptElement && name==="src") || (this instanceof HTMLLinkElement && name==="href")){
      value=scopedAsset(value);
    }
    return attr.call(this,name,value);
  };
}
const fetchOriginal=window.fetch;
const inPreview=(value)=>{
  try {
    const target=new URL(value,document.baseURI);
    return target.origin===browserOrigin && target.pathname.startsWith(base);
  } catch (_) { return false; }
};
window.fetch=async (input,options)=>{
  const request=input instanceof Request;
  const url=inside(request?input.url:input instanceof URL?input.href:input);
  if(!inPreview(url)) return fetchOriginal.call(window,request?input:url,options);
  let target=request?input:url;
  if(request && new URL(url,document.baseURI).href!==input.url){
    // Reusing Request.body as a stream would require an HTTP/2 upload.
    const body=options?.body===undefined && input.body?await input.arrayBuffer():undefined;
    options={method:input.method,cache:input.cache,mode:input.mode,redirect:input.redirect,
      referrer:input.referrer,referrerPolicy:input.referrerPolicy,integrity:input.integrity,
      keepalive:input.keepalive,signal:input.signal,body,...options};
    target=url;
  }
  const headers=new Headers(options?.headers ?? (request?input.headers:undefined));
  if(headers.has("authorization")){
    headers.set(authorizationHeader,headers.get("authorization"));
    headers.delete("authorization");
  }
  // The protected proxy keeps the upstream cookie jar for each preview.
  return fetchOriginal.call(window,target,{...options,headers,credentials:"omit"});
};
const appRequests=new WeakSet();
const open=XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open=function(method,url,...args){
  const target=inside(String(url));
  const result=open.call(this,method,target,...args);
  if(inPreview(target)) appRequests.add(this);
  else appRequests.delete(this);
  return result;
};
const setHeader=XMLHttpRequest.prototype.setRequestHeader;
XMLHttpRequest.prototype.setRequestHeader=function(name,value){
  const header=appRequests.has(this) && String(name).toLowerCase()==="authorization"?authorizationHeader:name;
  return setHeader.call(this,header,value);
};
const send=XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.send=function(...args){
  if(appRequests.has(this)) this.withCredentials=false;
  return send.apply(this,args);
};
let storageWrite=Promise.resolve();
for(const name of ["localStorage","sessionStorage"]){
  try { if(window[name]) continue; } catch (_) {}
  const values=new Map(Object.entries(storageValues[name] || {}));
  const save=(entries)=>{
    const next={...storageValues,[name]:Object.fromEntries(entries)};
    const body=JSON.stringify(next);
    if(new TextEncoder().encode(body).length>STORAGE_LIMIT) throw new DOMException("Preview storage is full.","QuotaExceededError");
    storageValues[name]=next[name];
    values.clear();
    for(const [key,value] of entries) values.set(key,value);
    storageWrite=storageWrite.then(()=>fetchOriginal.call(window,base+STORAGE_ROUTE,{
      method:"POST",headers:{"Content-Type":"application/json"},body,credentials:"omit",keepalive:true
    })).catch(()=>{});
  };
  const methods={
    get length(){return values.size;},
    key(index){return Array.from(values.keys())[Number(index) >>> 0] ?? null;},
    getItem(key){return values.get(String(key)) ?? null;},
    setItem(key,value){const next=new Map(values); next.set(String(key),String(value)); save(next);},
    removeItem(key){const next=new Map(values); if(next.delete(String(key))) save(next);},
    clear(){if(values.size) save(new Map());}
  };
  const storage=new Proxy(methods,{
    get(object,key){return Reflect.has(object,key)?Reflect.get(object,key):values.get(key);},
    set(object,key,value){if(typeof key!=="string" || Reflect.has(object,key)) return false; methods.setItem(key,value); return true;},
    deleteProperty(object,key){if(typeof key!=="string" || Reflect.has(object,key)) return false; methods.removeItem(key); return true;}
  });
  Object.defineProperty(window,name,{value:storage,configurable:true});
}
for(const key of ['pushState','replaceState']){
  const original=history[key];
  history[key]=function(state,title,url){return original.call(this,state,title,inside(url));};
}
// A router may store its initial browser location in a sign-in redirect.
// The app router needs the path within the preview when it reads that value.
const searchValue=URLSearchParams.prototype.get;
URLSearchParams.prototype.get=function(name){
  const value=searchValue.call(this,name);
  return name==="redirect" && value?.startsWith(base)?value.slice(base.length-1):value;
};
for(const key of ['WebSocket','EventSource']){
  const original=window[key];
  if(!original) continue;
  window[key]=new Proxy(original,{construct(target,args,newTarget){
    if(args.length){
      const url=new URL(args[0],document.baseURI);
      const origin=new URL(location.href);
      const protocol=origin.protocol==='https:'?'wss:':'ws:';
      if(url.host===origin.host && (url.protocol===origin.protocol || (key==='WebSocket' && url.protocol===protocol))){
        url.pathname=inside(url.pathname);
        args[0]=url.href;
      }
    }
    return Reflect.construct(target,args,newTarget);
  }});
}
})();</script>"""
    settings = {
        "PREFIX": prefix,
        "UPSTREAM_AUTHORITY": upstream_authority,
        "AUTHORIZATION_HEADER": APP_AUTHORIZATION_HEADER,
        "TURBOPACK_CHUNK_PATH": turbopack[1] if turbopack else "",
        "STORAGE_LIMIT": PREVIEW_STORAGE_LIMIT,
        "STORAGE_ROUTE": PREVIEW_STORAGE_ROUTE,
        "APP_BROWSER_COOKIE": browser_cookie,
        "STORAGE_DATA": json.dumps(storage or {}),
    }
    shim = re.sub("|".join(settings), lambda match: json.dumps(settings[match[0]]).replace("<", r"\u003c"), shim)
    directory = "/" if root_document_base else path.rpartition("/")[0] + "/"
    shim = f'<base href="{html.escape(prefix.rstrip("/") + directory, quote=True)}">' + shim
    head = re.search(r"<head(?:\s[^>]*)?>", source[:16384], re.I)
    return source[:head.end()] + shim + source[head.end():] if head else shim + source


def _rewrite_document(content: bytes, media_type: str, prefix: str, path: str, assets: Path,
                      *, htmx_request: bool, upstream_authority: str = "",
                      storage: dict | None = None, root_document_base: bool = False, browser_cookie: str = "") -> bytes:
    text = content.decode("utf-8", errors="replace")
    if media_type == "text/html":
        # Fragments are inserted into a document that already has the preview bridge.
        text = (rewrite_app_links(text, prefix, upstream_authority) if htmx_request else
                _preview_html(text, prefix, path, upstream_authority, storage=storage,
                              root_document_base=root_document_base, browser_cookie=browser_cookie))
        with suppress(OSError, ValueError):
            text = rewrite_browser_assets(text, prefix, assets)
    else:
        text = re.sub(r'''(url\(\s*['"]?)(/(?!/))''', lambda match: match[1] + prefix, text, flags=re.I)
    return text.encode("utf-8")


async def _streamlit_preview_cookie(session: aiohttp.ClientSession, cookies: AppCookieJar, target: str,
                                    fingerprint: aiohttp.Fingerprint) -> str:
    # Streamlit puts its script-readable token on the health response. Prime the
    # preview's jar before the app's JavaScript starts issuing file requests.
    document = URL(target)
    token = cookies.browser_cookie(STREAMLIT_XSRF_COOKIE, document)
    if not token:
        try:
            async with session.get(document.with_path(STREAMLIT_HEALTH_PATH), allow_redirects=False, ssl=fingerprint,
                                   timeout=aiohttp.ClientTimeout(total=3)) as reply:
                if reply.status != 200:
                    return ""
        except (aiohttp.ClientError, TimeoutError):
            return ""
        token = cookies.browser_cookie(STREAMLIT_XSRF_COOKIE, document)
    return f"{STREAMLIT_XSRF_COOKIE}={token}" if STREAMLIT_XSRF_TOKEN.fullmatch(token) else ""


def _rewrite_next_flight(content: bytes, prefix: str) -> bytes:
    mount = prefix.encode("ascii")

    def scoped(asset: bytes) -> bytes:
        return asset if asset.startswith(mount) else mount.rstrip(b"/") + asset

    rows = []
    position = 0
    while position < len(content):
        identifier = NEXT_FLIGHT_ROW.match(content, position)
        if identifier is None:
            return content
        start = identifier.end()
        length = NEXT_FLIGHT_LENGTH.match(content, start)
        if length:
            # Text and typed arrays can contain newlines. Preserve their
            # byte lengths and avoid mistaking their content for asset rows.
            end = length.end() + int(length[1], 16)
            if end > len(content):
                return content
            rows.append(content[position:end])
        else:
            end = content.find(b"\n", start) + 1
            if not end:
                return content
            payload = content[start:end]
            if payload.startswith((b"I[", b"H")) or NEXT_STATIC_URL.match(payload):
                payload = NEXT_STATIC_URL.sub(lambda match: b'"' + scoped(match[1]), payload)
            else:
                payload = NEXT_ASSET_PROP.sub(lambda match: match[1] + b'"' + scoped(match[2]), payload)
            rows.append(content[position:start] + payload)
        position = end
    return b"".join(rows)


def _rewrite_next_navigation(content: bytes) -> bytes:
    # The iframe cannot intercept Location navigations on its opaque origin.
    # Change direct writes in bundled Next scripts, skipping literals and comments.
    if len(content) > MAX_NEXT_SCRIPT_BYTES or b"window.location.href" not in content:
        return content
    try:
        script = content.decode("utf-8")
    except UnicodeError:
        return content
    from pygments.lexers.javascript import JavascriptLexer
    from pygments.token import Comment, Name

    output = []
    cursor = 0
    previous = ""
    for offset, token, value in JavascriptLexer().get_tokens_unprocessed(script):
        if value == "window" and token in Name and not previous.endswith("."):
            assignment = NEXT_LOCATION_ASSIGNMENT.match(script, offset)
            if assignment:
                output.extend((script[cursor:assignment.start(1)], "__autoyouPreviewRedirect"))
                cursor = assignment.end(1)
        if token not in Comment and not value.isspace():
            previous = value
    if not output:
        return content
    output.append(script[cursor:])
    return "".join(output).encode("utf-8")


def _read_document(path: Path) -> bytes:
    with path.open("rb") as document:
        return document.read(MAX_PREVIEW_BYTES + 1)


async def _static_preview(request: Request, directory: Path, path: str, prefix: str, assets: Path,
                          headers: dict[str, str], storage: dict) -> Response:
    if request.method not in {"GET", "HEAD"}:
        return Response(status_code=405, headers={**headers, "Allow": "GET, HEAD, OPTIONS"})
    try:
        selected = await asyncio.to_thread(
            served_file, directory, path, allow_index_fallback="text/html" in request.headers.get("accept", ""),
        )
    except BuildError as exc:
        raise HTTPException(400, "Invalid app path.") from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(404, "The saved app file is unavailable.") from exc
    if selected is None:
        raise HTTPException(404, "The saved app file is unavailable.")
    file, redirect = selected
    if redirect:
        location = prefix.rstrip("/") + _target_path(path) + "/"
        return RedirectResponse(location + (f"?{request.url.query}" if request.url.query else ""), headers=headers)
    media_type = ASSET_TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file)[0] or "application/octet-stream"
    if media_type not in {"text/html", "text/css"}:
        return FileResponse(file, headers=headers, media_type=media_type)
    try:
        raw = await asyncio.to_thread(_read_document, file)
    except OSError as exc:
        raise HTTPException(404, "The saved app file is unavailable.") from exc
    if len(raw) > MAX_PREVIEW_BYTES:
        raise HTTPException(502, "The app response exceeds the preview size limit.")
    document_path = _target_path(file.relative_to(directory).as_posix())
    content = _rewrite_document(raw, media_type, prefix, document_path, assets,
                                htmx_request=request.headers.get("hx-request") == "true", storage=storage)
    return Response(content if request.method == "GET" else b"", media_type=media_type,
                    headers={**headers, "Content-Length": str(len(content))})


async def _reject_socket_redirect(_session, _context, _params) -> None:
    raise aiohttp.ClientConnectionError("App WebSocket endpoints cannot redirect")


async def _relay_socket(websocket: WebSocket, upstream: aiohttp.ClientWebSocketResponse) -> None:
    await websocket.accept(subprotocol=upstream.protocol)

    async def send_to_app() -> int | None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return None
            text = message.get("text")
            data = message.get("bytes")
            if text is not None:
                if len(text.encode("utf-8")) > MAX_SOCKET_MESSAGE_BYTES:
                    return 1009
                await upstream.send_str(text)
            elif data is not None:
                if len(data) > MAX_SOCKET_MESSAGE_BYTES:
                    return 1009
                await upstream.send_bytes(data)

    async def receive_from_app() -> int:
        async for message in upstream:
            if message.type == aiohttp.WSMsgType.TEXT:
                await websocket.send_text(message.data)
            elif message.type == aiohttp.WSMsgType.BINARY:
                await websocket.send_bytes(message.data)
            elif message.type == aiohttp.WSMsgType.ERROR:
                break
        code = upstream.close_code
        if code in {1000, 1001, 1002, 1003, 1007, 1008, 1009, 1011, 1012, 1013, 1014} or (code and 3000 <= code < 5000):
            return code
        return 1011

    tasks = [asyncio.create_task(send_to_app()), asyncio.create_task(receive_from_app())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        codes = [task.result() for task in done]
        if None not in codes:
            with suppress(OSError, RuntimeError, WebSocketDisconnect):
                await websocket.close(code=max(codes))
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def create_app(builder: AppBuilds | None = None) -> FastAPI:
    builds = builder or AppBuilds()

    @asynccontextmanager
    async def lifespan(_app):
        builds.resume()
        yield

    # Preview routes use a scoped capability instead of AutoYou cookies. Keep
    # the normal website CSRF and OTP middleware on all management routes.
    outer = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @outer.websocket("/runtime/{job_id}/{token}/{path:path}")
    async def runtime_socket(websocket: WebSocket, job_id: str, token: str, path: str):
        try:
            if not request_can_build_apps(websocket) or path.startswith(f"{ASSET_ROUTE}/") or path == PREVIEW_STORAGE_ROUTE:
                raise KeyError(job_id)
            preview = builds.preview_target(job_id, token)
            if isinstance(preview, Path):
                raise KeyError(job_id)
            port, fingerprint, host = preview
            target = f"wss://{host}:{port}{_target_path(path)}"
        except (KeyError, HTTPException):
            await websocket.close(code=1008, reason="App preview is unavailable")
            return
        if websocket.url.query:
            target += "?" + websocket.url.query
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_reject_socket_redirect)
        try:
            async with aiohttp.ClientSession(trust_env=False, cookie_jar=builds.preview_cookies(token),
                                             trace_configs=[trace], timeout=aiohttp.ClientTimeout(connect=5)) as session:
                async with session.ws_connect(
                    target, protocols=websocket.scope.get("subprotocols", ()), heartbeat=20,
                    max_msg_size=MAX_SOCKET_MESSAGE_BYTES, ssl=aiohttp.Fingerprint(fingerprint),
                ) as upstream:
                    await _relay_socket(websocket, upstream)
        except WebSocketDisconnect:
            return
        except (aiohttp.ClientError, OSError, TimeoutError):
            with suppress(OSError, RuntimeError, WebSocketDisconnect):
                await websocket.close(code=1011, reason="App connection unavailable")

    @outer.api_route("/runtime/{job_id}/{token}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def runtime(request: Request, job_id: str, token: str, path: str):
        if not request_can_build_apps(request):
            raise HTTPException(404, "App preview is unavailable.")
        try:
            preview = builds.preview_target(job_id, token)
        except KeyError as exc:
            raise HTTPException(404, "This preview expired. Open the app from App Builder again.") from exc
        session_state = builds.preview_session(token)
        prefix = f"{BASE}runtime/{job_id}/{token}/"
        headers = {
            **PREVIEW_HEADERS, "Access-Control-Allow-Methods": "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": ", ".join(sorted(SAFE_REQUEST_HEADERS | {APP_AUTHORIZATION_HEADER})),
            "Access-Control-Expose-Headers": ", ".join(sorted(HTMX_RESPONSE_HEADERS | {"content-disposition"})),
        }
        if path == PREVIEW_STORAGE_ROUTE:
            headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=headers)
            if request.method != "POST":
                return Response(status_code=405, headers={**headers, "Allow": "POST, OPTIONS"})
            try:
                data = json.loads(await _body(request, PREVIEW_STORAGE_LIMIT))
            except (ValueError, RecursionError) as exc:
                raise HTTPException(400, "Invalid preview storage data.") from exc
            if (not isinstance(data, dict) or data.keys() - {"localStorage", "sessionStorage"}
                    or any(not isinstance(items, dict) or any(not isinstance(value, str) for value in items.values())
                           for items in data.values())):
                raise HTTPException(400, "Invalid preview storage data.")
            session_state.storage = data
            return Response(status_code=204, headers=headers)
        if isinstance(preview, Path):
            headers["Access-Control-Allow-Methods"] = "GET, HEAD, OPTIONS"
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=headers)
        asset_folder = builds.path(job_id) / ASSET_DIRECTORY
        if path.startswith(f"{ASSET_ROUTE}/"):
            if request.method not in {"GET", "HEAD"}:
                raise HTTPException(405, "Browser assets are read-only.")
            address = path.removeprefix(f"{ASSET_ROUTE}/")
            asset = parse_asset("https://" + address) if not request.url.query else None
            if asset and address == asset.host + asset.path:
                file = asset.available_file(asset_folder)
                if file:
                    return FileResponse(file, headers=headers, media_type=asset.media_type)
            raise HTTPException(404, "This browser asset is unavailable.")
        if isinstance(preview, Path):
            return await _static_preview(request, preview, path, prefix, asset_folder, headers, session_state.storage)
        port, fingerprint, host = preview
        target_path = _target_path(path)
        target = f"https://{host}:{port}{target_path}"
        if request.url.query:
            target += "?" + request.url.query
        data = await _body(request, MAX_APP_REQUEST_BYTES)
        forwarded = {key: value for key, value in request.headers.items() if key in SAFE_REQUEST_HEADERS}
        app_authorization = request.headers.get(APP_AUTHORIZATION_HEADER, "")
        if APP_BEARER.fullmatch(app_authorization):
            forwarded["authorization"] = app_authorization
        current_url = _app_current_url(forwarded.pop("hx-current-url", ""), prefix, target)
        if current_url:
            forwarded["hx-current-url"] = current_url
        if forwarded.get("next-url", "").startswith(prefix):
            forwarded["next-url"] = forwarded["next-url"][len(prefix) - 1:]
        htmx_request = forwarded.get("hx-request") == "true"
        wants_events = request.method == "GET" and "text/event-stream" in forwarded.get("accept", "").lower()
        connection = AsyncExitStack()
        streaming = False
        try:
            timeout = aiohttp.ClientTimeout(total=3600 if wants_events else 24, connect=3, sock_read=26)
            cookies = builds.preview_cookies(token)
            certificate = aiohttp.Fingerprint(fingerprint)
            session = await connection.enter_async_context(aiohttp.ClientSession(
                trust_env=False, cookie_jar=cookies, timeout=timeout,
            ))
            reply = await connection.enter_async_context(session.request(
                request.method, target, data=data or None, headers=forwarded,
                allow_redirects=False, ssl=certificate,
            ))
            headers.update({key: value for key, value in reply.headers.items() if key.lower() in SAFE_RESPONSE_HEADERS})
            disposition = reply.headers.get("Content-Disposition", "").strip()
            attachment = DOWNLOAD_DISPOSITION.fullmatch(disposition) is not None
            if attachment:
                headers["Content-Disposition"] = disposition
            if htmx_request:
                document_path = urlsplit(current_url).path if current_url else target_path
                for name in HTMX_RESPONSE_HEADERS:
                    if value := reply.headers.get(name):
                        rebased = _htmx_response_header(name, value, prefix, document_path, host)
                        if rebased is not None:
                            headers[name] = rebased
            if 300 <= reply.status < 400 and reply.headers.get("Location"):
                headers["Location"] = _preview_location(prefix, target_path, reply.headers["Location"], host)
            if wants_events and not attachment and reply.content_type == "text/event-stream" and reply.status == 200:
                async def events():
                    try:
                        async for chunk in reply.content.iter_any():
                            yield chunk
                    except (aiohttp.ClientError, TimeoutError):
                        return
                    finally:
                        await connection.aclose()

                streaming = True
                return StreamingResponse(events(), headers=headers)
            content = bytearray()
            async for chunk in reply.content.iter_chunked(128 * 1024):
                if len(content) + len(chunk) > MAX_PREVIEW_BYTES:
                    raise HTTPException(502, "The app response exceeds the preview size limit.")
                content.extend(chunk)
            if attachment:
                return Response(bytes(content), status_code=reply.status, headers=headers)
            if content and reply.content_type in {"text/html", "text/css"}:
                browser_cookie = ""
                document_path = target_path
                if session_state.framework == "streamlit" and reply.content_type == "text/html" and not htmx_request:
                    browser_cookie = await _streamlit_preview_cookie(session, cookies, target, certificate)
                if session_state.static and reply.status == 200 and reply.content_type == "text/html":
                    document_path = _static_document_path(reply.headers.get("Content-Location", ""), target_path)
                content = _rewrite_document(bytes(content), reply.content_type, prefix, document_path, asset_folder,
                                            htmx_request=htmx_request, upstream_authority=urlsplit(target).netloc,
                                            storage=session_state.storage, root_document_base=session_state.root_document_base,
                                            browser_cookie=browser_cookie)
            if content and reply.content_type == "text/x-component":
                content = _rewrite_next_flight(bytes(content), prefix)
            if (content and reply.status == 200 and reply.content_type in {"text/javascript", "application/javascript"}
                    and NEXT_SCRIPT_PATH.fullmatch(target_path) and b"window.location.href" in content):
                original = bytes(content)
                content = await asyncio.to_thread(_rewrite_next_navigation, original)
                if content is not original:
                    headers = {key: value for key, value in headers.items() if key.lower() not in {"etag", "last-modified"}}
            if content and reply.content_type == "text/html":
                headers = {key: value for key, value in headers.items() if key.lower() != "content-type"}
                headers["Content-Type"] = "text/html; charset=utf-8"
            return Response(bytes(content), status_code=reply.status, headers=headers)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HTTPException(502, "The app is offline. Reopen it from App Builder to restore it.") from exc
        finally:
            if not streaming:
                await connection.aclose()

    def add_routes(app, _agent):
        @app.exception_handler(BuildError)
        async def build_error(_request, exc):
            return _api({"detail": str(exc)}, 422)

        @app.exception_handler(KeyError)
        async def build_not_found(_request, _exc):
            return _api({"detail": "Build not found."}, 404)

        @app.get("/api/builds")
        async def list_builds(request: Request, capabilities: bool = False):
            _authorize(request)
            result: dict[str, object] = {"builds": builds.list(include_upload_receipt=capabilities)}
            if capabilities:
                result["idempotent_uploads"] = True
                result["upload_sha256"] = True
                result["upload_chunk_bytes"] = _upload_chunk_bytes(request)
            return _api(result)

        @app.post("/api/builds")
        async def create_build(request: Request):
            _authorize(request)
            payload = await _json(request)
            kind, value = payload.get("kind"), payload.get("source")
            if not isinstance(kind, str) or not isinstance(value, str):
                raise HTTPException(400, "Supply a project source.")
            created = builds.create(kind, value.strip(), payload.get("size", 0), plan=payload.get("plan"),
                                    upload_key=payload.get("upload_key"), sha256=payload.get("sha256"))
            if kind in {"upload", "archive"}:
                created["upload_chunk_bytes"] = _upload_chunk_bytes(request)
            return _api(created, 202)

        @app.get("/api/builds/{job_id}")
        async def one_build(request: Request, job_id: str):
            _authorize(request)
            return _api(builds.public(builds.read(job_id)))

        @app.put("/api/builds/{job_id}/upload")
        async def upload(request: Request, job_id: str, offset: int):
            _authorize(request)
            result = builds.upload(job_id, offset, await _body(request, UPLOAD_CHUNK_BYTES))
            return _api(result, 409 if result.get("expected_offset") else 200)

        @app.post("/api/builds/{job_id}/finish")
        async def finish(request: Request, job_id: str):
            _authorize(request)
            return _api(await asyncio.to_thread(builds.finish_upload, job_id), 202)

        @app.post("/api/builds/{job_id}/restart")
        async def restart(request: Request, job_id: str):
            _authorize(request)
            payload = await _json(request, allow_empty=True)
            return _api(builds.restart(job_id, plan=payload.get("plan")), 202)

        @app.get("/api/builds/{job_id}/verify")
        async def verify(request: Request, job_id: str):
            _authorize(request)
            return _api({"ready": await builds.verify(job_id)})

        @app.delete("/api/builds/{job_id}")
        async def delete(request: Request, job_id: str):
            _authorize(request)
            await builds.remove(job_id)
            return _api({"removed": True})

        @app.post("/api/builds/{job_id}/initial-login")
        async def initial_login(request: Request, job_id: str):
            _authorize(request)
            job = builds.read(job_id)
            if job["phase"] != "ready" or (job.get("plan") or {}).get("framework") != "fastapi-project":
                raise HTTPException(404, "This app has no initial login details.")
            return _api({"email": INITIAL_EMAIL, "password": credentials(builds.path(job_id))["password"]})

        @app.post("/api/builds/{job_id}/invoke")
        async def invoke(request: Request, job_id: str):
            _authorize(request)
            value = (await _json(request)).get("arguments", "")
            if not isinstance(value, str) or len(value) > 1024 or "\x00" in value:
                raise HTTPException(400, "Enter up to 1,024 characters of command arguments.")
            try:
                args = shlex.split(value)
            except ValueError as exc:
                raise HTTPException(400, "Close the quoted argument and try again.") from exc
            return _api({"output": await builds.invoke(job_id, args)})

        @app.get("/apps/{job_id}/")
        async def open_app(request: Request, job_id: str):
            try:
                _authorize(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
                return RedirectResponse(BASE, status_code=303, headers=NO_STORE)
            job = builds.read(job_id)
            if job["phase"] != "ready":
                return RedirectResponse(f"{BASE}?build={job_id}", status_code=303, headers=NO_STORE)
            if not await builds.verify(job_id):
                builds.restart(job_id)
                return RedirectResponse(f"{BASE}?build={job_id}", status_code=303, headers=NO_STORE)
            preview = f"{BASE}runtime/{job_id}/{builds.grant(job)}/" if job.get("port") or job.get("static_directory") else ""
            return HTMLResponse(imported_app_page(job, preview), headers=LAUNCH_HEADERS)

    inner = create_agent_chat_app(AGENT, "App Builder", "Build an app from a project.", FRONTEND, add_routes)
    outer.mount("/", inner)
    return outer


app = create_app()
