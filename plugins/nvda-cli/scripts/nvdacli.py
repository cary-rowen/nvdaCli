"""Standard-library command line client for the NVDACli add-on."""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO, cast


__version__ = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_DISCOVERY = 3
EXIT_TRANSPORT = 4
EXIT_REMOTE = 5

_CONNECTION_ENV = "NVDACLI_CONNECTION"
_DISCOVERY_CONNECT_TIMEOUT = 0.25
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_RESPONSE_TIMEOUT_GRACE = 1.0
_WAIT_INTERVAL = 0.1
_WAIT_TIMEOUT = 30.0
_PROTOCOL_VERSION = 1


@dataclass(frozen=True)
class _Connection:
	path: Path
	host: str
	port: int
	token: str
	pid: int
	started: str | int | float
	protocol: str | int
	configPath: str | None
	addonVersion: str | None
	nvdaVersion: str | None

	def publicData(self) -> dict[str, object]:
		data: dict[str, object] = {
			"connection": str(self.path.resolve()),
			"host": self.host,
			"port": self.port,
			"pid": self.pid,
			"started": self.started,
			"protocol": self.protocol,
		}
		for name in ("configPath", "addonVersion", "nvdaVersion"):
			value = getattr(self, name)
			if value is not None:
				data[name] = value
		return data


class _ClientError(Exception):
	def __init__(
		self,
		exitCode: int,
		errorType: str,
		message: str,
		details: object | None = None,
		tracebackText: str | None = None,
	) -> None:
		super().__init__(message)
		self.exitCode = exitCode
		self.errorType = errorType
		self.message = message
		self.details = details
		self.tracebackText = tracebackText

	def asObject(self) -> dict[str, object]:
		error: dict[str, object] = {"type": self.errorType, "message": self.message}
		if self.details is not None:
			error["details"] = self.details
		if self.tracebackText is not None:
			error["traceback"] = self.tracebackText
		return error


def _positiveFloat(value: str) -> float:
	try:
		parsed = float(value)
	except ValueError as error:
		raise argparse.ArgumentTypeError("must be a number") from error
	if not math.isfinite(parsed) or parsed <= 0:
		raise argparse.ArgumentTypeError("must be a positive finite number")
	return parsed


def _positiveInt(value: str) -> int:
	try:
		parsed = int(value)
	except ValueError as error:
		raise argparse.ArgumentTypeError("must be an integer") from error
	if parsed <= 0:
		raise argparse.ArgumentTypeError("must be positive")
	return parsed


def _buildParser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		description=(
			"Call an NVDACli RPC method. discover, wait-ready, and restart-ready are handled locally."
		),
		epilog=("Exit codes: 0 success, 2 usage, 3 discovery, 4 transport/protocol/timeout, 5 remote error."),
	)
	parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
	parser.add_argument(
		"--connection",
		dest="connectionPath",
		metavar="FILE",
		help=f"connection JSON file (overrides {_CONNECTION_ENV})",
	)
	parser.add_argument("--pid", type=_positiveInt, help="select the endpoint owned by this process")
	parser.add_argument(
		"--rpc-timeout",
		dest="rpcTimeout",
		type=_positiveFloat,
		default=10.0,
		metavar="SECONDS",
		help="connection and server execution timeout (default: 10; response has brief grace)",
	)
	parser.add_argument(
		"--json",
		dest="jsonParams",
		action="append",
		default=[],
		metavar="OBJECT",
		help="merge a JSON object into params; may be repeated and may use @file or @-",
	)
	output = parser.add_mutually_exclusive_group()
	output.add_argument("--pretty", dest="outputFormat", action="store_const", const="pretty")
	output.add_argument("--compact", dest="outputFormat", action="store_const", const="compact")
	output.add_argument("--raw", dest="outputFormat", action="store_const", const="raw")
	parser.set_defaults(outputFormat="pretty")
	parser.add_argument("method", metavar="METHOD")
	parser.add_argument("assignments", nargs="*", metavar="key=value")
	return parser


