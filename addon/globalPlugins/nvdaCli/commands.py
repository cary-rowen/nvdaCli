"""NVDACli command implementation."""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping
from enum import Enum
from typing import Any

import addonHandler
import api
import braille
import brailleInput
import buildVersion
import config
import core
import globalVars
import inputCore
import keyboardHandler
from logHandler import log
import logHandler
import mouseHandler
import queueHandler
import scriptHandler
import speech
import synthDriverHandler
import textInfos
import watchdog
import winUser


DEFAULT_MAIN_THREAD_TIMEOUT = 5.0
MAX_HISTORY_ITEMS = 4000
MAX_HISTORY_BYTES = 32 * 1024 * 1024
MAX_HISTORY_ITEM_BYTES = 1024 * 1024
MAX_HISTORY_PREVIEW_BYTES = 256 * 1024
MAX_HISTORY_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SNAPSHOT_HISTORY_BYTES = 1024 * 1024
MAX_OBJECT_NODES = 10_000
MAX_OBJECT_HANDLES = MAX_OBJECT_NODES
OBJECT_HANDLE_TTL = 600.0
MAX_TEXT_CHARS = 1_000_000
MAX_OBJECT_FIELD_CHARS = 64 * 1024
MAX_OBJECT_TREE_BYTES = 6 * 1024 * 1024
MAX_SNAPSHOT_TREE_BYTES = 4 * 1024 * 1024
MAX_INPUT_TEXT_CHARS = 10_000
MAX_MOUSE_SCROLL_STEPS = 1000
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_SCREEN_CAPTURE_PIXELS = 40_000_000
MAX_SCREEN_CAPTURE_DIMENSION = 20_000
MAX_UNSAFE_CODE_CHARS = 64 * 1024

LOG_LEVEL_CANDIDATES = ("DEBUG_UNREDACTED", "DEBUG", "IO", "DEBUGWARNING", "INFO", "OFF")

_NO_PARAMS = frozenset()
_INPUT_PARAMS = frozenset({"count", "intervalMs", "wait", "timeout"})
_INPUT_NO_COUNT_PARAMS = _INPUT_PARAMS - {"count"}
_HISTORY_FILTER_PARAMS = frozenset({"kinds", "contains"})
_LOG_CAPTURE_PARAMS = frozenset({"level", "categories"})
_OBJECT_FIND_PARAMS = frozenset(
	{
		"ref",
		"query",
		"role",
		"className",
		"appName",
		"caseSensitive",
		"maxResults",
		"maxDepth",
		"maxNodes",
		"maxChildren",
		"timeoutMs",
	},
)
METHOD_PARAMS: dict[str, frozenset[str]] = {
	"addon.disable": frozenset({"name"}),
	"addon.enable": frozenset({"name", "allowIncompatible"}),
	"addon.install": frozenset({"path", "allowIncompatible"}),
	"addon.list": frozenset({"name", "refresh"}),
	"addon.remove": frozenset({"name"}),
	"braille.display.list": _NO_PARAMS,
	"braille.display.set": frozenset({"name", "save"}),
	"braille.get": _NO_PARAMS,
	"capabilities": _NO_PARAMS,
	"clipboard.get": _NO_PARAMS,
	"clipboard.set": frozenset({"text"}),
	"config.get": frozenset({"path"}),
	"config.save": _NO_PARAMS,
	"config.set": frozenset({"path", "value", "save"}),
	"events.configure": frozenset({"include", "exclude"}),
	"history.clear": frozenset({"kinds"}),
	"history.cursor": _NO_PARAMS,
	"history.get": _HISTORY_FILTER_PARAMS | {"since", "limit", "latest", "maxBytes"},
	"history.wait": _HISTORY_FILTER_PARAMS
	| {"since", "timeout", "minimumCount", "quietMs", "allowTimeout", "limit", "maxBytes"},
	"input.gesture": _INPUT_PARAMS | {"name"},
	"input.gesture.resolve": frozenset({"name"}),
	"input.key": _INPUT_PARAMS | {"name"},
	"input.rawKey": _INPUT_PARAMS | {"name"},
	"input.type": _INPUT_PARAMS | {"text"},
	"log.capture.cancel": frozenset({"captureId"}),
	"log.capture.start": _LOG_CAPTURE_PARAMS,
	"log.capture.stop": frozenset({"captureId", "maxBytes"}),
	"log.categories.set": frozenset({"categories", "save"}),
	"log.get": _NO_PARAMS,
	"log.level.set": frozenset({"level", "save"}),
	"log.tail": frozenset({"maxBytes", "lines", "contains"}),
	"mouse.click": _INPUT_NO_COUNT_PARAMS | {"button", "clicks"},
	"mouse.drag": _INPUT_PARAMS | {"fromX", "fromY", "toX", "toY", "button"},
	"mouse.move": _INPUT_PARAMS | {"x", "y"},
	"mouse.scroll": _INPUT_PARAMS | {"steps", "vertical"},
	"nvda.quit": frozenset({"delayMs"}),
	"nvda.restart": frozenset({"delayMs", "disableAddons", "debugLogging"}),
	"object.action": frozenset({"ref", "action", "fallbackClick"}),
	"object.atPoint": frozenset({"x", "y"}),
	"object.find": _OBJECT_FIND_PARAMS,
	"object.focus": frozenset({"ref"}),
	"object.get": frozenset({"ref"}),
	"object.navigate": frozenset({"ref", "relation"}),
	"object.navigator": frozenset({"ref"}),
	"object.text": frozenset({"ref", "maxChars"}),
	"object.tree": frozenset({"ref", "maxDepth", "maxNodes", "maxChildren", "maxBytes", "timeoutMs"}),
	"object.wait": _OBJECT_FIND_PARAMS | {"timeout", "interval"},
	"observe.gesture": _INPUT_PARAMS
	| _HISTORY_FILTER_PARAMS
	| _LOG_CAPTURE_PARAMS
	| {
		"name",
		"idleTimeout",
		"outputTimeout",
		"minimumCount",
		"quietMs",
		"limit",
		"captureLog",
		"logMaxBytes",
	},
	"ping": _NO_PARAMS,
	"screen.capture": frozenset({"region", "ref", "path"}),
	"snapshot": frozenset(
		{
			"root",
			"maxDepth",
			"maxNodes",
			"maxChildren",
			"timeoutMs",
			"maxBytes",
			"historyLimit",
			"historyMaxBytes",
			"since",
		},
	),
	"speech.cancel": _NO_PARAMS,
	"speech.get": _NO_PARAMS,
	"speech.mode.set": frozenset({"mode"}),
	"status": _NO_PARAMS,
	"synth.get": _NO_PARAMS,
	"synth.list": _NO_PARAMS,
	"synth.set": frozenset({"name", "save"}),
	"synth.setting.set": frozenset({"setting", "value", "save"}),
	"unsafe.python": frozenset({"code", "mode"}),
	"wait.idle": frozenset({"timeout"}),
}


class CommandError(RuntimeError):
	"""An invalid or unavailable command."""

	isExpected = True

	def __init__(self, message: str, details: Any = None) -> None:
		super().__init__(message)
		self.details = details


class CommandTimeout(CommandError):
	"""A command exceeded its deadline."""


def _number(
	params: Mapping[str, Any],
	name: str,
	default: int | float,
	*,
	minimum: int | float,
	maximum: int | float,
) -> int | float:
	value = params.get(name, default)
	if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
		raise CommandError(f"{name} must be a finite number")
	if value < minimum or value > maximum:
		raise CommandError(f"{name} must be between {minimum} and {maximum}")
	return value


def _integer(
	params: Mapping[str, Any],
	name: str,
	default: int,
	*,
	minimum: int,
	maximum: int,
) -> int:
	value = params.get(name, default)
	if isinstance(value, bool) or not isinstance(value, int):
		raise CommandError(f"{name} must be an integer")
	if value < minimum or value > maximum:
		raise CommandError(f"{name} must be between {minimum} and {maximum}")
	return value


def _boolean(params: Mapping[str, Any], name: str, default: bool = False) -> bool:
	value = params.get(name, default)
	if not isinstance(value, bool):
		raise CommandError(f"{name} must be a boolean")
	return value


def _string(
	params: Mapping[str, Any],
	name: str,
	default: str | None = None,
	*,
	allowEmpty: bool = False,
) -> str:
	value = params.get(name, default)
	if not isinstance(value, str) or (not allowEmpty and not value):
		raise CommandError(f"{name} must be a{'' if allowEmpty else ' non-empty'} string")
	return value


def _jsonSafe(value: Any, depth: int = 0) -> Any:
	if depth > 8:
		return repr(value)[:1000]
	if value is None or isinstance(value, (bool, int, str)):
		return value
	if isinstance(value, float):
		return value if math.isfinite(value) else repr(value)
	if isinstance(value, Enum):
		return {"name": value.name, "value": value.value}
	if isinstance(value, Path):
		return str(value)
	if isinstance(value, Mapping):
		return {str(key): _jsonSafe(item, depth + 1) for key, item in value.items()}
	if isinstance(value, (list, tuple, set, frozenset, deque)):
		return [_jsonSafe(item, depth + 1) for item in value]
	return {
		"type": f"{type(value).__module__}.{type(value).__qualname__}",
		"repr": repr(value)[:1000],
	}


def _limitJsonStrings(
	value: Any,
	truncated: dict[str, int],
	path: str = "",
	maximum: int = MAX_OBJECT_FIELD_CHARS,
) -> Any:
	if isinstance(value, str):
		if len(value) <= maximum:
			return value
		truncated[path or "value"] = len(value)
		return value[:maximum]
	if isinstance(value, Mapping):
		return {
			key: _limitJsonStrings(item, truncated, f"{path}.{key}" if path else str(key), maximum)
			for key, item in value.items()
		}
	if isinstance(value, list):
		return [
			_limitJsonStrings(item, truncated, f"{path}[{index}]", maximum)
			for index, item in enumerate(value)
		]
	return value


def _speechSequence(sequence: Iterable[Any]) -> list[Any]:
	result: list[Any] = []
	for item in sequence:
		if isinstance(item, str):
			result.append(item)
			continue
		try:
			attributes = vars(item)
		except TypeError:
			attributes = {}
		result.append(
			{
				"command": type(item).__name__,
				"attributes": _jsonSafe(attributes),
			},
		)
	return result


