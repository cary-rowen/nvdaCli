"""Integration tests for the NVDACli loopback server."""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType
from typing import cast
from unittest import mock


_ROOT = Path(__file__).parents[1]
_SERVER = _ROOT / "addon" / "globalPlugins" / "nvdaCli" / "server.py"


def _loadServerModule() -> ModuleType:
	spec = importlib.util.spec_from_file_location("nvdacli_test_server", _SERVER)
	if spec is None or spec.loader is None:
		raise RuntimeError(f"Unable to load {_SERVER}")
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


_SERVER_MODULE = _loadServerModule()


class BridgeServerTests(unittest.TestCase):
	def _request(
		self,
		endpoint: dict[str, object],
		token: str,
		method: str,
		*,
		requestId: str = "request",
		requestTimeoutMs: float | None = None,
		timeout: float = 1.0,
	) -> dict[str, object]:
		request: dict[str, object] = {"id": requestId, "token": token, "method": method, "params": {}}
		if requestTimeoutMs is not None:
			request["timeoutMs"] = requestTimeoutMs
		payload = json.dumps(request, separators=(",", ":")).encode() + b"\n"
		with socket.create_connection(
			(cast(str, endpoint["host"]), cast(int, endpoint["port"])),
			timeout=timeout,
		) as client:
			client.settimeout(timeout)
			client.sendall(payload)
			with client.makefile("rb") as responseFile:
				line = responseFile.readline()
		return cast(dict[str, object], json.loads(line))

	def _token(self, localAppData: Path) -> str:
		path = localAppData / "NVDACli" / f"{os.getpid()}.json"
		return cast(str, json.loads(path.read_text(encoding="utf-8"))["token"])

	def test_authenticationErrorKeepsRequestId(self) -> None:
		bridgeServer = getattr(_SERVER_MODULE, "BridgeServer")
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(localAppData)}):
				server = bridgeServer(lambda _method, _params, _cancel: None, {})
				server.start()
				try:
					response = self._request(
						server.endpoint,
						"wrong-token",
						"ping",
						requestId="auth-request",
					)
				finally:
					server.stop()
		self.assertEqual("auth-request", response["id"])
		self.assertIs(False, response["ok"])
		self.assertEqual("Authentication failed", cast(dict[str, object], response["error"])["message"])

	def test_requestDeadlineCancelsDispatch(self) -> None:
		bridgeServer = getattr(_SERVER_MODULE, "BridgeServer")

		def dispatch(_method: str, _params: object, cancel: object) -> None:
			while True:
				if callable(cancel):
					cancel()
				time.sleep(0.01)

		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(localAppData)}):
				server = bridgeServer(dispatch, {})
				server.start()
				try:
					response = self._request(
						server.endpoint,
						self._token(localAppData),
						"wait",
						requestTimeoutMs=50,
					)
				finally:
					server.stop()
		self.assertIs(False, response["ok"])
		error = cast(dict[str, object], response["error"])
		self.assertEqual("RequestCancelled", error["type"])
		self.assertEqual("Client request deadline exceeded", error["message"])
		self.assertNotIn("traceback", error)

	def test_nonSerializableResultReturnsStructuredError(self) -> None:
		bridgeServer = getattr(_SERVER_MODULE, "BridgeServer")
		with (
			tempfile.TemporaryDirectory() as temporaryDirectory,
			mock.patch.object(
				_SERVER_MODULE.log,
				"exception",
			) as logException,
		):
			localAppData = Path(temporaryDirectory)
			with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(localAppData)}):
				server = bridgeServer(lambda _method, _params, _cancel: object(), {})
				server.start()
				try:
					response = self._request(server.endpoint, self._token(localAppData), "invalid-result")
				finally:
					server.stop()
		self.assertIs(False, response["ok"])
		error = cast(dict[str, object], response["error"])
		self.assertEqual("BridgeRequestError", error["type"])
		self.assertIn("not JSON serializable", cast(str, error["message"]))
		self.assertNotIn("traceback", error)
		logException.assert_called_once()

	def test_disconnectedLongRequestsReleaseConnectionSlots(self) -> None:
		bridgeServer = getattr(_SERVER_MODULE, "BridgeServer")
		maxRequests = cast(int, getattr(_SERVER_MODULE, "MAX_CONCURRENT_REQUESTS"))
		release = threading.Event()
		started: queue.Queue[None] = queue.Queue()

		def dispatch(method: str, _params: object, cancel: object) -> object:
			if method == "hold":
				started.put(None)
				while not release.wait(0.01):
					if callable(cancel):
						cancel()
			return {"method": method}

		clients: list[socket.socket] = []
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(localAppData)}):
				server = bridgeServer(dispatch, {})
				server.start()
				token = self._token(localAppData)
				endpoint = cast(dict[str, object], server.endpoint)
				try:
					for index in range(maxRequests):
						client = socket.create_connection(
							(cast(str, endpoint["host"]), cast(int, endpoint["port"])),
							timeout=1,
						)
						client.sendall(
							json.dumps(
								{"id": str(index), "token": token, "method": "hold", "params": {}},
								separators=(",", ":"),
							).encode()
							+ b"\n",
						)
						clients.append(client)
						started.get(timeout=1)
					for client in clients:
						client.close()
					clients.clear()
					deadline = time.monotonic() + 2
					while True:
						try:
							response = self._request(endpoint, token, "quick")
						except (OSError, json.JSONDecodeError):
							response = {}
						if response.get("ok") is True:
							break
						if time.monotonic() >= deadline:
							self.fail("request slots were not released after clients disconnected")
						time.sleep(0.05)
					self.assertEqual({"method": "quick"}, response["result"])
				finally:
					for client in clients:
						client.close()
					release.set()
					server.stop()


if __name__ == "__main__":
	unittest.main()
