"""Integration tests for the standard-library NVDACli client."""

from __future__ import annotations

import json
import importlib.util
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import cast
from unittest import mock


_ROOT = Path(__file__).parents[1]
_CLIENT = _ROOT / "nvdacli.py"
_CANONICAL_CLIENT = _ROOT / "plugins" / "nvda-cli" / "scripts" / "nvdacli.py"


def _loadClientModule() -> ModuleType:
	spec = importlib.util.spec_from_file_location("nvdacli_test_client", _CANONICAL_CLIENT)
	if spec is None or spec.loader is None:
		raise RuntimeError(f"Unable to load {_CANONICAL_CLIENT}")
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


_CLIENT_MODULE = _loadClientModule()


class _FakeServer:
	def __init__(self, responseFactory: Callable[[dict[str, object]], dict[str, object]]) -> None:
		self._responseFactory = responseFactory
		self._socket = socket.socket()
		self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
		self._socket.bind(("127.0.0.1", 0))
		self._socket.listen()
		self._socket.settimeout(0.1)
		self.port = cast(tuple[str, int], self._socket.getsockname())[1]
		self.requests: queue.Queue[dict[str, object]] = queue.Queue()
		self._stop = threading.Event()
		self._thread = threading.Thread(target=self._serve, daemon=True)
		self._thread.start()

	def _serve(self) -> None:
		while not self._stop.is_set():
			try:
				connection, _address = self._socket.accept()
			except TimeoutError:
				continue
			except OSError:
				return
			with connection:
				with connection.makefile("rb") as requestFile:
					line = requestFile.readline()
				if not line:
					continue
				request = cast(dict[str, object], json.loads(line))
				self.requests.put(request)
				response = self._responseFactory(request)
				connection.sendall(
					json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n",
				)

	def close(self) -> None:
		self._stop.set()
		self._socket.close()
		self._thread.join(timeout=1)