class HistoryStore:
	"""A bounded, thread-safe stream of observed NVDA output and events."""

	def __init__(self, maximum: int = MAX_HISTORY_ITEMS, maximumBytes: int = MAX_HISTORY_BYTES) -> None:
		self._items: deque[dict[str, Any]] = deque()
		self._maximum = maximum
		self._maximumBytes = maximumBytes
		self._totalBytes = 0
		self._condition = threading.Condition()
		self._nextSequence = 1

	@property
	def cursor(self) -> int:
		with self._condition:
			return self._nextSequence - 1

	def append(self, kind: str, data: Any) -> dict[str, Any]:
		with self._condition:
			safeData = _jsonSafe(data)
			encodedData = json.dumps(safeData, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
			if len(encodedData) > MAX_HISTORY_ITEM_BYTES:
				safeData = {
					"nvdacliTruncated": True,
					"originalBytes": len(encodedData),
					"preview": encodedData[:MAX_HISTORY_PREVIEW_BYTES].decode("utf-8", errors="replace"),
				}
			item = {
				"seq": self._nextSequence,
				"time": time.time(),
				"kind": kind,
				"data": safeData,
				"_monotonic": time.monotonic(),
			}
			item["_encodedSize"] = len(
				json.dumps(
					self._publicItem(item),
					ensure_ascii=False,
					separators=(",", ":"),
				).encode("utf-8"),
			)
			self._nextSequence += 1
			while self._items and (
				len(self._items) >= self._maximum
				or self._totalBytes + item["_encodedSize"] > self._maximumBytes
			):
				removed = self._items.popleft()
				self._totalBytes -= removed["_encodedSize"]
			self._items.append(item)
			self._totalBytes += item["_encodedSize"]
			self._condition.notify_all()
			return self._publicItem(item)

	def get(
		self,
		*,
		since: int = 0,
		kinds: set[str] | None = None,
		contains: str | None = None,
		limit: int = 200,
		latest: bool = False,
		maximumBytes: int = MAX_HISTORY_RESPONSE_BYTES,
	) -> dict[str, Any]:
		with self._condition:
			matching = self._matching(since, kinds, contains)
			return self._result(matching, since, limit, latest, maximumBytes)

	def wait(
		self,
		*,
		since: int,
		kinds: set[str] | None,
		timeout: float,
		minimumCount: int,
		quietSeconds: float,
		allowTimeout: bool,
		limit: int,
		maximumBytes: int = MAX_HISTORY_RESPONSE_BYTES,
		cancel: Callable[[], None] | None = None,
		contains: str | None = None,
	) -> dict[str, Any]:
		deadline = time.monotonic() + timeout
		with self._condition:
			while True:
				if cancel is not None:
					cancel()
				now = time.monotonic()
				matching = self._matching(since, kinds, contains)
				if len(matching) >= minimumCount:
					if not matching or now - matching[-1]["_monotonic"] >= quietSeconds:
						return self._result(
							matching,
							since,
							limit,
							False,
							maximumBytes,
							timedOut=False,
						)
				remaining = deadline - now
				if remaining <= 0:
					if allowTimeout:
						return self._result(
							matching,
							since,
							limit,
							False,
							maximumBytes,
							timedOut=True,
						)
					raise CommandTimeout("Timed out waiting for history entries")
				waitFor = remaining
				if matching and quietSeconds:
					waitFor = min(waitFor, max(0.01, quietSeconds - (now - matching[-1]["_monotonic"])))
				if cancel is not None:
					waitFor = min(waitFor, 0.05)
				self._condition.wait(waitFor)

	def wake(self) -> None:
		with self._condition:
			self._condition.notify_all()

	def clear(self, kinds: set[str] | None = None) -> int:
		with self._condition:
			before = len(self._items)
			if kinds is None:
				self._items.clear()
			else:
				self._items = deque(
					(item for item in self._items if item["kind"] not in kinds),
				)
			self._totalBytes = sum(item["_encodedSize"] for item in self._items)
			removed = before - len(self._items)
			self._condition.notify_all()
			return removed

	def _matching(
		self,
		since: int,
		kinds: set[str] | None,
		contains: str | None = None,
	) -> list[dict[str, Any]]:
		return [
			item
			for item in self._items
			if item["seq"] > since
			and (kinds is None or item["kind"] in kinds)
			and (contains is None or self._contains(item, contains))
		]

	def _contains(self, item: dict[str, Any], contains: str) -> bool:
		cached = item.get("_containsCache")
		if cached is not None and cached[0] == contains:
			return bool(cached[1])
		matched = contains in json.dumps(
			self._publicItem(item),
			ensure_ascii=False,
			separators=(",", ":"),
		)
		item["_containsCache"] = (contains, matched)
		return matched

	def _retentionMetadata(self, since: int) -> dict[str, Any]:
		oldestSequence = self._items[0]["seq"] if self._items else self._nextSequence
		return {
			"oldestSequence": oldestSequence,
			"historyLost": since < oldestSequence - 1,
			"retainedItems": len(self._items),
			"retainedBytes": self._totalBytes,
		}

	def _result(
		self,
		matching: list[dict[str, Any]],
		since: int,
		limit: int,
		latest: bool,
		maximumBytes: int,
		**extra: Any,
	) -> dict[str, Any]:
		candidates = matching[-limit:] if latest else matching[:limit]
		selected: list[dict[str, Any]] = []
		selectedBytes = 0
		iterator = reversed(candidates) if latest else iter(candidates)
		for item in iterator:
			itemBytes = item["_encodedSize"]
			if selectedBytes + itemBytes > maximumBytes:
				break
			selected.append(item)
			selectedBytes += itemBytes
		if latest:
			selected.reverse()
		return {
			"cursor": self._nextSequence - 1,
			**self._retentionMetadata(since),
			"nextCursor": selected[-1]["seq"] if selected else since,
			"items": [self._publicItem(item) for item in selected],
			"returnedBytes": selectedBytes,
			"maxBytes": maximumBytes,
			"nextItemBytes": (
				candidates[len(selected)]["_encodedSize"]
				if not latest and len(selected) < len(candidates)
				else None
			),
			"truncated": len(matching) > len(selected),
			**extra,
		}

	@staticmethod
	def _publicItem(item: Mapping[str, Any]) -> dict[str, Any]:
		return {key: value for key, value in item.items() if not key.startswith("_")}


class MainThreadExecutor:
	"""Run a short call on NVDA's core thread with cancel-before-start semantics."""

	def call(
		self,
		function: Callable[[], Any],
		timeout: float = DEFAULT_MAIN_THREAD_TIMEOUT,
		cancel: Callable[[], None] | None = None,
	) -> Any:
		if core.isMainThread():
			return function()
		completed = threading.Event()
		lock = threading.Lock()
		state: dict[str, Any] = {"started": False, "cancelled": False}

		def run() -> None:
			with lock:
				if state["cancelled"]:
					completed.set()
					return
				state["started"] = True
			try:
				state["result"] = function()
			except BaseException as error:
				state["error"] = error
			finally:
				completed.set()

		queueHandler.queueFunction(queueHandler.eventQueue, run, _immediate=True)
		deadline = time.monotonic() + timeout
		while not completed.is_set():
			remaining = deadline - time.monotonic()
			if remaining <= 0:
				break
			if completed.wait(min(0.05, remaining)):
				break
			if cancel is not None:
				try:
					cancel()
				except BaseException:
					with lock:
						if not state["started"]:
							state["cancelled"] = True
					raise
		if not completed.is_set():
			with lock:
				started = state["started"]
				if not started:
					state["cancelled"] = True
			raise CommandTimeout(
				"Timed out waiting for NVDA's main thread",
				{"started": started, "mayStillComplete": started},
			)
		if "error" in state:
			raise state["error"]
		return state.get("result")


class ObjectHandles:
	"""Short-lived handles for NVDAObject instances."""

	def __init__(self) -> None:
		self._objects: OrderedDict[str, tuple[Any, float]] = OrderedDict()
		self._byIdentity: dict[int, str] = {}
		self._nextHandle = 1

	def getHandle(self, obj: Any) -> str | None:
		if obj is None:
			return None
		self._expire()
		identity = id(obj)
		handle = self._byIdentity.get(identity)
		if handle is not None:
			stored = self._objects.get(handle)
			if stored is not None and stored[0] is obj:
				self._objects[handle] = (obj, time.monotonic())
				self._objects.move_to_end(handle)
				return handle
		handle = f"o{self._nextHandle}"
		self._nextHandle += 1
		self._objects[handle] = (obj, time.monotonic())
		self._byIdentity[identity] = handle
		while len(self._objects) > MAX_OBJECT_HANDLES:
			self._removeOldest()
		return handle

	def resolve(self, handle: str) -> Any:
		self._expire()
		try:
			obj, _lastAccess = self._objects[handle]
		except KeyError as error:
			raise CommandError(f"Unknown or expired object handle: {handle}") from error
		self._objects[handle] = (obj, time.monotonic())
		self._objects.move_to_end(handle)
		return obj

	def clear(self) -> None:
		self._objects.clear()
		self._byIdentity.clear()

	def _expire(self) -> None:
		deadline = time.monotonic() - OBJECT_HANDLE_TTL
		while self._objects and next(iter(self._objects.values()))[1] < deadline:
			self._removeOldest()

	def _removeOldest(self) -> None:
		_handle, (obj, _lastAccess) = self._objects.popitem(last=False)
		self._byIdentity.pop(id(obj), None)


class Commands:
	"""Expose NVDA state and automation primitives to the local bridge."""

	def __init__(self, addonVersion: str) -> None:
		self.addonVersion = addonVersion
		self.started = time.time()
		self.history = HistoryStore()
		self._main = MainThreadExecutor()
		self._handles = ObjectHandles()
		self._excludedEvents = {"mouseMove"}
		self._includedEvents: set[str] | None = set()
		self._logCapture: dict[str, Any] | None = None
		self._stateCondition = threading.Condition()
		self._operationContext = threading.local()
		self._generation = 0
		self._lastCancellationReason = ""
		self._terminated = False
		self._isNowLocked = self._querySessionLocked()
		self._isSecureDesktop = self._querySecureDesktop()
		self._handlers: dict[str, Callable[[Mapping[str, Any]], Any]] = {
			"addon.disable": self._addonDisable,
			"addon.enable": self._addonEnable,
			"addon.install": self._addonInstall,
			"addon.list": self._addonList,
			"addon.remove": self._addonRemove,
			"braille.display.list": self._brailleDisplayList,
			"braille.display.set": self._brailleDisplaySet,
			"braille.get": self._brailleGet,
			"capabilities": self._capabilities,
			"clipboard.get": self._clipboardGet,
			"clipboard.set": self._clipboardSet,
			"config.get": self._configGet,
			"config.save": self._configSave,
			"config.set": self._configSet,
			"events.configure": self._eventsConfigure,
			"history.clear": self._historyClear,
			"history.cursor": self._historyCursor,
			"history.get": self._historyGet,
			"history.wait": self._historyWait,
			"input.gesture": self._inputGesture,
			"input.gesture.resolve": self._inputGestureResolve,
			"input.key": self._inputGesture,
			"input.rawKey": self._inputRawKey,
			"input.type": self._inputType,
			"log.capture.cancel": self._logCaptureCancel,
			"log.capture.start": self._logCaptureStart,
			"log.capture.stop": self._logCaptureStop,
			"log.categories.set": self._logCategoriesSet,
			"log.get": self._logGet,
			"log.level.set": self._logLevelSet,
			"log.tail": self._logTail,
			"mouse.click": self._mouseClick,
			"mouse.drag": self._mouseDrag,
			"mouse.move": self._mouseMove,
			"mouse.scroll": self._mouseScroll,
			"nvda.quit": self._nvdaQuit,
			"nvda.restart": self._nvdaRestart,
			"object.action": self._objectAction,
			"object.atPoint": self._objectAtPoint,
			"object.find": self._objectFind,
			"object.focus": self._objectFocus,
			"object.get": self._objectGet,
			"object.navigate": self._objectNavigate,
			"object.navigator": self._objectNavigator,
			"object.text": self._objectText,
			"object.tree": self._objectTree,
			"object.wait": self._objectWait,
			"observe.gesture": self._observeGesture,
			"ping": self._ping,
			"screen.capture": self._screenCapture,
			"snapshot": self._snapshot,
			"speech.cancel": self._speechCancel,
			"speech.get": self._speechGet,
			"speech.mode.set": self._speechModeSet,
			"status": self._status,
			"synth.get": self._synthGet,
			"synth.list": self._synthList,
			"synth.set": self._synthSet,
			"synth.setting.set": self._synthSettingSet,
			"unsafe.python": self._unsafePython,
			"wait.idle": self._waitIdleCommand,
		}
		if self._handlers.keys() != METHOD_PARAMS.keys():
			raise RuntimeError("NVDACli method parameter schema does not match its handlers")
		self._backgroundMethods = {
			"capabilities",
			"history.clear",
			"history.cursor",
			"history.get",
			"history.wait",
			"input.gesture",
			"input.key",
			"input.rawKey",
			"input.type",
			"log.capture.stop",
			"log.tail",
			"mouse.click",
			"mouse.drag",
			"mouse.move",
			"mouse.scroll",
			"object.wait",
			"observe.gesture",
			"ping",
			"wait.idle",
		}
		self._mainTimeouts = {"addon.install": 120.0, "screen.capture": 15.0}

	@property
	def methods(self) -> list[str]:
		return sorted(self._handlers)

	def dispatch(
		self,
		method: str,
		params: Mapping[str, Any],
		cancel: Callable[[], None] | None = None,
	) -> Any:
		try:
			handler = self._handlers[method]
		except KeyError as error:
			raise CommandError(f"Unknown method: {method}", {"methods": self.methods}) from error
		allowed = METHOD_PARAMS[method]
		unknown = sorted(set(params) - allowed)
		if unknown:
			raise CommandError(
				f"Unknown parameters for {method}",
				{"method": method, "unknown": unknown, "allowed": sorted(allowed)},
			)
		if method == "screen.capture" and "region" in params and "ref" in params:
			raise CommandError("screen.capture accepts either region or ref, not both")
		if method == "observe.gesture" and not params.get("captureLog", False):
			unusedLogParams = sorted(set(params) & {"level", "categories", "logMaxBytes"})
			if unusedLogParams:
				raise CommandError(
					"Log parameters require captureLog=true",
					{"parameters": unusedLogParams},
				)
		if cancel is not None:
			cancel()
		generation = self._beginOperation()
		if method in self._backgroundMethods:
			return self._runOperation(handler, params, generation, cancel)
		timeout = float(self._mainTimeouts.get(method, DEFAULT_MAIN_THREAD_TIMEOUT))
		return self._main.call(
			lambda: self._runOperation(handler, params, generation, cancel),
			timeout,
			cancel=lambda: self._checkOperation(generation, cancel),
		)

	@property
	def isRestricted(self) -> bool:
		with self._stateCondition:
			return self._isRestrictedLocked()

	def updateSecurityState(
		self,
		*,
		isNowLocked: bool | None = None,
		isSecureDesktop: bool | None = None,
	) -> bool:
		with self._stateCondition:
			wasRestricted = self._isRestrictedLocked()
			if isNowLocked is not None:
				self._isNowLocked = bool(isNowLocked)
			if isSecureDesktop is not None:
				self._isSecureDesktop = bool(isSecureDesktop)
			restricted = self._isRestrictedLocked()
			enteredRestrictedState = restricted and not wasRestricted
			if enteredRestrictedState:
				self._invalidateOperationsLocked("NVDA entered a secure or locked desktop")
		if enteredRestrictedState:
			self.history.wake()
			self.clearSensitiveState()
		return restricted

	def shutdown(self) -> None:
		with self._stateCondition:
			if self._terminated:
				return
			self._terminated = True
			self._invalidateOperationsLocked("NVDACli is shutting down")
		self.history.wake()
		self.clearSensitiveState()

	def clearSensitiveState(self) -> None:
		self.history.clear()
		self._includedEvents = set()
		self._excludedEvents = {"mouseMove"}

		def clearMainThreadState() -> None:
			try:
				self._cancelActiveLogCapture()
			except Exception:
				log.exception("Failed to restore logging while clearing NVDACli state")
			self._handles.clear()

		if core.isMainThread():
			clearMainThreadState()
		else:
			try:
				self._main.call(clearMainThreadState)
			except Exception:
				log.exception("Failed to clear NVDACli main-thread state")

	def recordLifecycle(self, event: str, data: Mapping[str, Any] | None = None) -> None:
		self._recordHistory("lifecycle", {"event": event, **(data or {})})

	def _recordHistory(self, kind: str, data: Any) -> None:
		with self._stateCondition:
			if self._terminated or self._isRestrictedLocked():
				return
		self.history.append(kind, data)
		with self._stateCondition:
			mustClear = self._terminated or self._isRestrictedLocked()
		if mustClear:
			self.history.clear()

	def _isRestrictedLocked(self) -> bool:
		return bool(globalVars.appArgs.secure or self._isNowLocked or self._isSecureDesktop)

	def _invalidateOperationsLocked(self, reason: str) -> None:
		self._generation += 1
		self._lastCancellationReason = reason
		self._stateCondition.notify_all()

	def _beginOperation(self) -> int:
		with self._stateCondition:
			if self._terminated:
				raise CommandError("NVDACli is shutting down")
			if self._isRestrictedLocked():
				raise CommandError("NVDA is on a secure or locked desktop; this method is unavailable")
			return self._generation

	def _checkOperation(
		self,
		generation: int,
		cancel: Callable[[], None] | None = None,
	) -> None:
		if cancel is None:
			cancel = getattr(self._operationContext, "cancel", None)
		if cancel is not None:
			cancel()
		with self._stateCondition:
			if self._terminated:
				raise CommandError("Command canceled because NVDACli is shutting down")
			if generation != self._generation:
				raise CommandError(f"Command canceled because {self._lastCancellationReason}")
			if self._isRestrictedLocked():
				raise CommandError("Command canceled because NVDA is on a secure or locked desktop")

	def _operationIsCurrent(self, generation: int) -> bool:
		with self._stateCondition:
			return not self._terminated and generation == self._generation and not self._isRestrictedLocked()

	def _runOperation(
		self,
		handler: Callable[[Mapping[str, Any]], Any],
		params: Mapping[str, Any],
		generation: int,
		cancel: Callable[[], None] | None = None,
	) -> Any:
		previousGeneration = getattr(self._operationContext, "generation", None)
		previousCancel = getattr(self._operationContext, "cancel", None)
		self._operationContext.generation = generation
		self._operationContext.cancel = cancel
		try:
			self._checkOperation(generation)
			result = handler(params)
			self._checkOperation(generation)
			return result
		finally:
			if previousGeneration is None:
				del self._operationContext.generation
			else:
				self._operationContext.generation = previousGeneration
			if previousCancel is None:
				del self._operationContext.cancel
			else:
				self._operationContext.cancel = previousCancel

	def _operationGeneration(self) -> int:
		generation = getattr(self._operationContext, "generation", None)
		if generation is None:
			generation = self._beginOperation()
		self._checkOperation(generation)
		return generation

	def _remaining(self, deadline: float, generation: int, message: str) -> float:
		self._checkOperation(generation)
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			raise CommandTimeout(message)
		return remaining

	def _waitCancelable(self, seconds: float, generation: int) -> None:
		deadline = time.monotonic() + seconds
		cancel = getattr(self._operationContext, "cancel", None)
		with self._stateCondition:
			while True:
				self._checkOperation(generation)
				remaining = deadline - time.monotonic()
				if remaining <= 0:
					return
				self._stateCondition.wait(min(remaining, 0.05) if cancel is not None else remaining)

	def _callMain(
		self,
		function: Callable[[], Any],
		*,
		timeout: float = DEFAULT_MAIN_THREAD_TIMEOUT,
		deadline: float | None = None,
		timeoutMessage: str = "Timed out waiting for NVDA's main thread",
	) -> Any:
		generation = self._operationGeneration()
		cancel = getattr(self._operationContext, "cancel", None)
		if deadline is not None:
			timeout = min(timeout, self._remaining(deadline, generation, timeoutMessage))

		def run() -> Any:
			self._checkOperation(generation, cancel)
			if deadline is not None:
				self._remaining(deadline, generation, timeoutMessage)
			result = function()
			self._checkOperation(generation, cancel)
			if deadline is not None:
				self._remaining(deadline, generation, timeoutMessage)
			return result

		return self._main.call(run, timeout, cancel=lambda: self._checkOperation(generation, cancel))

	def shouldRecordEvent(self, eventName: str) -> bool:
		return eventName not in self._excludedEvents and (
			self._includedEvents is None or eventName in self._includedEvents
		)

	def recordEvent(self, eventName: str, obj: Any, kwargs: Mapping[str, Any]) -> None:
		if not self.shouldRecordEvent(eventName) or self.isRestricted:
			return
		self._recordHistory(
			"event",
			{
				"name": eventName,
				"object": self._serializeEventObject(obj),
				"arguments": _jsonSafe(kwargs),
			},
		)

	def recordSpeechAttempt(self, speechSequence: Iterable[Any], **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory(
			"speech.attempt",
			{"sequence": _speechSequence(speechSequence), **_jsonSafe(kwargs)},
		)

	def recordSpeechQueued(self, speechSequence: Iterable[Any], **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory(
			"speech.queued",
			{"sequence": _speechSequence(speechSequence), **_jsonSafe(kwargs)},
		)

	def recordSpeechCanceled(self, **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory("speech.canceled", kwargs)

	def recordSpeechPaused(self, **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory("speech.paused", kwargs)

	def recordSynthSpeak(self, speechSequence: Iterable[Any], **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory(
			"synth.speak",
			{"sequence": _speechSequence(speechSequence), **_jsonSafe(kwargs)},
		)

	def recordSynthDone(self, **kwargs: Any) -> None:
		if self.isRestricted:
			return
		synth = kwargs.get("synth")
		self._recordHistory(
			"synth.done",
			{
				"synth": getattr(synth, "name", None),
				**{key: value for key, value in kwargs.items() if key != "synth"},
			},
		)

	def recordBraille(self, cells: Iterable[int], rawText: str = "", **kwargs: Any) -> None:
		if self.isRestricted:
			return
		self._recordHistory(
			"braille",
			{"cells": list(cells), "text": rawText, **_jsonSafe(kwargs)},
		)

	def recordBeep(self, **kwargs: Any) -> bool:
		if not self.isRestricted:
			self._recordHistory("beep", kwargs)
		return True

	def recordWave(self, **kwargs: Any) -> bool:
		if not self.isRestricted:
			self._recordHistory("wave", kwargs)
		return True

	def _ping(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		return {
			"ready": True,
			"restricted": self.isRestricted,
			"addonVersion": self.addonVersion,
			"nvdaVersion": buildVersion.version,
			"pid": os.getpid(),
			"uptime": time.time() - self.started,
			"historyCursor": self.history.cursor,
		}

	def _capabilities(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		return {
			"methods": self.methods,
			"parameters": {method: sorted(names) for method, names in METHOD_PARAMS.items()},
			"transport": "loopback TCP, authenticated newline-delimited JSON",
			"historyKinds": [
				"beep",
				"braille",
				"event",
				"lifecycle",
				"speech.attempt",
				"speech.canceled",
				"speech.paused",
				"speech.queued",
				"synth.done",
				"synth.speak",
				"wave",
			],
			"limits": {
				"responseBytes": MAX_RESPONSE_BYTES,
				"historyItems": MAX_HISTORY_ITEMS,
				"historyBytes": MAX_HISTORY_BYTES,
				"historyItemBytes": MAX_HISTORY_ITEM_BYTES,
				"historyResponseBytes": MAX_HISTORY_RESPONSE_BYTES,
				"objectHandles": MAX_OBJECT_HANDLES,
				"objectHandleTtlSeconds": OBJECT_HANDLE_TTL,
				"objectNodes": MAX_OBJECT_NODES,
				"objectTreeBytes": MAX_OBJECT_TREE_BYTES,
				"inputTextChars": MAX_INPUT_TEXT_CHARS,
				"logFragmentBytes": MAX_LOG_BYTES,
				"mouseScrollSteps": MAX_MOUSE_SCROLL_STEPS,
				"screenCapturePixels": MAX_SCREEN_CAPTURE_PIXELS,
				"textChars": MAX_TEXT_CHARS,
			},
			"unsafePython": "Arbitrary local code execution; use only when no dedicated method exists",
		}

	def _status(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		speechState = speech.getState()
		return {
			"nvda": {
				"version": buildVersion.version,
				"versionDetailed": buildVersion.version_detailed,
				"pid": os.getpid(),
				"configPath": str(globalVars.appArgs.configPath),
				"secure": bool(globalVars.appArgs.secure),
				"disableAddons": bool(globalVars.appArgs.disableAddons),
			},
			"addon": {"name": "nvdaCli", "version": self.addonVersion},
			"speech": {
				"mode": speechState.speechMode.name,
				"paused": bool(speechState.isPaused),
				"synth": self._synthStatus(),
			},
			"braille": self._brailleStatus(),
			"objects": {
				"focus": self._serializeObject(api.getFocusObject()),
				"foreground": self._serializeObject(api.getForegroundObject()),
				"navigator": self._serializeObject(api.getNavigatorObject()),
				"mouse": self._serializeObject(api.getMouseObject()),
			},
			"log": self._logInfo(),
			"events": self._eventConfiguration(),
			"historyCursor": self.history.cursor,
		}

	def _snapshot(self, params: Mapping[str, Any]) -> dict[str, Any]:
		treeMaxBytes = _integer(
			params,
			"maxBytes",
			2 * 1024 * 1024,
			minimum=4096,
			maximum=MAX_SNAPSHOT_TREE_BYTES,
		)
		historyMaxBytes = _integer(
			params,
			"historyMaxBytes",
			MAX_SNAPSHOT_HISTORY_BYTES,
			minimum=4096,
			maximum=MAX_HISTORY_RESPONSE_BYTES,
		)
		treeParams = {
			"ref": params.get("root", "foreground"),
			"maxDepth": params.get("maxDepth", 4),
			"maxNodes": params.get("maxNodes", 250),
			"maxChildren": params.get("maxChildren", 50),
			"timeoutMs": params.get("timeoutMs", 1500),
			"maxBytes": treeMaxBytes,
		}
		historyLimit = _integer(params, "historyLimit", 200, minimum=1, maximum=2000)
		if "since" in params:
			history = self.history.get(
				since=_integer(params, "since", 0, minimum=0, maximum=2**63 - 1),
				limit=historyLimit,
				maximumBytes=historyMaxBytes,
			)
		else:
			history = self.history.get(
				limit=historyLimit,
				latest=True,
				maximumBytes=historyMaxBytes,
			)
		return {
			"status": self._status({}),
			"tree": self._objectTree(treeParams),
			"history": history,
		}

	def _resolveObject(self, ref: Any = "focus") -> Any:
		if ref is None:
			ref = "focus"
		if isinstance(ref, Mapping):
			ref = ref.get("handle", ref.get("ref"))
		if not isinstance(ref, str) or not ref:
			raise CommandError("Object ref must be a named object or object handle")
		known: dict[str, Callable[[], Any]] = {
			"caret": api.getCaretObject,
			"desktop": api.getDesktopObject,
			"focus": api.getFocusObject,
			"foreground": api.getForegroundObject,
			"mouse": api.getMouseObject,
			"navigator": api.getNavigatorObject,
		}
		if ref in known:
			return known[ref]()
		return self._handles.resolve(ref)

	@staticmethod
	def _safeAttribute(obj: Any, name: str, errors: dict[str, str] | None = None) -> Any:
		try:
			return getattr(obj, name)
		except Exception as error:
			if errors is not None:
				errors[name] = f"{type(error).__name__}: {error}"
			return None

	def _serializeEventObject(self, obj: Any) -> dict[str, Any] | None:
		if obj is None:
			return None
		role = self._safeAttribute(obj, "role")
		appModule = self._safeAttribute(obj, "appModule")
		data = {
			"handle": self._handles.getHandle(obj),
			"name": self._safeAttribute(obj, "name"),
			"role": self._enumValue(role),
			"value": self._safeAttribute(obj, "value"),
			"className": self._safeAttribute(obj, "windowClassName"),
			"appName": self._safeAttribute(appModule, "appName") if appModule else None,
			"appPath": self._safeAttribute(appModule, "appPath") if appModule else None,
		}
		truncated: dict[str, int] = {}
		data = _limitJsonStrings(_jsonSafe(data), truncated)
		if truncated:
			data["truncatedFields"] = truncated
		return data

	def _serializeObject(self, obj: Any, *, detail: bool = False) -> dict[str, Any] | None:
		if obj is None:
			return None
		errors: dict[str, str] = {}
		role = self._safeAttribute(obj, "role", errors)
		states = self._safeAttribute(obj, "states", errors) or []
		location = self._location(self._safeAttribute(obj, "location", errors))
		appModule = self._safeAttribute(obj, "appModule", errors)
		data: dict[str, Any] = {
			"handle": self._handles.getHandle(obj),
			"class": f"{type(obj).__module__}.{type(obj).__qualname__}",
			"name": self._safeAttribute(obj, "name", errors),
			"role": self._enumValue(role),
			"value": self._safeAttribute(obj, "value", errors),
			"description": self._safeAttribute(obj, "description", errors),
			"states": [self._enumValue(state) for state in states],
			"location": location,
			"keyboardShortcut": self._safeAttribute(obj, "keyboardShortcut", errors),
			"processId": self._safeAttribute(obj, "processID", errors),
			"windowHandle": self._safeAttribute(obj, "windowHandle", errors),
			"windowClassName": self._safeAttribute(obj, "windowClassName", errors),
			"windowControlId": self._safeAttribute(obj, "windowControlID", errors),
			"appName": self._safeAttribute(appModule, "appName", errors) if appModule else None,
			"appPath": self._safeAttribute(appModule, "appPath", errors) if appModule else None,
		}
		if detail:
			data["positionInfo"] = _jsonSafe(self._safeAttribute(obj, "positionInfo", errors))
			data["presentationType"] = self._enumValue(
				self._safeAttribute(obj, "presentationType", errors),
			)
			data["relations"] = {
				name: self._handles.getHandle(self._safeAttribute(obj, name, errors))
				for name in ("parent", "container", "firstChild", "lastChild", "next", "previous")
			}
			data["actions"] = self._actions(obj, errors)
			for name in (
				"UIAAutomationId",
				"UIAClassName",
				"UIAFrameworkId",
				"UIAProviderDescription",
				"UIARuntimeId",
				"IA2Attributes",
			):
				try:
					value = getattr(obj, name)
				except AttributeError:
					continue
				except Exception as error:
					errors[name] = f"{type(error).__name__}: {error}"
				else:
					data[name] = _jsonSafe(value)
		if errors:
			data["errors"] = errors
		truncated: dict[str, int] = {}
		data = _limitJsonStrings(_jsonSafe(data), truncated)
		if truncated:
			data["truncatedFields"] = truncated
		return data

	@staticmethod
	def _enumValue(value: Any) -> Any:
		if isinstance(value, Enum):
			result: dict[str, Any] = {"name": value.name, "value": value.value}
			try:
				result["display"] = value.displayString
			except Exception:
				pass
			return result
		return _jsonSafe(value)

	@staticmethod
	def _location(location: Any) -> dict[str, int] | None:
		if location is None:
			return None
		try:
			left = int(location.left)
			top = int(location.top)
			width = int(location.width)
			height = int(location.height)
		except (AttributeError, TypeError, ValueError):
			try:
				left, top, width, height = (int(value) for value in location)
			except (TypeError, ValueError):
				return None
		return {"left": left, "top": top, "width": width, "height": height}

	def _actions(self, obj: Any, errors: dict[str, str] | None = None) -> list[dict[str, Any]]:
		try:
			count = int(obj.actionCount)
		except Exception as error:
			if errors is not None:
				errors["actions"] = f"{type(error).__name__}: {error}"
			return []
		result = []
		for index in range(min(count, 100)):
			try:
				name = obj.getActionName(index)
			except Exception:
				name = None
			if isinstance(name, str) and len(name) > 4096:
				name = name[:4096]
			result.append({"index": index, "name": name})
		return result

	def _objectGet(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		return self._serializeObject(self._resolveObject(params.get("ref", "focus")), detail=True)

	def _objectAtPoint(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		for name in ("x", "y"):
			if name not in params:
				raise CommandError(f"{name} is required")
		x = _integer(params, "x", 0, minimum=-100_000, maximum=100_000)
		y = _integer(params, "y", 0, minimum=-100_000, maximum=100_000)
		obj = api.getDesktopObject().objectFromPoint(x, y)
		return self._serializeObject(obj, detail=True)

	def _objectNavigate(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		obj = self._resolveObject(params.get("ref", "focus"))
		relation = _string(params, "relation")
		allowed = {
			"container",
			"firstChild",
			"lastChild",
			"next",
			"parent",
			"previous",
			"simpleFirstChild",
			"simpleLastChild",
			"simpleNext",
			"simpleParent",
			"simplePrevious",
		}
		if relation not in allowed:
			raise CommandError("Unsupported relation", {"relations": sorted(allowed)})
		return self._serializeObject(getattr(obj, relation), detail=True)

	def _objectFocus(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		obj = self._resolveObject(params.get("ref", "focus"))
		obj.setFocus()
		return self._serializeObject(obj, detail=True)

	def _objectNavigator(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		obj = self._resolveObject(params.get("ref", "focus"))
		if not api.setNavigatorObject(obj):
			raise CommandError("NVDA rejected the navigator object")
		return self._serializeObject(obj, detail=True)

	def _objectAction(self, params: Mapping[str, Any]) -> dict[str, Any]:
		obj = self._resolveObject(params.get("ref", "focus"))
		actions = self._actions(obj)
		requested = params.get("action", 0)
		if isinstance(requested, bool) or not isinstance(requested, (int, str)):
			raise CommandError("action must be an action index or name")
		if isinstance(requested, int):
			index = requested
		else:
			matches = [item["index"] for item in actions if item["name"] == requested]
			if not matches:
				raise CommandError(f"Object has no action named {requested!r}", {"actions": actions})
			index = matches[0]
		if 0 <= index < len(actions):
			obj.doAction(index)
			return {"performed": "action", "index": index, "object": self._serializeObject(obj)}
		if not _boolean(params, "fallbackClick", False):
			raise CommandError("Action index is unavailable", {"actions": actions})
		location = self._location(getattr(obj, "location", None))
		if not location or location["width"] <= 0 or location["height"] <= 0:
			raise CommandError("Object has no clickable location")
		x = location["left"] + location["width"] // 2
		y = location["top"] + location["height"] // 2
		winUser.setCursorPos(x, y)
		mouseHandler.doPrimaryClick()
		return {"performed": "click", "point": {"x": x, "y": y}, "object": self._serializeObject(obj)}

	def _objectText(self, params: Mapping[str, Any]) -> dict[str, Any]:
		obj = self._resolveObject(params.get("ref", "focus"))
		maximum = _integer(params, "maxChars", 100_000, minimum=1, maximum=MAX_TEXT_CHARS)
		try:
			info = obj.makeTextInfo(textInfos.POSITION_FIRST)
			moved = info.move(textInfos.UNIT_CHARACTER, maximum + 1, endPoint="end")
			text = info.text
		except (NotImplementedError, RuntimeError, LookupError) as error:
			raise CommandError(f"Object does not expose readable text: {error}") from error
		truncated = moved >= maximum + 1 or len(text) > maximum
		returned = text[:maximum]
		return {
			"text": returned,
			"returnedLength": len(returned),
			"totalLength": None if truncated else len(text),
			"truncated": truncated,
		}

	def _objectTree(self, params: Mapping[str, Any]) -> dict[str, Any]:
		root = self._resolveObject(params.get("ref", "foreground"))
		maxDepth = _integer(params, "maxDepth", 4, minimum=0, maximum=30)
		maxNodes = _integer(params, "maxNodes", 250, minimum=1, maximum=MAX_OBJECT_NODES)
		maxChildren = _integer(params, "maxChildren", 50, minimum=1, maximum=1000)
		maxBytes = _integer(
			params,
			"maxBytes",
			2 * 1024 * 1024,
			minimum=4096,
			maximum=MAX_OBJECT_TREE_BYTES,
		)
		timeoutMs = _integer(params, "timeoutMs", 1500, minimum=10, maximum=30_000)
		deadline = time.monotonic() + timeoutMs / 1000
		seen: set[int] = set()
		reasons: set[str] = set()
		budget = {"nodes": 0, "bytes": 0}

		def build(obj: Any, depth: int) -> dict[str, Any] | None:
			if time.monotonic() >= deadline:
				reasons.add("timeout")
				return None
			if budget["nodes"] >= maxNodes:
				reasons.add("maxNodes")
				return None
			identity = id(obj)
			if identity in seen:
				reasons.add("cycle")
				return {"handle": self._handles.getHandle(obj), "cycle": True}
			seen.add(identity)
			data = self._serializeObject(obj) or {}
			estimated = len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
			if budget["bytes"] + estimated > maxBytes:
				reasons.add("maxBytes")
				return None
			budget["nodes"] += 1
			budget["bytes"] += estimated
			data["children"] = []
			try:
				child = obj.firstChild
			except Exception as error:
				data["childError"] = f"{type(error).__name__}: {error}"
				return data
			if depth >= maxDepth:
				if child is not None:
					reasons.add("maxDepth")
				return data
			childCount = 0
			childSeen: set[int] = set()
			while child is not None:
				if time.monotonic() >= deadline:
					reasons.add("timeout")
					break
				if childCount >= maxChildren:
					reasons.add("maxChildren")
					break
				if id(child) in childSeen:
					reasons.add("siblingCycle")
					break
				childSeen.add(id(child))
				childData = build(child, depth + 1)
				if childData is None:
					break
				data["children"].append(childData)
				childCount += 1
				try:
					child = child.next
				except Exception as error:
					data["childError"] = f"{type(error).__name__}: {error}"
					break
			return data

		result = build(root, 0)
		return {
			"root": result,
			"nodes": budget["nodes"],
			"estimatedBytes": budget["bytes"],
			"truncated": bool(reasons),
			"truncatedReasons": sorted(reasons),
		}

	def _walkObjects(
		self,
		root: Any,
		*,
		maxDepth: int,
		maxNodes: int,
		maxChildren: int,
		deadline: float,
	) -> tuple[Iterable[Any], set[str]]:
		reasons: set[str] = set()
		seen: set[int] = set()
		visited = 0
		stopped = False

		def walk(obj: Any, depth: int) -> Iterable[Any]:
			nonlocal stopped, visited
			if stopped:
				return
			if time.monotonic() >= deadline:
				reasons.add("timeout")
				stopped = True
				return
			if visited >= maxNodes:
				reasons.add("maxNodes")
				stopped = True
				return
			if id(obj) in seen:
				return
			seen.add(id(obj))
			visited += 1
			yield obj
			if depth >= maxDepth:
				return
			try:
				child = obj.firstChild
			except Exception:
				return
			childCount = 0
			childSeen: set[int] = set()
			while child is not None:
				if time.monotonic() >= deadline:
					reasons.add("timeout")
					stopped = True
					return
				if childCount >= maxChildren:
					reasons.add("maxChildren")
					return
				if id(child) in childSeen:
					reasons.add("siblingCycle")
					return
				childSeen.add(id(child))
				yield from walk(child, depth + 1)
				if stopped:
					return
				childCount += 1
				try:
					child = child.next
				except Exception:
					return

		return walk(root, 0), reasons

	def _objectFind(self, params: Mapping[str, Any]) -> dict[str, Any]:
		query = params.get("query")
		if query is not None and not isinstance(query, str):
			raise CommandError("query must be a string")
		role = params.get("role")
		if role is not None and (isinstance(role, bool) or not isinstance(role, (str, int))):
			raise CommandError("role must be a role name or numeric value")
		className = params.get("className")
		appName = params.get("appName")
		for name, value in (("className", className), ("appName", appName)):
			if value is not None and not isinstance(value, str):
				raise CommandError(f"{name} must be a string")
		caseSensitive = _boolean(params, "caseSensitive", False)
		maxResults = _integer(params, "maxResults", 20, minimum=1, maximum=1000)
		maxDepth = _integer(params, "maxDepth", 8, minimum=0, maximum=30)
		maxNodes = _integer(params, "maxNodes", 1000, minimum=1, maximum=MAX_OBJECT_NODES)
		maxChildren = _integer(params, "maxChildren", 100, minimum=1, maximum=1000)
		timeoutMs = _integer(params, "timeoutMs", 2500, minimum=10, maximum=30_000)
		deadline = time.monotonic() + timeoutMs / 1000
		root = self._resolveObject(params.get("ref", "foreground"))
		objects, reasons = self._walkObjects(
			root,
			maxDepth=maxDepth,
			maxNodes=maxNodes,
			maxChildren=maxChildren,
			deadline=deadline,
		)

		def matches(obj: Any) -> bool:
			if query is not None:
				values = (
					self._safeAttribute(obj, "name"),
					self._safeAttribute(obj, "value"),
					self._safeAttribute(obj, "description"),
				)
				text = "\n".join(str(value) for value in values if value is not None)
				needle = query if caseSensitive else query.casefold()
				haystack = text if caseSensitive else text.casefold()
				if needle not in haystack:
					return False
			if role is not None:
				objRole = self._safeAttribute(obj, "role")
				roleName = getattr(objRole, "name", None)
				roleValue = getattr(objRole, "value", objRole)
				if isinstance(role, int) and roleValue != role:
					return False
				if isinstance(role, str) and str(roleName).casefold() != role.casefold():
					return False
			if className is not None:
				actual = str(self._safeAttribute(obj, "windowClassName") or "")
				if (actual if caseSensitive else actual.casefold()) != (
					className if caseSensitive else className.casefold()
				):
					return False
			if appName is not None:
				appModule = self._safeAttribute(obj, "appModule")
				actual = str(self._safeAttribute(appModule, "appName") if appModule else "")
				if (actual if caseSensitive else actual.casefold()) != (
					appName if caseSensitive else appName.casefold()
				):
					return False
			return True

		found: list[dict[str, Any]] = []
		visited = 0
		for obj in objects:
			visited += 1
			if time.monotonic() >= deadline:
				reasons.add("timeout")
				break
			if not matches(obj):
				continue
			if time.monotonic() >= deadline:
				reasons.add("timeout")
				break
			if len(found) >= maxResults:
				reasons.add("maxResults")
				break
			serialized = self._serializeObject(obj)
			if serialized is not None:
				found.append(serialized)
		return {
			"matches": found,
			"visited": visited,
			"truncated": bool(reasons),
			"truncatedReasons": sorted(reasons),
		}

	def _objectWait(self, params: Mapping[str, Any]) -> dict[str, Any]:
		generation = self._operationGeneration()
		timeout = float(_number(params, "timeout", 10.0, minimum=0.01, maximum=300.0))
		interval = float(_number(params, "interval", 0.1, minimum=0.05, maximum=5.0))
		findTimeoutMs = _integer(params, "timeoutMs", 2500, minimum=10, maximum=30_000)
		deadline = time.monotonic() + timeout
		while True:
			remaining = self._remaining(deadline, generation, "Timed out waiting for a matching object")
			findParams = dict(params)
			findParams["timeoutMs"] = max(10, min(findTimeoutMs, math.ceil(remaining * 1000)))
			result = self._callMain(
				lambda: self._objectFind(findParams),
				timeout=min(DEFAULT_MAIN_THREAD_TIMEOUT, remaining),
				deadline=deadline,
				timeoutMessage="Timed out waiting for a matching object",
			)
			if result["matches"]:
				return result
			remaining = self._remaining(deadline, generation, "Timed out waiting for a matching object")
			self._waitCancelable(min(interval, remaining), generation)

	def _historyKinds(self, params: Mapping[str, Any]) -> set[str] | None:
		value = params.get("kinds")
		if value is None:
			return None
		if isinstance(value, str):
			if not value:
				raise CommandError("kinds must be a string or list of non-empty strings")
			return {value}
		if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
			raise CommandError("kinds must be a string or list of non-empty strings")
		return set(value)

	@staticmethod
	def _historyContains(params: Mapping[str, Any]) -> str | None:
		value = params.get("contains")
		if value is not None and (not isinstance(value, str) or not value):
			raise CommandError("contains must be a non-empty string")
		return value

	def _historyCursor(self, _params: Mapping[str, Any]) -> dict[str, int]:
		return {"cursor": self.history.cursor}

	def _historyGet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		return self.history.get(
			since=_integer(params, "since", 0, minimum=0, maximum=2**63 - 1),
			kinds=self._historyKinds(params),
			contains=self._historyContains(params),
			limit=_integer(params, "limit", 200, minimum=1, maximum=2000),
			latest=_boolean(params, "latest", False),
			maximumBytes=_integer(
				params,
				"maxBytes",
				MAX_HISTORY_RESPONSE_BYTES,
				minimum=4096,
				maximum=MAX_HISTORY_RESPONSE_BYTES,
			),
		)

	def _historyWait(self, params: Mapping[str, Any]) -> dict[str, Any]:
		generation = self._operationGeneration()
		return self.history.wait(
			since=_integer(params, "since", self.history.cursor, minimum=0, maximum=2**63 - 1),
			kinds=self._historyKinds(params),
			timeout=float(_number(params, "timeout", 10.0, minimum=0.01, maximum=300.0)),
			minimumCount=_integer(params, "minimumCount", 1, minimum=0, maximum=2000),
			quietSeconds=float(_number(params, "quietMs", 0, minimum=0, maximum=60_000)) / 1000,
			allowTimeout=_boolean(params, "allowTimeout", False),
			limit=_integer(params, "limit", 200, minimum=1, maximum=2000),
			maximumBytes=_integer(
				params,
				"maxBytes",
				MAX_HISTORY_RESPONSE_BYTES,
				minimum=4096,
				maximum=MAX_HISTORY_RESPONSE_BYTES,
			),
			cancel=lambda: self._checkOperation(generation),
			contains=self._historyContains(params),
		)

	def _historyClear(self, params: Mapping[str, Any]) -> dict[str, Any]:
		return {"removed": self.history.clear(self._historyKinds(params)), "cursor": self.history.cursor}

	def _eventConfiguration(self) -> dict[str, Any]:
		return {
			"include": sorted(self._includedEvents) if self._includedEvents is not None else None,
			"exclude": sorted(self._excludedEvents),
		}

	def _eventsConfigure(self, params: Mapping[str, Any]) -> dict[str, Any]:
		include = params.get("include")
		exclude = params.get("exclude", ["mouseMove"])
		if include is not None and (
			not isinstance(include, list) or not all(isinstance(item, str) and item for item in include)
		):
			raise CommandError("include must be null or a list of event names")
		if not isinstance(exclude, list) or not all(isinstance(item, str) and item for item in exclude):
			raise CommandError("exclude must be a list of event names")
		self._includedEvents = set(include) if include is not None else None
		self._excludedEvents = set(exclude)
		return self._eventConfiguration()

	def _waitIdleUntil(self, deadline: float, generation: int) -> dict[str, Any]:
		processed = threading.Event()
		self._remaining(deadline, generation, "Timed out waiting for NVDA's event queue")
		queueHandler.queueFunction(queueHandler.eventQueue, processed.set, _immediate=True)
		while not processed.is_set():
			remaining = self._remaining(deadline, generation, "Timed out waiting for NVDA's event queue")
			processed.wait(min(0.05, remaining))
		self._remaining(deadline, generation, "Timed out waiting for NVDA's event queue")
		while not watchdog.isCoreAsleep():
			remaining = self._remaining(
				deadline,
				generation,
				"Timed out waiting for NVDA's core to become idle",
			)
			self._waitCancelable(min(0.05, remaining), generation)
		self._remaining(deadline, generation, "Timed out waiting for NVDA's core to become idle")
		return {"idle": True, "time": time.time()}

	def _waitIdle(self, timeout: float) -> dict[str, Any]:
		generation = self._operationGeneration()
		return self._waitIdleUntil(time.monotonic() + timeout, generation)

	def _waitIdleCommand(self, params: Mapping[str, Any]) -> dict[str, Any]:
		return self._waitIdle(float(_number(params, "timeout", 10.0, minimum=0.01, maximum=300.0)))

	def _performInput(
		self,
		function: Callable[[], Any],
		params: Mapping[str, Any],
		*,
		result: dict[str, Any],
	) -> dict[str, Any]:
		generation = self._operationGeneration()
		count, interval, wait, timeout = self._inputOptions(params)
		deadline = time.monotonic() + timeout
		for index in range(count):
			remaining = self._remaining(deadline, generation, "Timed out performing input")
			self._callMain(
				function,
				timeout=min(DEFAULT_MAIN_THREAD_TIMEOUT, remaining),
				deadline=deadline,
				timeoutMessage="Timed out performing input",
			)
			if interval and index + 1 < count:
				remaining = self._remaining(deadline, generation, "Timed out performing input")
				self._waitCancelable(min(interval, remaining), generation)
		if wait:
			self._waitIdleUntil(deadline, generation)
		self._remaining(deadline, generation, "Timed out performing input")
		return {**result, "count": count, "waited": wait}

	@staticmethod
	def _inputOptions(params: Mapping[str, Any]) -> tuple[int, float, bool, float]:
		count = _integer(params, "count", 1, minimum=1, maximum=1000)
		interval = float(_number(params, "intervalMs", 0, minimum=0, maximum=60_000)) / 1000
		wait = _boolean(params, "wait", True)
		timeout = float(_number(params, "timeout", 10.0, minimum=0.01, maximum=300.0))
		return count, interval, wait, timeout

	def _inputGesture(self, params: Mapping[str, Any]) -> dict[str, Any]:
		name = _string(params, "name")

		def perform() -> None:
			gesture = keyboardHandler.KeyboardInputGesture.fromName(name)
			inputCore.manager.emulateGesture(gesture)

		return self._performInput(perform, params, result={"gesture": name, "mode": "NVDA"})

	def _inputGestureResolve(self, params: Mapping[str, Any]) -> dict[str, Any]:
		name = _string(params, "name")
		gesture = keyboardHandler.KeyboardInputGesture.fromName(name)
		script = scriptHandler.findScript(gesture)
		if script is None:
			scriptData = None
		else:
			owner = getattr(script, "__self__", None)
			scriptData = {
				"module": getattr(script, "__module__", None),
				"qualname": getattr(script, "__qualname__", None),
				"name": getattr(script, "__name__", None),
				"description": getattr(script, "__doc__", None),
				"category": _jsonSafe(getattr(script, "category", None)),
				"speakOnDemand": bool(getattr(script, "speakOnDemand", False)),
				"owner": (
					f"{type(owner).__module__}.{type(owner).__qualname__}" if owner is not None else None
				),
			}
		return {
			"gesture": name,
			"identifiers": list(gesture.normalizedIdentifiers),
			"script": scriptData,
		}

	def _inputRawKey(self, params: Mapping[str, Any]) -> dict[str, Any]:
		name = _string(params, "name")

		def perform() -> None:
			keyboardHandler.KeyboardInputGesture.fromName(name).send()

		return self._performInput(perform, params, result={"gesture": name, "mode": "raw"})

	def _inputType(self, params: Mapping[str, Any]) -> dict[str, Any]:
		text = _string(params, "text", allowEmpty=True)
		count = _integer(params, "count", 1, minimum=1, maximum=1000)
		if len(text) * count > MAX_INPUT_TEXT_CHARS:
			raise CommandError(
				f"text repeated by count exceeds the {MAX_INPUT_TEXT_CHARS} total character limit",
			)
		return self._performInput(
			lambda: brailleInput.handler.sendChars(text),
			params,
			result={"characters": len(text)},
		)

	def _mouseMove(self, params: Mapping[str, Any]) -> dict[str, Any]:
		for name in ("x", "y"):
			if name not in params:
				raise CommandError(f"{name} is required")
		x = _integer(params, "x", 0, minimum=-100_000, maximum=100_000)
		y = _integer(params, "y", 0, minimum=-100_000, maximum=100_000)
		return self._performInput(
			lambda: winUser.setCursorPos(x, y),
			params,
			result={"point": {"x": x, "y": y}},
		)

	def _mouseClick(self, params: Mapping[str, Any]) -> dict[str, Any]:
		button = _string(params, "button", "primary")
		clicks = _integer(params, "clicks", 1, minimum=1, maximum=20)
		if button == "primary":
			function = mouseHandler.doPrimaryClick
		elif button == "secondary":
			function = mouseHandler.doSecondaryClick
		elif button == "middle":

			def function() -> None:
				mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_MIDDLEDOWN, 0, 0)
				mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_MIDDLEUP, 0, 0)
		else:
			raise CommandError("button must be primary, secondary, or middle")
		mutable = dict(params)
		mutable["count"] = clicks
		return self._performInput(function, mutable, result={"button": button, "clicks": clicks})

	def _mouseDrag(self, params: Mapping[str, Any]) -> dict[str, Any]:
		for name in ("fromX", "fromY", "toX", "toY"):
			if name not in params:
				raise CommandError(f"{name} is required")
		start = (
			_integer(params, "fromX", 0, minimum=-100_000, maximum=100_000),
			_integer(params, "fromY", 0, minimum=-100_000, maximum=100_000),
		)
		end = (
			_integer(params, "toX", 0, minimum=-100_000, maximum=100_000),
			_integer(params, "toY", 0, minimum=-100_000, maximum=100_000),
		)
		button = _string(params, "button", "primary")
		logicalFlags = mouseHandler.getLogicalButtonFlags()
		if button == "primary":
			downFlag, upFlag = logicalFlags.primaryDown, logicalFlags.primaryUp
		elif button == "secondary":
			downFlag, upFlag = logicalFlags.secondaryDown, logicalFlags.secondaryUp
		elif button == "middle":
			downFlag, upFlag = winUser.MOUSEEVENTF_MIDDLEDOWN, winUser.MOUSEEVENTF_MIDDLEUP
		else:
			raise CommandError("button must be primary, secondary, or middle")

		def perform() -> None:
			winUser.setCursorPos(*start)
			mouseHandler.executeMouseEvent(downFlag, 0, 0)
			try:
				winUser.setCursorPos(*end)
			finally:
				mouseHandler.executeMouseEvent(upFlag, 0, 0)

		return self._performInput(
			perform,
			params,
			result={
				"button": button,
				"from": {"x": start[0], "y": start[1]},
				"to": {"x": end[0], "y": end[1]},
			},
		)

	def _mouseScroll(self, params: Mapping[str, Any]) -> dict[str, Any]:
		steps = _integer(
			params,
			"steps",
			0,
			minimum=-MAX_MOUSE_SCROLL_STEPS,
			maximum=MAX_MOUSE_SCROLL_STEPS,
		)
		if steps == 0:
			raise CommandError("steps must not be zero")
		count = _integer(params, "count", 1, minimum=1, maximum=1000)
		if abs(steps) * count > MAX_MOUSE_SCROLL_STEPS:
			raise CommandError(
				f"steps repeated by count exceeds the {MAX_MOUSE_SCROLL_STEPS} total step limit",
			)
		vertical = _boolean(params, "vertical", True)
		return self._performInput(
			lambda: mouseHandler.scrollMouseWheel(steps * winUser.WHEEL_DELTA, isVertical=vertical),
			params,
			result={"steps": steps, "vertical": vertical},
		)

	def _clipboardGet(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		text = api.getClipData()
		return {"text": text, "length": len(text)}

	def _clipboardSet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		text = _string(params, "text", allowEmpty=True)
		if not text:
			raise CommandError("NVDA's clipboard API does not accept empty text")
		if not api.copyToClip(text):
			raise CommandError("Failed to set clipboard text")
		return {"length": len(text)}

	def _observeGesture(self, params: Mapping[str, Any]) -> dict[str, Any]:
		generation = self._operationGeneration()
		initialTimeout = float(_number(params, "idleTimeout", 10.0, minimum=0.01, maximum=300.0))
		_string(params, "name")
		self._inputOptions(params)
		captureLog = _boolean(params, "captureLog", False)
		logMaxBytes = MAX_LOG_BYTES
		if captureLog:
			self._validateLogCaptureParameters(params)
			logMaxBytes = _integer(
				params,
				"logMaxBytes",
				MAX_LOG_BYTES,
				minimum=1,
				maximum=MAX_LOG_BYTES,
			)
		historyKinds = self._historyKinds(params)
		contains = self._historyContains(params)
		outputTimeout = float(_number(params, "outputTimeout", 2.0, minimum=0.01, maximum=300.0))
		minimumCount = _integer(params, "minimumCount", 1, minimum=0, maximum=2000)
		quietSeconds = float(_number(params, "quietMs", 700, minimum=0, maximum=60_000)) / 1000
		limit = _integer(params, "limit", 500, minimum=1, maximum=2000)
		self._waitIdle(initialTimeout)
		resolution = self._callMain(lambda: self._inputGestureResolve(params))
		cursor = self.history.cursor
		capture: dict[str, Any] | None = None
		if captureLog:
			capture = self._callMain(lambda: self._logCaptureStart(params))
		logResult = None
		try:
			inputResult = self._inputGesture(params)
			observed = self.history.wait(
				since=cursor,
				kinds=historyKinds,
				timeout=outputTimeout,
				minimumCount=minimumCount,
				quietSeconds=quietSeconds,
				allowTimeout=True,
				limit=limit,
				cancel=lambda: self._checkOperation(generation),
				contains=contains,
			)
			state = self._callMain(
				lambda: {
					"focus": self._serializeObject(api.getFocusObject(), detail=True),
					"foreground": self._serializeObject(api.getForegroundObject()),
					"braille": self._brailleStatus(),
				},
			)
		finally:
			if capture is not None:
				try:
					logResult = self._logCaptureStop(
						{"captureId": capture["captureId"], "maxBytes": logMaxBytes},
					)
				except Exception:

					def cancelCapture() -> None:
						active = self._logCapture
						if active is not None and active["id"] == capture["captureId"]:
							self._cancelActiveLogCapture()

					try:
						queueHandler.queueFunction(queueHandler.eventQueue, cancelCapture, _immediate=True)
					except Exception:
						log.exception("Failed to queue NVDACli log capture cleanup")
					if self._operationIsCurrent(generation):
						raise
		return {
			"input": inputResult,
			"resolution": resolution,
			"startCursor": cursor,
			"history": observed,
			"state": state,
			"log": logResult,
		}

	def _speechGet(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		state = speech.getState()
		return {
			"mode": state.speechMode.name,
			"paused": state.isPaused,
			"beenCanceled": state.beenCanceled,
			"synth": self._synthStatus(),
		}

	def _speechModeSet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		requested = _string(params, "mode")
		match = next(
			(mode for mode in speech.SpeechMode if mode.name.casefold() == requested.casefold()),
			None,
		)
		if match is None:
			raise CommandError("Unknown speech mode", {"modes": [mode.name for mode in speech.SpeechMode]})
		speech.setSpeechMode(speech.SpeechMode.talk)
		speech.cancelSpeech()
		speech.setSpeechMode(match)
		return {"mode": match.name}

	def _speechCancel(self, _params: Mapping[str, Any]) -> dict[str, bool]:
		speech.cancelSpeech()
		return {"canceled": True}

	def _synthStatus(self) -> dict[str, Any] | None:
		synth = synthDriverHandler.getSynth()
		if synth is None:
			return None
		settings = []
		for setting in synth.supportedSettings:
			try:
				value = getattr(synth, setting.id)
			except Exception as error:
				value = f"{type(error).__name__}: {error}"
			settings.append(
				{
					"id": setting.id,
					"displayName": setting.displayName,
					"value": _jsonSafe(value),
					"default": _jsonSafe(setting.defaultVal),
				},
			)
		return {
			"name": synth.name,
			"description": synth.description,
			"language": getattr(synth, "language", None),
			"settings": settings,
		}

	def _synthList(self, _params: Mapping[str, Any]) -> list[dict[str, str]]:
		return [
			{"name": name, "description": description}
			for name, description in synthDriverHandler.getSynthList()
		]

	def _synthGet(self, _params: Mapping[str, Any]) -> dict[str, Any] | None:
		return self._synthStatus()

	def _synthSet(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		name = _string(params, "name")
		save = _boolean(params, "save", False)
		if not synthDriverHandler.setSynth(name):
			raise CommandError(f"Failed to activate synthesizer {name!r}")
		if save:
			config.conf.save()
		return self._synthStatus()

	def _synthSettingSet(self, params: Mapping[str, Any]) -> dict[str, Any] | None:
		if "value" not in params:
			raise CommandError("value is required")
		save = _boolean(params, "save", False)
		synth = synthDriverHandler.getSynth()
		if synth is None:
			raise CommandError("No synthesizer is active")
		settingId = _string(params, "setting")
		if settingId not in {setting.id for setting in synth.supportedSettings}:
			raise CommandError(
				f"Unsupported synthesizer setting {settingId!r}",
				{"settings": [setting.id for setting in synth.supportedSettings]},
			)
		setattr(synth, settingId, params["value"])
		if save:
			synth.saveSettings()
			config.conf.save()
		return self._synthStatus()

	def _brailleStatus(self) -> dict[str, Any]:
		handler = braille.handler
		display = handler.display
		dimensions = handler.displayDimensions
		return {
			"enabled": bool(handler.enabled),
			"display": {
				"name": getattr(display, "name", type(display).__name__),
				"description": getattr(display, "description", None),
			},
			"displaySize": int(handler.displaySize),
			"dimensions": {
				"rows": getattr(dimensions, "numRows", None),
				"columns": getattr(dimensions, "numCols", None),
			},
			"tether": _jsonSafe(handler.getTether()),
			"text": getattr(handler, "_rawText", ""),
			"cells": list(getattr(handler, "_cells", [])),
		}

	def _brailleGet(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		return self._brailleStatus()

	def _brailleDisplayList(self, _params: Mapping[str, Any]) -> list[dict[str, str]]:
		try:
			displayModule = importlib.import_module("braille.display")
		except ImportError:
			# NVDA 2026.1 exposes getDisplayList directly from the braille module.
			displayModule = braille
		getDisplayList = displayModule.getDisplayList

		return [{"name": name, "description": description} for name, description in getDisplayList()]

	def _brailleDisplaySet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		name = _string(params, "name")
		save = _boolean(params, "save", False)
		if not braille.handler.setDisplayByName(name):
			raise CommandError(f"Failed to activate braille display {name!r}")
		if save:
			config.conf.save()
		return self._brailleStatus()

	def _logInfo(self) -> dict[str, Any]:
		path = globalVars.appArgs.logFileName
		categories = self._debugLogCategories()
		return {
			"path": path,
			"exists": bool(path and os.path.isfile(path)),
			"size": os.path.getsize(path) if path and os.path.isfile(path) else None,
			"configuredLevel": config.conf["general"]["loggingLevel"],
			"effectiveLevel": logging.getLevelName(logging.getLogger().getEffectiveLevel()),
			"forced": logHandler.isLogLevelForced(),
			"supportedLevels": self._logLevels(),
			"debugCategories": {name: bool(config.conf["debugLog"][name]) for name in categories},
			"captureActive": self._logCapture is not None,
		}

	def _logGet(self, _params: Mapping[str, Any]) -> dict[str, Any]:
		return self._logInfo()

	@staticmethod
	def _logLevels() -> list[str]:
		knownLevels = logging.getLevelNamesMapping()
		return [name for name in LOG_LEVEL_CANDIDATES if name in knownLevels]

	@staticmethod
	def _debugLogCategories() -> list[str]:
		return sorted(str(name) for name in config.conf["debugLog"])

	def _validateLogLevel(self, level: Any) -> str:
		if not isinstance(level, str) or not level:
			raise CommandError("level must be a non-empty string")
		level = level.upper()
		levels = self._logLevels()
		if level not in levels:
			raise CommandError("Unsupported log level", {"levels": levels})
		return level

	def _setLogLevel(self, level: str) -> None:
		level = self._validateLogLevel(level)
		config.conf["general"]["loggingLevel"] = level
		logHandler.setLogLevelFromConfig()

	def _logLevelSet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		level = self._validateLogLevel(params.get("level"))
		save = _boolean(params, "save", False)
		self._rejectLoggingMutationDuringCapture()
		self._setLogLevel(level)
		if save:
			config.conf.save()
		return self._logInfo()

	def _validateLogCategories(self, categories: Any) -> dict[str, bool]:
		if not isinstance(categories, Mapping):
			raise CommandError("categories must be an object mapping names to booleans")
		invalidNames = [name for name in categories if not isinstance(name, str) or not name]
		if invalidNames:
			raise CommandError("Debug log category names must be non-empty strings")
		available = set(self._debugLogCategories())
		unknown = set(categories) - available
		if unknown:
			raise CommandError(
				"Unknown debug log categories",
				{"unknown": sorted(unknown), "available": sorted(available)},
			)
		invalid = sorted(name for name, enabled in categories.items() if not isinstance(enabled, bool))
		if invalid:
			raise CommandError("Debug log category values must be booleans", {"invalid": invalid})
		return dict(categories)

	def _setLogCategories(self, categories: Mapping[str, Any]) -> None:
		validated = self._validateLogCategories(categories)
		for name, enabled in validated.items():
			config.conf["debugLog"][name] = enabled

	def _logCategoriesSet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		categories = self._validateLogCategories(params.get("categories"))
		save = _boolean(params, "save", False)
		self._rejectLoggingMutationDuringCapture()
		self._setLogCategories(categories)
		if save:
			config.conf.save()
		return self._logInfo()

	def _validateLogCaptureParameters(
		self,
		params: Mapping[str, Any],
	) -> tuple[str | None, dict[str, bool]]:
		requestedLevel = params.get("level")
		level = None if requestedLevel is None else self._validateLogLevel(requestedLevel)
		categories = self._validateLogCategories(params.get("categories", {}))
		if level is not None and logHandler.isLogLevelForced():
			raise CommandError("NVDA's log level is forced by its startup options")
		return level, categories

	def _rejectLoggingMutationDuringCapture(self) -> None:
		if self._logCapture is not None:
			raise CommandError(
				"Logging settings cannot be changed while a log capture is active",
				{"captureId": self._logCapture["id"]},
			)

	def _applyLogCategoryOverlay(self, capture: dict[str, Any]) -> None:
		section = config.conf["debugLog"]
		if not isinstance(section._cache, dict):
			raise CommandError("NVDA's configuration cache is unavailable")
		previousSection = capture.get("categoryOverlaySection")
		if previousSection is not None and previousSection is not section:
			for name in capture["categoryOverlay"]:
				previousSection._cache.pop(name, None)
		for name, enabled in capture["categoryOverlay"].items():
			section._cache[name] = enabled
		capture["categoryOverlaySection"] = section

	def _installLogCategoryOverlay(self, capture: dict[str, Any]) -> None:
		manager = config.conf
		managerAttributes = vars(manager)
		hadOverride = "_handleProfileSwitch" in managerAttributes
		previousOverride = managerAttributes.get("_handleProfileSwitch")
		original = manager._handleProfileSwitch

		def handleProfileSwitch(shouldNotify: bool = True) -> Any:
			if self._logCapture is not capture:
				return original(shouldNotify)
			previousRootSection = manager.rootSection
			result = original(False)
			try:
				if self._logCapture is capture:
					self._applyLogCategoryOverlay(capture)
			finally:
				if (
					shouldNotify
					and previousRootSection is not None
					and manager.rootSection is not previousRootSection
				):
					config.post_configProfileSwitch.notify(prevConf=previousRootSection.dict())
			return result

		capture["profileSwitchManager"] = manager
		capture["profileSwitchHadOverride"] = hadOverride
		capture["profileSwitchPreviousOverride"] = previousOverride
		capture["profileSwitchWrapper"] = handleProfileSwitch
		# Speech profile commands can suppress the public profile-switch notification.
		# Wrap the switch itself so the temporary category overlay survives those switches.
		manager._handleProfileSwitch = handleProfileSwitch
		self._applyLogCategoryOverlay(capture)

	def _removeLogCategoryOverlay(self, capture: Mapping[str, Any]) -> None:
		try:
			manager = capture.get("profileSwitchManager")
			wrapper = capture.get("profileSwitchWrapper")
			if manager is not None and vars(manager).get("_handleProfileSwitch") is wrapper:
				if capture.get("profileSwitchHadOverride"):
					manager._handleProfileSwitch = capture.get("profileSwitchPreviousOverride")
				else:
					del manager._handleProfileSwitch
		finally:
			section = capture.get("categoryOverlaySection")
			if section is not None:
				for name in capture.get("categoryOverlay", {}):
					section._cache.pop(name, None)

	def handleConfigReset(self, **_kwargs: Any) -> None:
		self._cancelActiveLogCapture()

	def _logCaptureStart(self, params: Mapping[str, Any]) -> dict[str, Any]:
		if self._logCapture is not None:
			raise CommandError("A log capture is already active", {"captureId": self._logCapture["id"]})
		level, categories = self._validateLogCaptureParameters(params)
		captureId = uuid.uuid4().hex
		capture = {
			"id": captureId,
			"path": globalVars.appArgs.logFileName,
			"started": time.time(),
			"requestedLevel": level,
		}
		if categories:
			capture["categoryOverlay"] = categories
		previousFragmentStart = log.fragmentStart
		self._logCapture = capture
		try:
			if level is not None:
				logging.getLogger().setLevel(logging.getLevelNamesMapping()[level])
			if categories:
				self._installLogCategoryOverlay(capture)
			if not log.markFragmentStart():
				raise CommandError("NVDA cannot mark a log fragment in the current logging mode")
			capture["nativeFragmentStart"] = log.fragmentStart
			path = capture["path"]
			if not isinstance(path, str) or not path:
				raise CommandError("NVDA log capture path is unavailable")
			capture["fragmentStart"] = os.path.getsize(path)
		except Exception:
			try:
				self._restoreLogCapture(capture)
			finally:
				self._logCapture = None
			raise
		finally:
			log.fragmentStart = previousFragmentStart
		return {"captureId": captureId, "started": capture["started"], "log": self._logInfo()}

	def _restoreLogCapture(self, capture: Mapping[str, Any]) -> None:
		try:
			if capture.get("categoryOverlay") is not None:
				self._removeLogCategoryOverlay(capture)
		finally:
			if capture.get("requestedLevel") is not None:
				logHandler.setLogLevelFromConfig()

	def _logCaptureStop(self, params: Mapping[str, Any]) -> dict[str, Any]:
		maximum = _integer(params, "maxBytes", MAX_LOG_BYTES, minimum=1, maximum=MAX_LOG_BYTES)
		capture = self._callMain(lambda: self._finishLogCapture(params.get("captureId")))
		fragment, totalBytes = self._readLogFragment(
			capture["path"],
			capture["fragmentStart"],
			capture["fragmentEnd"],
			maximum,
		)
		text = fragment.decode("utf-8", errors="replace")
		return {
			"captureId": capture["id"],
			"started": capture["started"],
			"stopped": capture["stopped"],
			"text": text,
			"bytes": totalBytes,
			"returnedBytes": len(fragment),
			"returnedLength": len(text),
			"truncated": totalBytes > len(fragment),
		}

	def _finishLogCapture(self, captureId: Any) -> dict[str, Any]:
		capture = self._logCapture
		if capture is None:
			raise CommandError("No log capture is active")
		if captureId is not None and captureId != capture["id"]:
			raise CommandError("captureId does not match the active capture")
		try:
			path = capture["path"]
			start = capture["fragmentStart"]
			if not isinstance(path, str) or not path or not isinstance(start, int):
				raise CommandError("NVDA log capture metadata is unavailable")
			capture["fragmentEnd"] = os.path.getsize(path)
			capture["stopped"] = time.time()
		except OSError as error:
			raise CommandError(f"Unable to finish the NVDA log capture: {error}") from error
		finally:
			try:
				self._restoreLogCapture(capture)
			finally:
				self._logCapture = None
		return capture

	def _readLogFragment(
		self,
		path: str,
		start: int,
		end: int,
		maximum: int,
	) -> tuple[bytes, int]:
		if start < 0 or end < start:
			raise CommandError("NVDA log file changed during capture")
		generation = self._operationGeneration()
		totalBytes = end - start
		readStart = max(start, end - maximum)
		try:
			with open(path, "rb") as stream:
				self._checkOperation(generation)
				stream.seek(readStart)
				data = stream.read(end - readStart)
				if len(data) != end - readStart:
					raise CommandError("NVDA log file was truncated during capture")
				self._checkOperation(generation)
		except OSError as error:
			raise CommandError(f"Unable to read the NVDA log fragment: {error}") from error
		if readStart > start:
			while data and data[0] & 0xC0 == 0x80:
				data = data[1:]
		return data, totalBytes

	def _logCaptureCancel(self, params: Mapping[str, Any]) -> dict[str, Any]:
		capture = self._logCapture
		if capture is None:
			return {"canceled": False}
		captureId = params.get("captureId")
		if captureId is not None and captureId != capture["id"]:
			raise CommandError("captureId does not match the active capture")
		self._cancelActiveLogCapture()
		return {"canceled": True, "captureId": capture["id"]}

	def _cancelActiveLogCapture(self) -> None:
		capture = self._logCapture
		if capture is None:
			return
		try:
			self._restoreLogCapture(capture)
		finally:
			self._logCapture = None

	def _logTail(self, params: Mapping[str, Any]) -> str:
		maximum = _integer(params, "maxBytes", 256 * 1024, minimum=1, maximum=MAX_LOG_BYTES)
		lines = _integer(params, "lines", 200, minimum=1, maximum=100_000)
		contains = params.get("contains")
		if contains is not None and not isinstance(contains, str):
			raise CommandError("contains must be a string")
		path = self._callMain(lambda: globalVars.appArgs.logFileName)
		if not path or not os.path.isfile(path):
			raise CommandError("NVDA is not writing a readable log file")
		with open(path, "rb") as stream:
			stream.seek(0, os.SEEK_END)
			size = stream.tell()
			stream.seek(max(0, size - maximum))
			data = stream.read(maximum)
		text = data.decode("utf-8", errors="replace")
		selected = text.splitlines()
		if contains is not None:
			selected = [line for line in selected if contains in line]
		return "\n".join(selected[-lines:])

	@staticmethod
	def _configPath(params: Mapping[str, Any]) -> list[str]:
		path = params.get("path")
		if isinstance(path, str):
			parts = path.split(".")
		elif isinstance(path, list) and all(isinstance(item, str) for item in path):
			parts = path
		else:
			raise CommandError("path must be a dotted string or list of strings")
		if not parts or any(not part for part in parts):
			raise CommandError("path must not contain empty components")
		return parts

	def _configGet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		parts = self._configPath(params)
		value: Any = config.conf
		try:
			for part in parts:
				value = value[part]
		except (KeyError, TypeError) as error:
			raise CommandError(f"Unknown configuration path: {'.'.join(parts)}") from error
		return {"path": ".".join(parts), "value": _jsonSafe(value)}

	def _configSet(self, params: Mapping[str, Any]) -> dict[str, Any]:
		parts = self._configPath(params)
		if "value" not in params:
			raise CommandError("value is required")
		save = _boolean(params, "save", False)
		if parts == ["general", "loggingLevel"] or parts[0] == "debugLog":
			self._rejectLoggingMutationDuringCapture()
		parent: Any = config.conf
		try:
			for part in parts[:-1]:
				parent = parent[part]
			parent[parts[-1]] = params["value"]
		except (KeyError, TypeError, ValueError) as error:
			raise CommandError(f"Unable to set configuration path {'.'.join(parts)}: {error}") from error
		if parts == ["general", "loggingLevel"]:
			logHandler.setLogLevelFromConfig()
		if save:
			config.conf.save()
		return self._configGet({"path": parts})

	def _configSave(self, _params: Mapping[str, Any]) -> dict[str, bool]:
		config.conf.save()
		return {"saved": True}

	@staticmethod
	def _formatVersion(version: Any) -> str:
		if isinstance(version, (tuple, list)):
			return ".".join(str(part) for part in version)
		return str(version)

	@staticmethod
	def _serializeAddon(addon: Any) -> dict[str, Any]:
		manifest = addon.manifest
		return {
			"name": addon.name,
			"version": addon.version,
			"summary": manifest.get("summary"),
			"description": manifest.get("description"),
			"author": manifest.get("author"),
			"path": getattr(addon, "path", None),
			"minimumNVDAVersion": Commands._formatVersion(addon.minimumNVDAVersion),
			"lastTestedNVDAVersion": Commands._formatVersion(addon.lastTestedNVDAVersion),
			"compatible": addon.isCompatible,
			"canOverrideCompatibility": addon.canOverrideCompatibility,
			"enabled": addon.isEnabled,
			"running": addon.isRunning,
			"installed": addon.isInstalled,
			"pendingInstall": addon.isPendingInstall,
			"pendingRemove": addon.isPendingRemove,
			"disabled": addon.isDisabled,
			"blocked": addon.isBlocked,
			"pendingEnable": addon.isPendingEnable,
			"pendingDisable": addon.isPendingDisable,
			"requiresRestart": addon.requiresRestart,
		}

	def _addonList(self, params: Mapping[str, Any]) -> list[dict[str, Any]]:
		name = _string(params, "name") if "name" in params else None
		addons = addonHandler.getAvailableAddons(refresh=_boolean(params, "refresh", False))
		return [
			self._serializeAddon(addon)
			for addon in addons
			if name is None or addon.name.casefold() == name.casefold()
		]

	def _findAddon(self, name: str) -> Any:
		matches = self._findAddons(name)
		matches.sort(key=lambda addon: (not addon.isInstalled, addon.isPendingInstall))
		return matches[0]

	@staticmethod
	def _findAddons(name: str) -> list[Any]:
		matches = [
			addon
			for addon in addonHandler.getAvailableAddons(refresh=True)
			if addon.name.casefold() == name.casefold()
		]
		if not matches:
			raise CommandError(f"Add-on {name!r} is not installed")
		return matches

	def _addonInstall(self, params: Mapping[str, Any]) -> dict[str, Any]:
		import systemUtils

		path = os.path.abspath(os.path.expandvars(os.path.expanduser(_string(params, "path"))))
		if not os.path.isfile(path):
			raise CommandError(f"Add-on package does not exist: {path}")
		bundle = addonHandler.AddonBundle(path)
		allowIncompatible = _boolean(params, "allowIncompatible", False)
		if not bundle.isCompatible:
			if not allowIncompatible or not bundle.canOverrideCompatibility:
				raise CommandError(
					"Add-on is incompatible with this NVDA version",
					{
						"minimumNVDAVersion": self._formatVersion(bundle.minimumNVDAVersion),
						"lastTestedNVDAVersion": self._formatVersion(bundle.lastTestedNVDAVersion),
						"canOverrideCompatibility": bundle.canOverrideCompatibility,
					},
				)
			bundle.enableCompatibilityOverride()
			addonHandler.state.save()
		canceledPendingVersions = []
		pendingAddons = [
			addon
			for addon in addonHandler.getAvailableAddons(refresh=True)
			if addon.name.casefold() == bundle.name.casefold()
			and addon.isPendingInstall
			and not addon.isInstalled
		]
		for pendingAddon in pendingAddons:
			canceledPendingVersions.append(pendingAddon.version)
			pendingAddon.requestRemove()
		previous = next(
			(
				addon
				for addon in addonHandler.getAvailableAddons(refresh=True)
				if addon.name.casefold() == bundle.name.casefold() and addon.isInstalled
			),
			None,
		)
		addon = systemUtils.ExecAndPump(addonHandler.installAddonBundle, bundle).funcRes
		try:
			if bundle._installExceptions:
				raise CommandError(
					"Add-on installation failed",
					{
						"errors": [f"{type(error).__name__}: {error}" for error in bundle._installExceptions],
					},
				)
			if previous is not None:
				previous.requestRemove()
		finally:
			if addon is not None:
				addon._cleanupAddonImports()
		addonHandler.getAvailableAddons(refresh=True)
		return {
			"name": bundle.name,
			"version": bundle.version,
			"path": path,
			"pendingInstall": addon is not None,
			"replacedVersion": previous.version if previous is not None else None,
			"canceledPendingVersions": canceledPendingVersions,
			"requiresRestart": True,
		}

	def _addonRemove(self, params: Mapping[str, Any]) -> dict[str, Any]:
		name = _string(params, "name")
		matches = self._findAddons(name)
		pendingVersions = [
			addon.version for addon in matches if addon.isPendingInstall and not addon.isInstalled
		]
		for addon in matches:
			if addon.isPendingInstall and not addon.isInstalled:
				addon.requestRemove()
		installed = [
			addon
			for addon in addonHandler.getAvailableAddons(refresh=True)
			if addon.name.casefold() == name.casefold() and addon.isInstalled
		]
		for addon in installed:
			addon.requestRemove()
		return {
			"name": name,
			"canceledPendingVersions": pendingVersions,
			"pendingRemoveVersions": [addon.version for addon in installed],
			"requiresRestart": bool(installed),
		}

	def _addonEnable(self, params: Mapping[str, Any]) -> dict[str, Any]:
		addon = self._findAddon(_string(params, "name"))
		if not addon.isCompatible and _boolean(params, "allowIncompatible", False):
			if not addon.canOverrideCompatibility:
				raise CommandError("This add-on's incompatibility cannot be overridden")
			if not addon._hasOverriddenCompat:
				addon.enableCompatibilityOverride()
				addonHandler.state.save()
		addon.enable(True)
		return self._serializeAddon(addon)

	def _addonDisable(self, params: Mapping[str, Any]) -> dict[str, Any]:
		addon = self._findAddon(_string(params, "name"))
		addon.enable(False)
		return self._serializeAddon(addon)

	def _nvdaRestart(self, params: Mapping[str, Any]) -> dict[str, Any]:
		delay = _integer(params, "delayMs", 300, minimum=100, maximum=10_000)
		disableAddons = _boolean(params, "disableAddons", False)
		debugLogging = _boolean(params, "debugLogging", False)
		core.callLater(delay, core.restart, disableAddons=disableAddons, debugLogging=debugLogging)
		return {"scheduled": True, "delayMs": delay, "action": "restart"}

	def _nvdaQuit(self, params: Mapping[str, Any]) -> dict[str, Any]:
		delay = _integer(params, "delayMs", 300, minimum=100, maximum=10_000)
		core.callLater(delay, core.triggerNVDAExit)
		return {"scheduled": True, "delayMs": delay, "action": "quit"}

	def _screenCapture(self, params: Mapping[str, Any]) -> dict[str, Any]:
		import wx  # pyright: ignore[reportMissingImports]

		region = params.get("region")
		if region is None and "ref" in params:
			region = self._location(getattr(self._resolveObject(params["ref"]), "location", None))
		if region is None:
			displays = [wx.Display(index).GetGeometry() for index in range(wx.Display.GetCount())]
			if not displays:
				raise CommandError("No displays are available")
			left = min(rect.GetLeft() for rect in displays)
			top = min(rect.GetTop() for rect in displays)
			right = max(rect.GetRight() for rect in displays)
			bottom = max(rect.GetBottom() for rect in displays)
			region = {"left": left, "top": top, "width": right - left + 1, "height": bottom - top + 1}
		if not isinstance(region, Mapping):
			raise CommandError("region must be an object with left, top, width, and height")
		coordinates = []
		for name in ("left", "top", "width", "height"):
			try:
				value = region[name]
			except KeyError as error:
				raise CommandError("Invalid screenshot region") from error
			if isinstance(value, bool) or not isinstance(value, int):
				raise CommandError(f"Screenshot region {name} must be an integer")
			coordinates.append(value)
		left, top, width, height = coordinates
		if (
			width <= 0
			or height <= 0
			or width > MAX_SCREEN_CAPTURE_DIMENSION
			or height > MAX_SCREEN_CAPTURE_DIMENSION
			or width * height > MAX_SCREEN_CAPTURE_PIXELS
		):
			raise CommandError("Screenshot dimensions are invalid or too large")
		requestedPath = params.get("path")
		if requestedPath is None:
			directory = (
				Path(os.environ.get("LOCALAPPDATA", os.environ.get("TEMP", "."))) / "NVDACli" / "captures"
			)
			directory.mkdir(parents=True, exist_ok=True)
			path = directory / f"capture-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.png"
		elif isinstance(requestedPath, str) and requestedPath:
			path = Path(os.path.abspath(os.path.expandvars(os.path.expanduser(requestedPath))))
			path.parent.mkdir(parents=True, exist_ok=True)
		else:
			raise CommandError("path must be a non-empty string")
		bitmap = wx.Bitmap(width, height)
		memory = wx.MemoryDC(bitmap)
		try:
			if not memory.Blit(0, 0, width, height, wx.ScreenDC(), left, top):
				raise CommandError("Windows screen capture failed")
		finally:
			memory.SelectObject(wx.NullBitmap)
		if not bitmap.SaveFile(str(path), wx.BITMAP_TYPE_PNG):
			raise CommandError(f"Unable to save screenshot to {path}")
		return {
			"path": str(path),
			"bytes": path.stat().st_size,
			"region": {"left": left, "top": top, "width": width, "height": height},
		}

	def _unsafePython(self, params: Mapping[str, Any]) -> dict[str, Any]:
		code = _string(params, "code", allowEmpty=True)
		if len(code) > MAX_UNSAFE_CODE_CHARS:
			raise CommandError(f"code exceeds the {MAX_UNSAFE_CODE_CHARS} character limit")
		mode = _string(params, "mode", "eval")
		if mode not in {"eval", "exec"}:
			raise CommandError("mode must be eval or exec")
		namespace = {
			"__builtins__": __builtins__,
			"addonHandler": addonHandler,
			"api": api,
			"braille": braille,
			"config": config,
			"core": core,
			"focus": api.getFocusObject(),
			"foreground": api.getForegroundObject(),
			"globalVars": globalVars,
			"inputCore": inputCore,
			"log": log,
			"navigator": api.getNavigatorObject(),
			"speech": speech,
			"synthDriverHandler": synthDriverHandler,
		}
		if mode == "eval":
			result = eval(code, namespace, namespace)
		else:
			exec(code, namespace, namespace)
			result = namespace.get("result")
		return {"mode": mode, "result": _jsonSafe(result)}

	@staticmethod
	def _querySecureDesktop() -> bool:
		try:
			from utils.security import isRunningOnSecureDesktop

			return bool(isRunningOnSecureDesktop())
		except Exception:
			return False

	@staticmethod
	def _querySessionLocked() -> bool:
		try:
			from winAPI.sessionTracking import isLockScreenModeActive

			return bool(isLockScreenModeActive())
		except Exception:
			return False
