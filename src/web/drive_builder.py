"""Bounded Web child upload staging. Only complete bodies reach DriveUploads."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import threading

from fastapi.responses import JSONResponse

from src.meta_campaign_agent import web_drive_library
from src.meta_campaign_agent.drive_media import DriveMediaError, MediaChanged, safe_component
from src.meta_campaign_agent.drive_uploads import MAX_BYTES, _folder_ref
from src.web import operational_auth, web_child

_lock = threading.Lock()
_pending = {}
CHUNK = 1024 * 1024


def authorize():
    if web_child.is_web_child():
        return operational_auth.scope()["actor"]["email"]
    return None


def metadata(catalog, library):
    folders = [{"selection": _folder_ref(library.root_id, key), "folder": path}
               for key, path in catalog.folders]
    try:
        writable = web_child.is_web_child() and web_drive_library.web_uploads().library is library
    except DriveMediaError:
        writable = False
    return {"folders": folders, "can_upload": writable}


def catalog_response(data, request):
    revision = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    headers = {"ETag": f'"{revision}"', "Cache-Control": "private, no-store"}
    if request and request.headers.get("if-none-match") == headers["ETag"]:
        from fastapi.responses import Response
        return Response(status_code=304, headers=headers)
    return JSONResponse({**data, "revision": revision}, headers=headers)


def _discard(key, expected):
    with _lock:
        if _pending.get(key) is expected:
            _pending.pop(key)
            expected[0].close()


def _accept(key, offset, block, total, cancel):
    with _lock:
        record = _pending.get(key)
        stream = record[0] if record else None
        if cancel:
            if stream:
                _pending.pop(key)[1].cancel()
                stream.close()
            return None
        if not block or len(block) != min(CHUNK, total - offset):
            raise ValueError
        if offset == 0:
            if stream:
                _pending.pop(key)[1].cancel()
                stream.close()
            if len(_pending) >= 2:
                raise ValueError
            stream = tempfile.TemporaryFile()
        if not stream or stream.tell() != offset:
            raise ValueError
        if record:
            _pending.pop(key)[1].cancel()
        try:
            stream.write(block)
            if stream.tell() == total:
                stream.seek(0)
                return stream

            # A stale timeout must not delete a restarted transfer.
            timer = threading.Timer(120, lambda: _discard(key, pending))
            timer.daemon = True
            pending = (stream, timer)
            timer.start()
            _pending[key] = pending
            return None
        except Exception:
            stream.close()
            raise


def receive(headers, block):
    try:
        actor = authorize()
        if not actor:
            return JSONResponse({"error": "Web sign-in required"}, status_code=403)
        uploads = web_drive_library.web_uploads()
        intent = json.loads(bytes.fromhex(headers["x-drive-intent"]).decode())
        op, folder, name, total = (intent[k] for k in ("id", "folder", "name", "size"))
        offset = int(headers["x-drive-offset"])
        if (not re.fullmatch("[a-f0-9]{32}", op) or not re.fullmatch("folder:[a-f0-9]{64}", folder)
                or not safe_component(name) or type(total) is not int or not 0 <= offset < total <= MAX_BYTES):
            raise ValueError
        key = (actor, uploads.library.root_id, op, folder, name, total)
        cancel = headers.get("x-drive-cancel") == "1"
        staged = _accept(key, offset, block, total, cancel)
        if staged is None:
            return JSONResponse({"state": "cancelled" if cancel else "pending"})
        with staged:
            if authorize() != actor:
                raise operational_auth.Denied(403, "Sign in again")
            operation = hashlib.sha256(f"{actor}\0{op}".encode()).hexdigest()[:32]
            media = uploads.upload(operation, folder, name, staged)
        return JSONResponse({"state": "confirmed", "selection": media.selection})
    except operational_auth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    except (KeyError, ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "Incomplete or invalid upload. Retry from the beginning."}, status_code=400)
    except MediaChanged:
        return JSONResponse({"error": "Library changed. Refresh and choose the folder again."}, status_code=409)
    except (DriveMediaError, OSError, TimeoutError) as exc:
        if str(exc) == "Creative name already exists in the selected folder":
            return JSONResponse({"error": "Name already exists. Choose another filename."}, status_code=409)
        return JSONResponse({"error": "Upload unconfirmed. Check the file format and retry."}, status_code=503)