def _readReference(value: str) -> tuple[str, bool]:
	if value == "@-":
		return sys.stdin.read(), True
	if value.startswith("@@"):
		return value[1:], True
	if not value.startswith("@"):
		return value, False
	path = Path(value[1:])
	try:
		return path.read_text(encoding="utf-8"), True
	except OSError as error:
		raise _ClientError(EXIT_USAGE, "InputError", f"cannot read {path}: {error}") from error


def _loadJson(text: str, description: str) -> object:
	try:
		return cast(object, json.loads(text))
	except json.JSONDecodeError as error:
		raise _ClientError(
			EXIT_USAGE,
			"InvalidJSON",
			f"{description}: {error.msg} at line {error.lineno}, column {error.colno}",
		) from error


def _parseValue(value: str) -> object:
	expanded, isReference = _readReference(value)
	if isReference:
		return expanded
	try:
		return cast(object, json.loads(expanded))
	except json.JSONDecodeError:
		return expanded


def _parseParams(jsonParams: list[str], assignments: list[str]) -> dict[str, object]:
	params: dict[str, object] = {}
	for index, source in enumerate(jsonParams, start=1):
		expanded, _isReference = _readReference(source)
		value = _loadJson(expanded, f"--json value {index}")
		if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
			raise _ClientError(EXIT_USAGE, "InvalidParams", "--json values must be JSON objects")
		params.update(cast(dict[str, object], value))
	for assignment in assignments:
		if "=" not in assignment:
			raise _ClientError(EXIT_USAGE, "InvalidParams", f"expected key=value, got {assignment!r}")
		key, value = assignment.split("=", 1)
		if not key:
			raise _ClientError(EXIT_USAGE, "InvalidParams", "parameter names cannot be empty")
		params[key] = _parseValue(value)
	return params


def _expandedPath(value: str) -> Path:
	return Path(os.path.expandvars(os.path.expanduser(value)))


def _connectionPaths(connectionPath: str | None) -> tuple[list[Path], bool]:
	explicitPath = connectionPath or os.environ.get(_CONNECTION_ENV)
	if explicitPath:
		return [_expandedPath(explicitPath)], True
	base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
	directory = Path(base) / "NVDACli"
	try:
		paths = list(directory.glob("*.json"))
	except OSError:
		return [], False
	paths.sort(key=_modifiedTime, reverse=True)
	return paths, False


def _discoveryConnectionPaths() -> list[Path]:
	base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
	directory = Path(base) / "NVDACli"
	try:
		paths = list(directory.glob("*.json"))
	except OSError:
		return []
	paths.sort(key=_modifiedTime, reverse=True)
	return paths


def _modifiedTime(path: Path) -> float:
	try:
		return path.stat().st_mtime
	except OSError:
		return 0.0


def _loadConnection(path: Path) -> _Connection:
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except FileNotFoundError as error:
		raise _ClientError(
			EXIT_DISCOVERY,
			"ConnectionNotFound",
			f"connection file not found: {path}",
		) from error
	except (OSError, json.JSONDecodeError) as error:
		raise _ClientError(
			EXIT_DISCOVERY,
			"InvalidConnection",
			f"cannot read connection file {path}: {error}",
		) from error
	if not isinstance(data, dict):
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"connection file is not an object: {path}")
	host = data.get("host")
	port = data.get("port")
	token = data.get("token")
	pid = data.get("pid")
	started = data.get("started")
	protocol = data.get("protocol")
	configPath = data.get("configPath")
	addonVersion = data.get("addonVersion")
	nvdaVersion = data.get("nvdaVersion")
	if host != "127.0.0.1":
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"non-loopback host in {path}")
	if type(port) is not int or not 1 <= port <= 65535:
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"invalid port in {path}")
	if not isinstance(token, str) or not token:
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"invalid token in {path}")
	if type(pid) is not int or pid <= 0:
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"invalid pid in {path}")
	if isinstance(started, bool) or not isinstance(started, str | int | float):
		raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"invalid started value in {path}")
	if protocol != _PROTOCOL_VERSION:
		raise _ClientError(
			EXIT_DISCOVERY,
			"InvalidConnection",
			f"unsupported protocol value in {path}: {protocol!r}",
		)
	for name, value in (
		("configPath", configPath),
		("addonVersion", addonVersion),
		("nvdaVersion", nvdaVersion),
	):
		if value is not None and not isinstance(value, str):
			raise _ClientError(EXIT_DISCOVERY, "InvalidConnection", f"invalid {name} value in {path}")
	return _Connection(
		path,
		host,
		port,
		token,
		pid,
		started,
		protocol,
		cast(str | None, configPath),
		cast(str | None, addonVersion),
		cast(str | None, nvdaVersion),
	)