class NVDACliTests(unittest.TestCase):
	def test_versionIsAvailableWithoutNVDA(self) -> None:
		completed = self._run("--version")
		self.assertEqual(0, completed.returncode, completed.stderr)
		self.assertEqual(f"nvdacli.py {_CLIENT_MODULE.__version__}\n", completed.stdout)

	def _connectionFile(
		self,
		directory: Path,
		port: int,
		token: str = "test-token",
		*,
		name: str = "connection.json",
		pid: int | None = None,
		started: str | int | float = "2026-07-10T00:00:00Z",
		configPath: str = "C:\\test-config",
	) -> Path:
		path = directory / name
		path.write_text(
			json.dumps(
				{
					"host": "127.0.0.1",
					"port": port,
					"token": token,
					"pid": pid or os.getpid(),
					"started": started,
					"protocol": 1,
					"configPath": configPath,
					"addonVersion": "0.1.0",
					"nvdaVersion": "2026.3.0",
				},
			),
			encoding="utf-8",
		)
		return path

	def _run(
		self,
		*arguments: str,
		inputText: str | None = None,
		environment: dict[str, str] | None = None,
	) -> subprocess.CompletedProcess[str]:
		return subprocess.run(
			[sys.executable, str(_CLIENT), *arguments],
			input=inputText,
			text=True,
			capture_output=True,
			timeout=5,
			cwd=_ROOT,
			env=environment,
			check=False,
		)

	def test_roundTripParsesParamsAndAuthenticates(self) -> None:
		server = _FakeServer(
			lambda request: {"id": request["id"], "ok": True, "result": {"accepted": True}},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			directory = Path(temporaryDirectory)
			connection = self._connectionFile(directory, server.port)
			textFile = directory / "value.txt"
			textFile.write_text("file text", encoding="utf-8")
			completed = self._run(
				"--connection",
				str(connection),
				"--compact",
				"--json",
				'{"fromJson":1,"override":"old"}',
				"custom.method",
				"enabled=true",
				"count=3",
				'object={"x":1}',
				"plain=hello",
				"override=new",
				f"fileText=@{textFile}",
				"stdinText=@-",
				inputText="stdin text",
			)
		request = server.requests.get(timeout=1)
		self.assertEqual(0, completed.returncode, completed.stderr)
		self.assertEqual({"accepted": True}, json.loads(completed.stdout))
		self.assertEqual("test-token", request["token"])
		self.assertEqual("custom.method", request["method"])
		self.assertEqual(10_000, request["timeoutMs"])
		self.assertEqual(
			{
				"fromJson": 1,
				"override": "new",
				"enabled": True,
				"count": 3,
				"object": {"x": 1},
				"plain": "hello",
				"fileText": "file text",
				"stdinText": "stdin text",
			},
			request["params"],
		)

	def test_outputIsUtf8WhenInheritedEncodingIsAscii(self) -> None:
		server = _FakeServer(
			lambda request: {"id": request["id"], "ok": True, "result": {"text": "中文 😀"}},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			connection = self._connectionFile(Path(temporaryDirectory), server.port)
			environment = os.environ.copy()
			environment.update({"PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii"})
			completed = subprocess.run(
				[sys.executable, str(_CLIENT), "--connection", str(connection), "--compact", "status"],
				capture_output=True,
				timeout=5,
				cwd=_ROOT,
				env=environment,
				check=False,
			)
		self.assertEqual(0, completed.returncode, completed.stderr.decode("utf-8"))
		self.assertEqual({"text": "中文 😀"}, json.loads(completed.stdout.decode("utf-8")))

	def test_remoteErrorUsesDedicatedExitCode(self) -> None:
		server = _FakeServer(
			lambda request: {
				"id": request["id"],
				"ok": False,
				"error": {
					"type": "BadRequest",
					"message": "rejected",
					"details": {"field": "name"},
					"traceback": "remote traceback",
				},
			},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			connection = self._connectionFile(Path(temporaryDirectory), server.port)
			completed = self._run("--connection", str(connection), "--compact", "anything")
		self.assertEqual(5, completed.returncode)
		self.assertEqual("", completed.stdout)
		self.assertEqual(
			{
				"ok": False,
				"error": {
					"type": "BadRequest",
					"message": "rejected",
					"details": {"field": "name"},
					"traceback": "remote traceback",
				},
			},
			json.loads(completed.stderr),
		)

	def test_requestAllowsResponseGraceAndReportsAmbiguousTimeouts(self) -> None:
		connectionType = getattr(_CLIENT_MODULE, "_Connection")
		request = getattr(_CLIENT_MODULE, "_request")
		clientError = getattr(_CLIENT_MODULE, "_ClientError")
		connection = connectionType(
			path=Path("connection.json"),
			host="127.0.0.1",
			port=12345,
			token="test-token",
			pid=os.getpid(),
			started=0,
			protocol=1,
			configPath=None,
			addonVersion=None,
			nvdaVersion=None,
		)
		client = mock.MagicMock()
		client.__enter__.return_value = client
		responseFile = client.makefile.return_value.__enter__.return_value
		responseFile.readline.side_effect = TimeoutError
		with (
			mock.patch.object(_CLIENT_MODULE.socket, "create_connection", return_value=client),
			self.assertRaises(clientError) as raised,
		):
			request(connection, "addon.install", {"path": "test.nvda-addon"}, 0.25)
		self.assertEqual("Timeout", raised.exception.errorType)
		self.assertEqual(
			{"method": "addon.install", "requestSent": True, "stateMayHaveChanged": True},
			raised.exception.details,
		)
		client.settimeout.assert_has_calls([mock.call(0.25), mock.call(1.25)])

	def test_connectionMustUseSupportedLoopbackProtocol(self) -> None:
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			directory = Path(temporaryDirectory)
			connection = self._connectionFile(directory, 12345)
			data = json.loads(connection.read_text(encoding="utf-8"))
			data["host"] = "localhost"
			connection.write_text(json.dumps(data), encoding="utf-8")
			completed = self._run("--connection", str(connection), "ping")
		self.assertEqual(3, completed.returncode)
		self.assertEqual("InvalidConnection", json.loads(completed.stderr)["error"]["type"])

		with tempfile.TemporaryDirectory() as temporaryDirectory:
			directory = Path(temporaryDirectory)
			connection = self._connectionFile(directory, 12345)
			data = json.loads(connection.read_text(encoding="utf-8"))
			data["protocol"] = 2
			connection.write_text(json.dumps(data), encoding="utf-8")
			completed = self._run("--connection", str(connection), "ping")
		self.assertEqual(3, completed.returncode)
		self.assertEqual("InvalidConnection", json.loads(completed.stderr)["error"]["type"])

	def test_nullIdRemoteErrorIsNotMaskedByIdValidation(self) -> None:
		server = _FakeServer(
			lambda _request: {
				"id": None,
				"ok": False,
				"error": {
					"type": "BridgeRequestError",
					"message": "Too many concurrent requests",
				},
			},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			connection = self._connectionFile(Path(temporaryDirectory), server.port)
			completed = self._run("--connection", str(connection), "--compact", "anything")
		self.assertEqual(5, completed.returncode)
		error = json.loads(completed.stderr)["error"]
		self.assertEqual("BridgeRequestError", error["type"])
		self.assertEqual("Too many concurrent requests", error["message"])

	def test_discoverIgnoresStaleConnection(self) -> None:
		server = _FakeServer(
			lambda request: {
				"id": request["id"],
				"ok": True,
				"result": {"ready": True, "pid": os.getpid()},
			},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			directory = localAppData / "NVDACli"
			directory.mkdir()
			live = self._connectionFile(directory, server.port)
			live.rename(directory / "live.json")
			with socket.socket() as unusedSocket:
				unusedSocket.bind(("127.0.0.1", 0))
				stalePort = cast(tuple[str, int], unusedSocket.getsockname())[1]
			self._connectionFile(directory, stalePort).rename(directory / "stale.json")
			environment = os.environ.copy()
			environment["LOCALAPPDATA"] = str(localAppData)
			environment.pop("NVDACLI_CONNECTION", None)
			completed = self._run("--compact", "discover", environment=environment)
		self.assertEqual(0, completed.returncode, completed.stderr)
		connections = json.loads(completed.stdout)
		self.assertEqual(1, len(connections))
		self.assertEqual(server.port, connections[0]["port"])
		self.assertNotIn("token", connections[0])

	def test_discoverProbesUnresponsiveEndpointsConcurrently(self) -> None:
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			directory = localAppData / "NVDACli"
			directory.mkdir()
			for index in range(4):
				self._connectionFile(
					directory,
					49152 + index,
					name=f"stale-{index}.json",
					pid=os.getpid() + index,
				)
			barrier = threading.Barrier(4)

			def probe(_connection: object, _timeout: float) -> bool:
				barrier.wait(timeout=1)
				return False

			with (
				mock.patch.dict(
					os.environ,
					{"LOCALAPPDATA": str(localAppData)},
				),
				mock.patch.object(_CLIENT_MODULE, "_isEndpointLive", side_effect=probe) as isLive,
			):
				os.environ.pop("NVDACLI_CONNECTION", None)
				connections = _CLIENT_MODULE._findConnections(
					None,
					None,
					0.2,
					requireLive=True,
				)
		self.assertEqual([], connections)
		self.assertEqual(4, isLive.call_count)

	def test_waitReadyHonorsPollingInterval(self) -> None:
		waitReady = getattr(_CLIENT_MODULE, "_waitReady")
		connection = mock.Mock()
		connection.publicData.return_value = {"pid": os.getpid()}
		clientTime = getattr(_CLIENT_MODULE, "time")
		with (
			mock.patch.object(
				_CLIENT_MODULE,
				"_findConnections",
				side_effect=[[], [connection]],
			),
			mock.patch.object(clientTime, "sleep") as sleep,
		):
			result = waitReady(None, None, 0.1, {"timeout": 1.0, "interval": 0.25})
		self.assertEqual({"pid": os.getpid()}, result)
		sleep.assert_called_once_with(0.25)

	def test_waitReadyFindsDelayedEndpoint(self) -> None:
		server = _FakeServer(
			lambda request: {
				"id": request["id"],
				"ok": True,
				"result": {"ready": True, "pid": os.getpid()},
			},
		)
		self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			directory = localAppData / "NVDACli"
			directory.mkdir()
			environment = os.environ.copy()
			environment["LOCALAPPDATA"] = str(localAppData)
			environment.pop("NVDACLI_CONNECTION", None)

			def publishEndpoint() -> None:
				self._connectionFile(directory, server.port)

			timer = threading.Timer(0.2, publishEndpoint)
			timer.start()
			self.addCleanup(timer.cancel)
			started = time.monotonic()
			completed = self._run(
				"--compact",
				"wait-ready",
				"timeout=2",
				"interval=0.1",
				environment=environment,
			)
			elapsed = time.monotonic() - started
		self.assertEqual(0, completed.returncode, completed.stderr)
		self.assertGreaterEqual(elapsed, 0.15)

	def test_multipleEndpointsRequireExplicitSelection(self) -> None:
		servers = [
			_FakeServer(
				lambda request, pid=pid: {
					"id": request["id"],
					"ok": True,
					"result": {"ready": True, "pid": pid},
				},
			)
			for pid in (os.getpid(), os.getpid() + 1)
		]
		for server in servers:
			self.addCleanup(server.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			directory = localAppData / "NVDACli"
			directory.mkdir()
			for index, server in enumerate(servers):
				self._connectionFile(
					directory,
					server.port,
					name=f"{index}.json",
					pid=os.getpid() + index,
				)
			environment = os.environ.copy()
			environment["LOCALAPPDATA"] = str(localAppData)
			environment.pop("NVDACLI_CONNECTION", None)
			completed = self._run("--compact", "ping", environment=environment)
		self.assertEqual(3, completed.returncode)
		error = json.loads(completed.stderr)["error"]
		self.assertEqual("AmbiguousConnection", error["type"])
		self.assertEqual(2, len(error["details"]["connections"]))

	def test_restartReadyWaitsForAuthenticatedNewEndpoint(self) -> None:
		newPid = os.getpid() + 1
		newServer = _FakeServer(
			lambda request: {
				"id": request["id"],
				"ok": True,
				"result": {"ready": True, "pid": newPid},
			},
		)
		self.addCleanup(newServer.close)
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			localAppData = Path(temporaryDirectory)
			directory = localAppData / "NVDACli"
			directory.mkdir()
			published = threading.Event()
			unrelatedServer = _FakeServer(
				lambda request: {
					"id": request["id"],
					"ok": True,
					"result": {"ready": True, "pid": newPid + 1},
				},
			)
			self.addCleanup(unrelatedServer.close)

			def publishNewEndpoint() -> None:
				self._connectionFile(
					directory,
					unrelatedServer.port,
					"unrelated-token",
					name="unrelated.json",
					pid=newPid + 1,
					started=time.time(),
					configPath="C:\\other-config",
				)
				self._connectionFile(
					directory,
					newServer.port,
					"new-token",
					name="new.json",
					pid=newPid,
					started=time.time(),
				)
				published.set()

			def oldResponse(request: dict[str, object]) -> dict[str, object]:
				if request["method"] == "nvda.restart":
					threading.Timer(0.1, publishNewEndpoint).start()
					result: object = {"scheduled": True, "action": "restart"}
				else:
					result = {"ready": True, "pid": os.getpid()}
				return {"id": request["id"], "ok": True, "result": result}

			oldServer = _FakeServer(oldResponse)
			self.addCleanup(oldServer.close)
			self._connectionFile(
				directory,
				oldServer.port,
				name="old.json",
				started=time.time() - 60,
			)
			environment = os.environ.copy()
			environment["LOCALAPPDATA"] = str(localAppData)
			environment.pop("NVDACLI_CONNECTION", None)
			completed = self._run(
				"--compact",
				"restart-ready",
				"timeout=2",
				"interval=0.05",
				environment=environment,
			)
		self.assertTrue(published.is_set())
		self.assertEqual(0, completed.returncode, completed.stderr)
		result = json.loads(completed.stdout)
		self.assertEqual(os.getpid(), result["previous"]["pid"])
		self.assertEqual(newPid, result["connection"]["pid"])
		methods = [oldServer.requests.get(timeout=1)["method"] for _index in range(2)]
		self.assertEqual(["ping", "nvda.restart"], methods)


if __name__ == "__main__":
	unittest.main()
