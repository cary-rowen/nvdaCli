"""Local JSON-RPC transport for NVDACli."""

from __future__ import annotations

import hmac
import json
import logging
import math
import os
from pathlib import Path
import secrets
import select
import socket
import socketserver
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from typing import Any


PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_CONCURRENT_REQUESTS = 8
_DISCOVERY_DIRECTORY_NAME = "NVDACli"

log = logging.getLogger(__name__)


class BridgeRequestError(ValueError):
	"""Raised when a client request is malformed or unauthorized."""

	isExpected = True


class RequestCancelled(BridgeRequestError):
	"""Raised when a client no longer needs a running request."""

	isExpected = True


class _RequestCancellation:
	def __init__(self, timeoutMs: float | None) -> None:
		self._cancelled = threading.Event()
		self._lock = threading.Lock()
		self._reason = ""
		self._deadline = None if timeoutMs is None else time.monotonic() + timeoutMs / 1000

	def cancel(self, reason: str) -> None:
		with self._lock:
			if self._cancelled.is_set():
				return
			self._reason = reason
			self._cancelled.set()

	def check(self) -> None:
		if self._deadline is not None and time.monotonic() >= self._deadline:
			self.cancel("Client request deadline exceeded")
		if self._cancelled.is_set():
			raise RequestCancelled(self._reason)


class _BridgeTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
	allow_reuse_address = True
	daemon_threads = True
	block_on_close = False

	bridge: "BridgeServer"

	def __init__(self, *args: Any, **kwargs: Any) -> None:
		self._requestSlots = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
		super().__init__(*args, **kwargs)

	def process_request(self, request: Any, client_address: Any) -> None:
		if not self._requestSlots.acquire(blocking=False):
			try:
				request.sendall(
					b'{"id":null,"ok":false,"error":{"type":"BridgeRequestError",'
					b'"message":"Too many concurrent requests"}}\n',
				)
			except OSError:
				pass
			finally:
				self.shutdown_request(request)
			return
		try:
			super().process_request(request, client_address)
		except Exception:
			self._requestSlots.release()
			self.shutdown_request(request)
			raise

	def process_request_thread(self, request: Any, client_address: Any) -> None:
		try:
			super().process_request_thread(request, client_address)
		finally:
			self._requestSlots.release()

	def watchPeerDisconnect(self, request: Any, cancellation: _RequestCancellation) -> None:
		threading.Thread(
			target=self._watchPeerDisconnect,
			args=(request, cancellation),
			name="NVDACliClientMonitor",
			daemon=True,
		).start()

	def _watchPeerDisconnect(self, request: Any, cancellation: _RequestCancellation) -> None:
		while True:
			try:
				readable, _writable, _exceptional = select.select([request], [], [], 0.1)
				if not readable:
					continue
				if request.recv(1, socket.MSG_PEEK):
					time.sleep(0.05)
					continue
			except (BlockingIOError, TimeoutError):
				continue
			except (OSError, ValueError):
				pass
			cancellation.cancel("Client disconnected before request completed")
			return


class _RequestHandler(socketserver.StreamRequestHandler):
	def handle(self) -> None:
		self.request.settimeout(5)
		requestId = None
		try:
			line = self.rfile.readline(MAX_REQUEST_BYTES + 1)
			if not line:
				return
			if len(line) > MAX_REQUEST_BYTES:
				raise BridgeRequestError("Request exceeds the 1 MiB limit")
			if not line.endswith(b"\n"):
				raise BridgeRequestError("Request must be a single newline-terminated JSON object")
			request = json.loads(line.decode("utf-8"))
			if isinstance(request, dict):
				requestId = request.get("id")
				timeoutMs = request.get("timeoutMs")
			else:
				timeoutMs = None
			if timeoutMs is not None:
				if isinstance(timeoutMs, bool) or not isinstance(timeoutMs, int | float):
					raise BridgeRequestError("timeoutMs must be a positive finite number")
				timeoutMs = float(timeoutMs)
				if not math.isfinite(timeoutMs) or timeoutMs <= 0:
					raise BridgeRequestError("timeoutMs must be a positive finite number")
			cancellation = _RequestCancellation(timeoutMs)
			self.server.watchPeerDisconnect(self.request, cancellation)
			response = self.server.bridge.handleRequest(request, cancellation.check)
		except Exception as error:
			response = self.server.bridge.errorResponse(requestId, error)
		try:
			payload = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
		except (TypeError, ValueError):
			log.exception("NVDACli response is not JSON serializable")
			response = self.server.bridge.errorResponse(
				response.get("id"),
				BridgeRequestError("Method returned a result that is not JSON serializable"),
			)
			payload = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
		if len(payload) > MAX_RESPONSE_BYTES:
			payload = (
				json.dumps(
					self.server.bridge.errorResponse(
						response.get("id"),
						BridgeRequestError("Response exceeds the 8 MiB limit; request less data"),
					),
					ensure_ascii=False,
					separators=(",", ":"),
				).encode("utf-8")
				+ b"\n"
			)
		try:
			self.wfile.write(payload)
		except OSError:
			pass