def _isEndpointLive(connection: _Connection, timeout: float) -> bool:
	try:
		result = _request(
			connection,
			"ping",
			{},
			min(timeout, _DISCOVERY_CONNECT_TIMEOUT),
		)
	except _ClientError:
		return False
	return isinstance(result, dict) and result.get("ready") is True and result.get("pid") == connection.pid


def _findConnections(
	connectionPath: str | None,
	pid: int | None,
	rpcTimeout: float,
	*,
	requireLive: bool,
	ignoreExplicitErrors: bool = False,
	deadline: float | None = None,
) -> list[_Connection]:
	paths, isExplicit = _connectionPaths(connectionPath)
	connections: list[_Connection] = []
	for path in paths:
		try:
			connection = _loadConnection(path)
		except _ClientError:
			if isExplicit and not ignoreExplicitErrors:
				raise
			continue
		if pid is not None and connection.pid != pid:
			continue
		connections.append(connection)
	if not requireLive:
		return connections

	def isLive(connection: _Connection) -> bool:
		probeTimeout = rpcTimeout
		if deadline is not None:
			remaining = deadline - time.monotonic()
			if remaining <= 0:
				return False
			probeTimeout = min(probeTimeout, remaining)
		return _isEndpointLive(connection, probeTimeout)

	if len(connections) <= 1:
		return [connection for connection in connections if isLive(connection)]
	with ThreadPoolExecutor(max_workers=min(32, len(connections))) as executor:
		return [
			connection
			for connection, isEndpointLive in zip(connections, executor.map(isLive, connections))
			if isEndpointLive
		]


def _selectConnection(connectionPath: str | None, pid: int | None, rpcTimeout: float) -> _Connection:
	_isExplicit = bool(connectionPath or os.environ.get(_CONNECTION_ENV))
	connections = _findConnections(
		connectionPath,
		pid,
		rpcTimeout,
		requireLive=not _isExplicit,
		deadline=time.monotonic() + rpcTimeout,
	)
	if not connections:
		detail = f" for pid {pid}" if pid is not None else ""
		raise _ClientError(EXIT_DISCOVERY, "ConnectionNotFound", f"no active NVDACli endpoint found{detail}")
	_requireUnambiguous(connections, _isExplicit, pid)
	return connections[0]


def _requireUnambiguous(connections: list[_Connection], isExplicit: bool, pid: int | None) -> None:
	if len(connections) > 1 and not isExplicit and pid is None:
		raise _ClientError(
			EXIT_DISCOVERY,
			"AmbiguousConnection",
			"multiple active NVDACli endpoints found; select one with --pid or --connection",
			{"connections": [connection.publicData() for connection in connections]},
		)


def _numberParam(params: dict[str, object], name: str, default: float, *, allowZero: bool) -> float:
	value = params.get(name, default)
	if isinstance(value, bool) or not isinstance(value, int | float):
		raise _ClientError(EXIT_USAGE, "InvalidParams", f"{name} must be a number")
	parsed = float(value)
	if not math.isfinite(parsed) or parsed < 0 or (not allowZero and parsed == 0):
		qualifier = "non-negative" if allowZero else "positive"
		raise _ClientError(EXIT_USAGE, "InvalidParams", f"{name} must be a {qualifier} finite number")
	return parsed


def _waitReady(
	connectionPath: str | None,
	pid: int | None,
	rpcTimeout: float,
	params: dict[str, object],
) -> dict[str, object]:
	unknown = params.keys() - {"timeout", "interval"}
	if unknown:
		raise _ClientError(
			EXIT_USAGE,
			"InvalidParams",
			f"unknown wait-ready params: {', '.join(sorted(unknown))}",
		)
	timeout = _numberParam(params, "timeout", _WAIT_TIMEOUT, allowZero=True)
	interval = _numberParam(params, "interval", _WAIT_INTERVAL, allowZero=False)
	deadline = time.monotonic() + timeout
	while True:
		connections = _findConnections(
			connectionPath,
			pid,
			rpcTimeout,
			requireLive=True,
			ignoreExplicitErrors=True,
			deadline=deadline,
		)
		if connections:
			_requireUnambiguous(
				connections,
				bool(connectionPath or os.environ.get(_CONNECTION_ENV)),
				pid,
			)
			return connections[0].publicData()
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			detail = f" for pid {pid}" if pid is not None else ""
			raise _ClientError(EXIT_TRANSPORT, "Timeout", f"NVDACli did not become ready{detail}")
		time.sleep(min(interval, remaining))


def _restartReady(
	connectionPath: str | None,
	pid: int | None,
	rpcTimeout: float,
	params: dict[str, object],
) -> dict[str, object]:
	unknown = params.keys() - {"timeout", "interval", "delayMs", "disableAddons", "debugLogging"}
	if unknown:
		raise _ClientError(
			EXIT_USAGE,
			"InvalidParams",
			f"unknown restart-ready params: {', '.join(sorted(unknown))}",
		)
	timeout = _numberParam(params, "timeout", _WAIT_TIMEOUT, allowZero=False)
	interval = _numberParam(params, "interval", _WAIT_INTERVAL, allowZero=False)
	restartParams = {
		key: value for key, value in params.items() if key in {"delayMs", "disableAddons", "debugLogging"}
	}
	previous = _selectConnection(connectionPath, pid, rpcTimeout)
	restartRequested = time.time()
	restartResult = _request(previous, "nvda.restart", restartParams, rpcTimeout)
	deadline = time.monotonic() + timeout
	previousIdentity = (previous.pid, previous.started, previous.token)
	while True:
		for connectionFile in _discoveryConnectionPaths():
			remaining = deadline - time.monotonic()
			if remaining <= 0:
				break
			try:
				connection = _loadConnection(connectionFile)
			except _ClientError:
				continue
			if (connection.pid, connection.started, connection.token) == previousIdentity:
				continue
			if previous.configPath is not None and connection.configPath != previous.configPath:
				continue
			started = connection.started
			if isinstance(started, (int, float)) and not isinstance(started, bool):
				if started < restartRequested:
					continue
			elif _modifiedTime(connection.path) < restartRequested:
				continue
			remaining = deadline - time.monotonic()
			if remaining <= 0:
				break
			if _isEndpointLive(connection, min(rpcTimeout, remaining)):
				return {
					"previous": previous.publicData(),
					"restart": restartResult,
					"connection": connection.publicData(),
				}
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			raise _ClientError(EXIT_TRANSPORT, "Timeout", "NVDA did not restart with a new NVDACli endpoint")
		time.sleep(min(interval, remaining))