class BridgeServer:
	"""Serve authenticated one-request JSON-RPC connections on loopback."""

	def __init__(
		self,
		dispatch: Callable[[str, Mapping[str, Any], Callable[[], None] | None], Any],
		metadata: Mapping[str, Any],
	) -> None:
		self._dispatch = dispatch
		self._metadata = dict(metadata)
		self._token = secrets.token_urlsafe(32)
		self._server: _BridgeTCPServer | None = None
		self._thread: threading.Thread | None = None
		self._discoveryPath: Path | None = None
		self._started = time.time()

	@property
	def endpoint(self) -> dict[str, Any]:
		if self._server is None:
			raise RuntimeError("Bridge server has not started")
		host, port = self._server.server_address
		return {
			"host": host,
			"port": port,
			"pid": os.getpid(),
			"protocol": PROTOCOL_VERSION,
			"started": self._started,
		}

	def start(self) -> None:
		if self._server is not None:
			return
		self._token = secrets.token_urlsafe(32)
		self._started = time.time()
		server = _BridgeTCPServer(("127.0.0.1", 0), _RequestHandler)
		server.bridge = self
		thread = threading.Thread(
			target=server.serve_forever,
			kwargs={"poll_interval": 0.1},
			name="NVDACliServer",
			daemon=True,
		)
		self._server = server
		self._thread = thread
		try:
			thread.start()
			self._writeDiscoveryFile()
		except Exception:
			self.stop()
			raise

	def stop(self) -> None:
		server, self._server = self._server, None
		thread, self._thread = self._thread, None
		self._removeDiscoveryFile()
		if server is not None:
			if thread is not None and thread.is_alive() and thread is not threading.current_thread():
				server.shutdown()
			server.server_close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(timeout=2)

	def handleRequest(
		self,
		request: Any,
		cancel: Callable[[], None] | None = None,
	) -> dict[str, Any]:
		if not isinstance(request, dict):
			raise BridgeRequestError("Request must be a JSON object")
		requestId = request.get("id")
		token = request.get("token")
		if not isinstance(token, str) or not hmac.compare_digest(token, self._token):
			raise BridgeRequestError("Authentication failed")
		method = request.get("method")
		if not isinstance(method, str) or not method:
			raise BridgeRequestError("method must be a non-empty string")
		params = request.get("params", {})
		if not isinstance(params, dict):
			raise BridgeRequestError("params must be a JSON object")
		try:
			result = self._dispatch(method, params, cancel)
		except Exception as error:
			if getattr(error, "isExpected", False):
				log.debug("NVDACli method %s rejected: %s", method, error)
			else:
				log.exception("NVDACli method %s failed", method)
			return self.errorResponse(requestId, error)
		return {"id": requestId, "ok": True, "result": result}

	def errorResponse(self, requestId: Any, error: Exception) -> dict[str, Any]:
		errorData: dict[str, Any] = {
			"type": type(error).__name__,
			"message": str(error),
		}
		details = getattr(error, "details", None)
		if details is not None:
			errorData["details"] = details
		if not getattr(error, "isExpected", False):
			errorData["traceback"] = "".join(traceback.format_exception(error))
		return {"id": requestId, "ok": False, "error": errorData}

	@staticmethod
	def getDiscoveryDirectory() -> Path:
		base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
		return Path(base) / _DISCOVERY_DIRECTORY_NAME

	def _writeDiscoveryFile(self) -> None:
		directory = self.getDiscoveryDirectory()
		directory.mkdir(parents=True, exist_ok=True)
		path = directory / f"{os.getpid()}.json"
		temporaryPath = directory / f".{os.getpid()}.{threading.get_ident()}.tmp"
		payload = {
			**self.endpoint,
			**self._metadata,
			"token": self._token,
		}
		try:
			temporaryPath.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
			try:
				os.chmod(temporaryPath, 0o600)
			except OSError:
				pass
			os.replace(temporaryPath, path)
		finally:
			temporaryPath.unlink(missing_ok=True)
		self._discoveryPath = path

	def _removeDiscoveryFile(self) -> None:
		path, self._discoveryPath = self._discoveryPath, None
		if path is None:
			return
		try:
			path.unlink(missing_ok=True)
		except OSError:
			pass