def _request(
	connection: _Connection,
	method: str,
	params: dict[str, object],
	timeout: float,
) -> object:
	requestId = uuid.uuid4().hex
	request = {
		"id": requestId,
		"token": connection.token,
		"method": method,
		"params": params,
		"timeoutMs": max(1, math.ceil(timeout * 1000)),
	}
	try:
		payload = (
			json.dumps(
				request,
				ensure_ascii=False,
				allow_nan=False,
				separators=(",", ":"),
			).encode("utf-8")
			+ b"\n"
		)
	except (TypeError, ValueError) as error:
		raise _ClientError(EXIT_USAGE, "InvalidParams", f"params are not valid JSON: {error}") from error
	requestSent = False
	try:
		with socket.create_connection((connection.host, connection.port), timeout=timeout) as client:
			client.settimeout(timeout)
			client.sendall(payload)
			requestSent = True
			client.settimeout(timeout + _RESPONSE_TIMEOUT_GRACE)
			with client.makefile("rb") as responseFile:
				line = responseFile.readline(_MAX_RESPONSE_BYTES + 1)
	except TimeoutError as error:
		if requestSent:
			raise _ClientError(
				EXIT_TRANSPORT,
				"Timeout",
				"No response arrived after the server deadline; the operation may have completed. "
				"Inspect current state before retrying a state-changing method.",
				{"method": method, "requestSent": True, "stateMayHaveChanged": True},
			) from error
		raise _ClientError(
			EXIT_TRANSPORT,
			"Timeout",
			"Timed out before the request was sent",
			{"method": method, "requestSent": False, "stateMayHaveChanged": False},
		) from error
	except OSError as error:
		raise _ClientError(EXIT_TRANSPORT, "TransportError", str(error)) from error
	if not line:
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "server closed without a response")
	if len(line) > _MAX_RESPONSE_BYTES:
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response exceeds 8 MiB")
	if not line.endswith(b"\n"):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response is not newline terminated")
	try:
		response = json.loads(line)
	except (UnicodeDecodeError, json.JSONDecodeError) as error:
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", f"invalid JSON response: {error}") from error
	if not isinstance(response, dict):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response is not an object")
	ok = response.get("ok")
	if ok is True:
		if response.get("id") != requestId:
			raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response id does not match request id")
		if "result" not in response:
			raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "successful response has no result")
		return cast(object, response["result"])
	if ok is not False:
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response ok field is not a boolean")
	if response.get("id") not in (None, requestId):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "response id does not match request id")
	error = response.get("error")
	if not isinstance(error, dict):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "error response has no error object")
	errorType = error.get("type")
	message = error.get("message")
	if not isinstance(errorType, str) or not isinstance(message, str):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "remote error type or message is invalid")
	tracebackText = error.get("traceback")
	if tracebackText is not None and not isinstance(tracebackText, str):
		raise _ClientError(EXIT_TRANSPORT, "ProtocolError", "remote error traceback is invalid")
	raise _ClientError(EXIT_REMOTE, errorType, message, error.get("details"), tracebackText)


def _writeValue(value: object, outputFormat: str, stream: TextIO) -> None:
	if outputFormat == "raw" and isinstance(value, str):
		text = value
	else:
		indent = 2 if outputFormat == "pretty" else None
		separators = None if outputFormat == "pretty" else (",", ":")
		text = json.dumps(value, ensure_ascii=False, indent=indent, separators=separators)
	stream.write(text)
	if not text.endswith("\n"):
		stream.write("\n")


def _writeError(error: _ClientError, outputFormat: str) -> None:
	if outputFormat == "raw":
		_writeValue(error.message, outputFormat, sys.stderr)
		return
	_writeValue({"ok": False, "error": error.asObject()}, outputFormat, sys.stderr)


def _configureOutputStreams() -> None:
	for stream in (sys.stdout, sys.stderr):
		reconfigure = getattr(stream, "reconfigure", None)
		if reconfigure is None:
			continue
		try:
			reconfigure(encoding="utf-8", errors="backslashreplace")
		except (OSError, ValueError):
			pass


def main(argv: list[str] | None = None) -> int:
	"""Run the NVDACli client and return its process exit code."""
	_configureOutputStreams()
	arguments = _buildParser().parse_args(argv)
	connectionPath = cast(str | None, arguments.connectionPath)
	pid = cast(int | None, arguments.pid)
	rpcTimeout = cast(float, arguments.rpcTimeout)
	outputFormat = cast(str, arguments.outputFormat)
	method = cast(str, arguments.method)
	try:
		params = _parseParams(
			cast(list[str], arguments.jsonParams),
			cast(list[str], arguments.assignments),
		)
		if method == "discover":
			if params:
				raise _ClientError(EXIT_USAGE, "InvalidParams", "discover accepts no params")
			result: object = [
				connection.publicData()
				for connection in _findConnections(
					connectionPath,
					pid,
					rpcTimeout,
					requireLive=True,
					deadline=time.monotonic() + rpcTimeout,
				)
			]
		elif method == "wait-ready":
			result = _waitReady(connectionPath, pid, rpcTimeout, params)
		elif method == "restart-ready":
			result = _restartReady(connectionPath, pid, rpcTimeout, params)
		else:
			connection = _selectConnection(connectionPath, pid, rpcTimeout)
			result = _request(connection, method, params, rpcTimeout)
		_writeValue(result, outputFormat, sys.stdout)
		return EXIT_OK
	except _ClientError as error:
		_writeError(error, outputFormat)
		return error.exitCode
	except BrokenPipeError:
		return EXIT_OK


if __name__ == "__main__":
	raise SystemExit(main())
