"""Focused tests for NVDACli command behavior."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast
import threading
import time
import unittest
from unittest import mock


_ROOT = Path(__file__).parents[1]
_COMMANDS = _ROOT / "addon" / "globalPlugins" / "nvdaCli" / "commands.py"


def _loadCommandsModule() -> ModuleType:
	stubs = {
		name: ModuleType(name)
		for name in (
			"addonHandler",
			"api",
			"braille",
			"brailleInput",
			"buildVersion",
			"config",
			"core",
			"globalVars",
			"inputCore",
			"keyboardHandler",
			"logHandler",
			"mouseHandler",
			"queueHandler",
			"scriptHandler",
			"speech",
			"synthDriverHandler",
			"textInfos",
			"watchdog",
			"winUser",
		)
	}
	stubs["logHandler"].log = SimpleNamespace(fragmentStart=None)
	stubs["globalVars"].appArgs = SimpleNamespace(secure=False)
	spec = importlib.util.spec_from_file_location("nvdacli_test_commands", _COMMANDS)
	if spec is None or spec.loader is None:
		raise RuntimeError(f"Unable to load {_COMMANDS}")
	module = importlib.util.module_from_spec(spec)
	with mock.patch.dict(sys.modules, stubs):
		spec.loader.exec_module(module)
	return module


_COMMANDS_MODULE = _loadCommandsModule()


class HistoryStoreTests(unittest.TestCase):
	def test_nextCursorPagesWithoutSkippingItems(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		for value in ("one", "two", "three"):
			store.append("speech.queued", {"text": value})
		first = store.get(limit=2)
		second = store.get(since=first["nextCursor"], limit=2)
		self.assertEqual(3, first["cursor"])
		self.assertEqual(2, first["nextCursor"])
		self.assertTrue(first["truncated"])
		self.assertEqual([3], [item["seq"] for item in second["items"]])

	def test_waitReportsNextCursorForResultsAndTimeout(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		store.append("speech.queued", {"text": "ready"})
		result = store.wait(
			since=0,
			kinds=None,
			timeout=0,
			minimumCount=1,
			quietSeconds=0,
			allowTimeout=False,
			limit=1,
		)
		timedOut = store.wait(
			since=1,
			kinds=None,
			timeout=0,
			minimumCount=1,
			quietSeconds=0,
			allowTimeout=True,
			limit=1,
		)
		self.assertEqual(1, result["nextCursor"])
		self.assertFalse(result["timedOut"])
		self.assertEqual(1, timedOut["nextCursor"])
		self.assertTrue(timedOut["timedOut"])

	def test_containsFiltersBeforeMinimumCountAndLimit(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		store.append("speech.queued", {"text": "noise"})
		store.append("speech.queued", {"text": "expected output"})
		result = store.wait(
			since=0,
			kinds=None,
			contains="expected",
			timeout=0,
			minimumCount=2,
			quietSeconds=0,
			allowTimeout=True,
			limit=1,
		)
		self.assertTrue(result["timedOut"])
		self.assertEqual([2], [item["seq"] for item in result["items"]])

	def test_containsUsesCachedSearchText(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		store.append("speech.queued", {"text": "expected output"})
		store.get(contains="expected")
		with mock.patch.object(
			_COMMANDS_MODULE.json,
			"dumps",
			side_effect=AssertionError("serialized twice"),
		):
			result = store.get(contains="expected")
		self.assertEqual([1], [item["seq"] for item in result["items"]])

	def test_historyReportsRetentionLoss(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore(maximum=2)
		for value in ("one", "two", "three"):
			store.append("speech.queued", {"text": value})
		lost = store.get(since=0)
		retained = store.get(since=1)
		self.assertEqual(2, lost["oldestSequence"])
		self.assertTrue(lost["historyLost"])
		self.assertFalse(retained["historyLost"])
		self.assertEqual(2, retained["retainedItems"])
		self.assertGreater(retained["retainedBytes"], 0)

	def test_historyBoundsOversizedEntriesAndTotalBytes(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore(maximum=10, maximumBytes=600_000)
		first = store.append("speech.queued", {"text": "x" * (_COMMANDS_MODULE.MAX_HISTORY_ITEM_BYTES + 1)})
		self.assertTrue(first["data"]["nvdacliTruncated"])
		self.assertGreater(first["data"]["originalBytes"], _COMMANDS_MODULE.MAX_HISTORY_ITEM_BYTES)
		store.append("speech.queued", {"text": "y" * 400_000})
		result = store.get()
		self.assertLessEqual(result["retainedBytes"], 600_000)
		self.assertTrue(result["historyLost"])

	def test_historyResponseBudgetPagesBeforeTransportLimit(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		for index in range(3):
			store.append("speech.queued", {"text": f"{index}:" + "x" * 1000})
		first = store.get(limit=3, maximumBytes=1500)
		second = store.get(since=first["nextCursor"], limit=3, maximumBytes=1500)
		self.assertEqual([1], [item["seq"] for item in first["items"]])
		self.assertEqual([2], [item["seq"] for item in second["items"]])
		self.assertLessEqual(first["returnedBytes"], first["maxBytes"])
		self.assertTrue(first["truncated"])

	def test_waitPollsRequestCancellation(self) -> None:
		store = _COMMANDS_MODULE.HistoryStore()
		checks = 0

		def cancel() -> None:
			nonlocal checks
			checks += 1
			if checks >= 2:
				raise RuntimeError("request canceled")

		started = time.monotonic()
		with self.assertRaisesRegex(RuntimeError, "request canceled"):
			store.wait(
				since=0,
				kinds=None,
				timeout=5,
				minimumCount=1,
				quietSeconds=0,
				allowTimeout=False,
				limit=1,
				cancel=cancel,
			)
		self.assertLess(time.monotonic() - started, 0.5)


class CommandsTests(unittest.TestCase):
	def _commands(self) -> Any:
		return _COMMANDS_MODULE.Commands.__new__(_COMMANDS_MODULE.Commands)

	def _findCommands(self, objectCount: int) -> tuple[Any, list[SimpleNamespace]]:
		commands = self._commands()
		objects = [SimpleNamespace(name=f"object {index}") for index in range(objectCount)]
		commands._resolveObject = lambda _ref: objects[0]
		commands._walkObjects = lambda *_args, **_kwargs: (objects, set())
		commands._serializeObject = mock.Mock(side_effect=lambda obj: {"name": obj.name})
		return commands, objects

	def test_objectFindOnlyReportsMaxResultsForAnExtraMatch(self) -> None:
		commands, _objects = self._findCommands(2)
		exact = commands._objectFind({"maxResults": 2})
		self.assertNotIn("maxResults", exact["truncatedReasons"])

		commands, _objects = self._findCommands(3)
		overflow = commands._objectFind({"maxResults": 2})
		self.assertIn("maxResults", overflow["truncatedReasons"])
		self.assertEqual(2, commands._serializeObject.call_count)

	def test_objectFindRejectsBooleanRoleBeforeResolvingRoot(self) -> None:
		commands = self._commands()
		commands._resolveObject = mock.Mock()
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"role must be",
		):
			commands._objectFind({"role": True})
		commands._resolveObject.assert_not_called()

	def test_dispatchRejectsRegexSearchBeforeCallingHandler(self) -> None:
		commands = self._commands()
		handler = mock.Mock()
		commands._handlers = {"object.find": handler}
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"Unknown parameters",
		):
			commands.dispatch("object.find", {"query": "(a+)+$", "regex": True})
		handler.assert_not_called()

	def test_objectFindStopsTraversalAfterTheExtraMatch(self) -> None:
		class Node:
			def __init__(self, name: str) -> None:
				self.name = name
				self.firstChild: Node | None = None
				self._next: Node | None = None
				self.nextReads = 0

			@property
			def next(self) -> Node | None:
				self.nextReads += 1
				return self._next

		root = Node("root")
		first = Node("first")
		second = Node("second")
		root.firstChild = first
		first._next = second
		commands = self._commands()
		commands._resolveObject = lambda _ref: root
		commands._serializeObject = mock.Mock(side_effect=lambda obj: {"name": obj.name})
		result = commands._objectFind({"maxResults": 1})
		self.assertEqual(2, result["visited"])
		self.assertEqual(0, first.nextReads)
		self.assertEqual(1, commands._serializeObject.call_count)

	def test_objectFindDeadlineIncludesSerialization(self) -> None:
		commands, _objects = self._findCommands(2)
		clock = [0.0]

		def serialize(obj: Any) -> dict[str, str]:
			clock[0] = 2.0
			return {"name": obj.name}

		commands._serializeObject.side_effect = serialize
		with mock.patch.object(_COMMANDS_MODULE.time, "monotonic", side_effect=lambda: clock[0]):
			result = commands._objectFind({"timeoutMs": 1000})
		self.assertEqual(1, len(result["matches"]))
		self.assertIn("timeout", result["truncatedReasons"])

	def test_objectWaitClampsEachFindToTheRemainingDeadline(self) -> None:
		commands = self._commands()
		commands._operationGeneration = lambda: 0
		commands._remaining = mock.Mock(return_value=0.05)
		commands._objectFind = mock.Mock(return_value={"matches": [{"name": "found"}]})
		commands._callMain = lambda function, **_kwargs: function()
		result = commands._objectWait({"timeout": 1, "timeoutMs": 2500})
		self.assertEqual([{"name": "found"}], result["matches"])
		self.assertEqual(50, commands._objectFind.call_args.args[0]["timeoutMs"])

	def test_objectDetailReadsOptionalPropertiesOnceAndCapturesErrors(self) -> None:
		class TestObject:
			actionCount = 0
			appModule = None
			description = None
			location = None
			name = "test"
			role = None
			states: set[object] = set()
			value = None

			def __init__(self) -> None:
				self.reads = 0

			@property
			def UIAAutomationId(self) -> str:
				self.reads += 1
				return "automation-id"

			@property
			def UIAClassName(self) -> str:
				raise RuntimeError("getter failed")

		commands = self._commands()
		commands._handles = _COMMANDS_MODULE.ObjectHandles()
		obj = TestObject()
		result = commands._serializeObject(obj, detail=True)
		self.assertEqual(1, obj.reads)
		self.assertEqual("automation-id", result["UIAAutomationId"])
		self.assertEqual("RuntimeError: getter failed", result["errors"]["UIAClassName"])

	def test_objectTextReadsOnlyTheRequestedPrefix(self) -> None:
		class TextInfo:
			text = "abcdef"

			def move(self, unit: object, count: int, *, endPoint: str) -> int:
				self.moveCall = (unit, count, endPoint)
				return count

		info = TextInfo()
		obj = SimpleNamespace(makeTextInfo=mock.Mock(return_value=info))
		commands = self._commands()
		commands._resolveObject = lambda _ref: obj
		with (
			mock.patch.object(_COMMANDS_MODULE.textInfos, "POSITION_FIRST", "first", create=True),
			mock.patch.object(_COMMANDS_MODULE.textInfos, "UNIT_CHARACTER", "character", create=True),
		):
			result = commands._objectText({"maxChars": 5})
		obj.makeTextInfo.assert_called_once_with("first")
		self.assertEqual(("character", 6, "end"), info.moveCall)
		self.assertEqual("abcde", result["text"])
		self.assertIsNone(result["totalLength"])
		self.assertTrue(result["truncated"])

	def test_objectSerializationBoundsLargeProviderStrings(self) -> None:
		commands = self._commands()
		commands._handles = _COMMANDS_MODULE.ObjectHandles()
		obj = SimpleNamespace(
			actionCount=0,
			appModule=None,
			description=None,
			location=None,
			name="x" * (_COMMANDS_MODULE.MAX_OBJECT_FIELD_CHARS + 1),
			role=None,
			states=set(),
			value=None,
		)
		result = commands._serializeObject(obj)
		self.assertEqual(_COMMANDS_MODULE.MAX_OBJECT_FIELD_CHARS, len(result["name"]))
		self.assertEqual(
			_COMMANDS_MODULE.MAX_OBJECT_FIELD_CHARS + 1,
			result["truncatedFields"]["name"],
		)

	def test_inputTypeUsesDedicatedBoundedLimit(self) -> None:
		commands = self._commands()
		commands._performInput = mock.Mock()
		with self.assertRaisesRegex(cast(type[Exception], _COMMANDS_MODULE.CommandError), "character limit"):
			commands._inputType({"text": "x" * (_COMMANDS_MODULE.MAX_INPUT_TEXT_CHARS + 1)})
		with self.assertRaisesRegex(cast(type[Exception], _COMMANDS_MODULE.CommandError), "character limit"):
			commands._inputType({"text": "x" * 6000, "count": 2})
		commands._performInput.assert_not_called()

	def test_dispatchRejectsUnknownParametersBeforeSideEffects(self) -> None:
		commands = self._commands()
		handler = mock.Mock()
		commands._handlers = {"nvda.restart": handler}
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"Unknown parameters",
		) as raised:
			commands.dispatch("nvda.restart", {"disableAddon": True})
		self.assertEqual(["disableAddon"], raised.exception.details["unknown"])
		handler.assert_not_called()

	def test_dispatchRejectsAmbiguousScreenshotSource(self) -> None:
		commands = self._commands()
		commands._handlers = {"screen.capture": mock.Mock()}
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"either region or ref",
		):
			commands.dispatch("screen.capture", {"region": {}, "ref": "focus"})

	def test_observeGestureValidatesAllOptionsBeforeInput(self) -> None:
		commands = self._commands()
		commands._operationGeneration = lambda: 0
		commands._waitIdle = mock.Mock()
		commands._inputGesture = mock.Mock()
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"kinds must be",
		):
			commands._observeGesture({"name": "NVDA+t", "kinds": [""]})
		commands._waitIdle.assert_not_called()
		commands._inputGesture.assert_not_called()

	def test_historyKindsRejectsEmptyString(self) -> None:
		commands = self._commands()
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"non-empty strings",
		):
			commands._historyKinds({"kinds": ""})

	def test_addonListRejectsEmptyNameBeforeRefresh(self) -> None:
		commands = self._commands()
		with (
			mock.patch.object(
				_COMMANDS_MODULE.addonHandler,
				"getAvailableAddons",
				create=True,
			) as getAvailableAddons,
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"name must be a non-empty string",
			),
		):
			commands._addonList({"name": ""})
		getAvailableAddons.assert_not_called()

	def test_requestCancellationFlowsThroughOperationContext(self) -> None:
		commands = self._commands()
		commands._stateCondition = threading.Condition()
		commands._operationContext = threading.local()
		commands._generation = 0
		commands._lastCancellationReason = ""
		commands._terminated = False
		commands._isNowLocked = False
		commands._isSecureDesktop = False
		checks = 0

		def cancel() -> None:
			nonlocal checks
			checks += 1
			if checks >= 2:
				raise RuntimeError("request canceled")

		with (
			mock.patch.object(
				_COMMANDS_MODULE.globalVars,
				"appArgs",
				SimpleNamespace(secure=False),
				create=True,
			),
			self.assertRaisesRegex(RuntimeError, "request canceled"),
		):
			commands._runOperation(lambda _params: commands._checkOperation(0), {}, 0, cancel)

	def test_mouseScrollConvertsClicksToWheelDelta(self) -> None:
		commands = self._commands()
		commands._performInput = lambda function, _params, *, result: function() or result
		with (
			mock.patch.object(_COMMANDS_MODULE.winUser, "WHEEL_DELTA", 120, create=True),
			mock.patch.object(
				_COMMANDS_MODULE.mouseHandler,
				"scrollMouseWheel",
				create=True,
			) as scroll,
		):
			commands._mouseScroll({"steps": -2, "vertical": False})
		scroll.assert_called_once_with(-240, isVertical=False)
		with self.assertRaisesRegex(cast(type[Exception], _COMMANDS_MODULE.CommandError), "total step limit"):
			commands._mouseScroll({"steps": 600, "count": 2})

	def test_mouseMoveRequiresBothCoordinates(self) -> None:
		commands = self._commands()
		commands._performInput = mock.Mock()
		with self.assertRaisesRegex(
			cast(type[Exception], _COMMANDS_MODULE.CommandError),
			"y is required",
		):
			commands._mouseMove({"x": 10})
		commands._performInput.assert_not_called()

	def test_screenCaptureRejectsCoercedCoordinates(self) -> None:
		commands = self._commands()
		with (
			mock.patch.dict(sys.modules, {"wx": ModuleType("wx")}),
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"width must be an integer",
			),
		):
			commands._screenCapture(
				{"region": {"left": 0, "top": 0, "width": 1.5, "height": 10}},
			)

	def test_mouseDragReleasesButtonWhenMovementFails(self) -> None:
		commands = self._commands()
		commands._performInput = lambda function, _params, *, result: function() or result
		flags = SimpleNamespace(primaryDown=1, primaryUp=2, secondaryDown=3, secondaryUp=4)
		with (
			mock.patch.object(
				_COMMANDS_MODULE.mouseHandler,
				"getLogicalButtonFlags",
				return_value=flags,
				create=True,
			),
			mock.patch.object(
				_COMMANDS_MODULE.mouseHandler,
				"executeMouseEvent",
				create=True,
			) as execute,
			mock.patch.object(
				_COMMANDS_MODULE.winUser,
				"setCursorPos",
				side_effect=[None, RuntimeError("move failed")],
				create=True,
			),
		):
			with self.assertRaisesRegex(RuntimeError, "move failed"):
				commands._mouseDrag({"fromX": 1, "fromY": 2, "toX": 3, "toY": 4})
		self.assertEqual([mock.call(1, 0, 0), mock.call(2, 0, 0)], execute.call_args_list)

	def test_speechModeCancelsQueuedSpeechBeforeApplyingFinalMode(self) -> None:
		from enum import Enum

		class SpeechMode(Enum):
			talk = 0
			off = 1

		calls: list[tuple[str, object | None]] = []
		commands = self._commands()
		with (
			mock.patch.object(_COMMANDS_MODULE.speech, "SpeechMode", SpeechMode, create=True),
			mock.patch.object(
				_COMMANDS_MODULE.speech,
				"setSpeechMode",
				side_effect=lambda mode: calls.append(("set", mode)),
				create=True,
			),
			mock.patch.object(
				_COMMANDS_MODULE.speech,
				"cancelSpeech",
				side_effect=lambda: calls.append(("cancel", None)),
				create=True,
			),
		):
			commands._speechModeSet({"mode": "off"})
		self.assertEqual(
			[("set", SpeechMode.talk), ("cancel", None), ("set", SpeechMode.off)],
			calls,
		)

	def test_synthSettingRequiresValue(self) -> None:
		commands = self._commands()
		with (
			mock.patch.object(
				_COMMANDS_MODULE.synthDriverHandler,
				"getSynth",
				create=True,
			) as getSynth,
			self.assertRaisesRegex(cast(type[Exception], _COMMANDS_MODULE.CommandError), "value is required"),
		):
			commands._synthSettingSet({"setting": "rate"})
		getSynth.assert_not_called()

	def test_invalidSaveFlagIsRejectedBeforeConfigurationChanges(self) -> None:
		commands = self._commands()
		with (
			mock.patch.object(
				_COMMANDS_MODULE.synthDriverHandler,
				"setSynth",
				create=True,
			) as setSynth,
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"save must be a boolean",
			),
		):
			commands._synthSet({"name": "test", "save": "yes"})
		setSynth.assert_not_called()

		conf = {"speech": {"symbolLevel": 100}}
		with (
			mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"save must be a boolean",
			),
		):
			commands._configSet({"path": "speech.symbolLevel", "value": 200, "save": 1})
		self.assertEqual(100, conf["speech"]["symbolLevel"])

	def test_brailleDisplayListSupportsTheLegacyModuleLayout(self) -> None:
		commands = self._commands()
		braille = _COMMANDS_MODULE.braille
		braille.getDisplayList = lambda: [("legacy", "Legacy display")]
		with mock.patch.object(_COMMANDS_MODULE.importlib, "import_module", side_effect=ImportError):
			result = commands._brailleDisplayList({})
		self.assertEqual([{"name": "legacy", "description": "Legacy display"}], result)

	def test_brailleDisplayListSupportsTheCurrentPackageLayout(self) -> None:
		commands = self._commands()
		displayModule = SimpleNamespace(getDisplayList=lambda: [("current", "Current display")])
		with mock.patch.object(
			_COMMANDS_MODULE.importlib,
			"import_module",
			return_value=displayModule,
		) as importModule:
			result = commands._brailleDisplayList({})
		importModule.assert_called_once_with("braille.display")
		self.assertEqual([{"name": "current", "description": "Current display"}], result)

	def test_logCategoriesAreValidatedBeforeAnyChanges(self) -> None:
		commands = self._commands()
		conf = {"debugLog": {"MSAA": False, "UIA": False}}
		with (
			mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"values must be booleans",
			),
		):
			commands._setLogCategories({"UIA": True, "MSAA": "invalid"})
		self.assertEqual({"MSAA": False, "UIA": False}, conf["debugLog"])

	def test_loggingMutationIsRejectedDuringCapture(self) -> None:
		commands = self._commands()
		commands._logCapture = {"id": "active"}
		conf = {"general": {"loggingLevel": "INFO"}, "debugLog": {"UIA": False}}
		with (
			mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
			mock.patch.object(
				_COMMANDS_MODULE.logging,
				"getLevelNamesMapping",
				return_value={"DEBUG": 10, "INFO": 20},
			),
			self.assertRaisesRegex(
				cast(type[Exception], _COMMANDS_MODULE.CommandError),
				"while a log capture is active",
			),
		):
			commands._logLevelSet({"level": "DEBUG"})
		self.assertEqual("INFO", conf["general"]["loggingLevel"])

	def test_logCapabilitiesFollowTheRunningNvdaVersion(self) -> None:
		commands = self._commands()
		conf = {"debugLog": {"MSAA": False, "UIA": True}}
		with (
			mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
			mock.patch.object(
				_COMMANDS_MODULE.logging,
				"getLevelNamesMapping",
				return_value={"DEBUG": 10, "INFO": 20, "OFF": 100},
			),
		):
			self.assertEqual(["MSAA", "UIA"], commands._debugLogCategories())
			self.assertEqual(["DEBUG", "INFO", "OFF"], commands._logLevels())

	def test_eventCaptureStartsDisabled(self) -> None:
		with (
			mock.patch.object(_COMMANDS_MODULE.Commands, "_querySessionLocked", return_value=False),
			mock.patch.object(_COMMANDS_MODULE.Commands, "_querySecureDesktop", return_value=False),
		):
			commands = _COMMANDS_MODULE.Commands("test")
		self.assertFalse(commands.shouldRecordEvent("gainFocus"))
		self.assertEqual({"include": [], "exclude": ["mouseMove"]}, commands._eventConfiguration())

	def test_logCaptureOverlaysCategoriesAcrossSilentProfileSwitches(self) -> None:
		class Action:
			def __init__(self) -> None:
				self.handlers: list[Any] = []

			def register(self, handler: Any) -> None:
				self.handlers.append(handler)

			def unregister(self, handler: Any) -> None:
				self.handlers.remove(handler)

			def notify(self, **kwargs: Any) -> None:
				for handler in list(self.handlers):
					handler(**kwargs)

		class DebugSection:
			def __init__(self, manager: Any) -> None:
				self.manager = manager
				self._cache: dict[str, bool] = {}

			def __iter__(self) -> Any:
				return iter(self.manager.values)

			def __getitem__(self, name: str) -> bool:
				return self._cache.get(name, self.manager.values[name])

		class RootSection:
			def __init__(self, manager: Any) -> None:
				self.debugLog = DebugSection(manager)

			def dict(self) -> dict[str, object]:
				return {"debugLog": dict(self.debugLog.manager.values)}

		class Conf:
			def __init__(self) -> None:
				self.values = {"MSAA": False, "UIA": False}
				self.rootSection = RootSection(self)
				self.profileSwitchNotifications: list[bool] = []

			def __getitem__(self, name: str) -> Any:
				if name == "debugLog":
					return self.rootSection.debugLog
				if name == "general":
					return {"loggingLevel": "INFO"}
				raise KeyError(name)

			def _handleProfileSwitch(self, shouldNotify: bool = True) -> None:
				self.profileSwitchNotifications.append(shouldNotify)
				self.rootSection = RootSection(self)

		class FakeLog:
			fragmentStart = None

			def markFragmentStart(self) -> bool:
				self.fragmentStart = 1
				return True

		commands = self._commands()
		commands._logCapture = None
		commands._logInfo = lambda: {"captureActive": True}
		conf = Conf()
		postProfileSwitch = Action()
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			logPath = Path(temporaryDirectory) / "nvda.log"
			logPath.write_text("before", encoding="utf-8")
			with (
				mock.patch.object(_COMMANDS_MODULE, "log", FakeLog()),
				mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
				mock.patch.object(
					_COMMANDS_MODULE.config,
					"post_configProfileSwitch",
					postProfileSwitch,
					create=True,
				),
				mock.patch.object(
					_COMMANDS_MODULE.globalVars,
					"appArgs",
					SimpleNamespace(logFileName=str(logPath)),
					create=True,
				),
			):
				capture = commands._logCaptureStart({"categories": {"UIA": True}})
				self.assertFalse(conf.values["UIA"])
				self.assertTrue(conf["debugLog"]["UIA"])

				conf.values = {"MSAA": True, "UIA": False}
				conf._handleProfileSwitch(False)
				self.assertTrue(conf["debugLog"]["UIA"])
				self.assertTrue(conf["debugLog"]["MSAA"])

				commands._logCaptureCancel({"captureId": capture["captureId"]})
				self.assertFalse(conf["debugLog"]["UIA"])
				self.assertTrue(conf["debugLog"]["MSAA"])
				self.assertNotIn("_handleProfileSwitch", vars(conf))

				capture = commands._logCaptureStart({"categories": {"UIA": True}})
				nvdaCliWrapper = conf._handleProfileSwitch

				def externalWrapper(shouldNotify: bool = True) -> Any:
					return nvdaCliWrapper(shouldNotify)

				conf._handleProfileSwitch = externalWrapper
				commands._logCaptureCancel({"captureId": capture["captureId"]})
				conf._handleProfileSwitch(True)
				self.assertTrue(conf.profileSwitchNotifications[-1])

	def test_configurationResetCancelsLevelOnlyCapture(self) -> None:
		class FakeLog:
			fragmentStart = None

			def markFragmentStart(self) -> bool:
				self.fragmentStart = 1
				return True

		commands = self._commands()
		commands._logCapture = None
		commands._logInfo = lambda: {"captureActive": True}
		rootLogger = SimpleNamespace(setLevel=mock.Mock())
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			logPath = Path(temporaryDirectory) / "nvda.log"
			logPath.write_text("before", encoding="utf-8")
			with (
				mock.patch.object(_COMMANDS_MODULE, "log", FakeLog()),
				mock.patch.object(
					_COMMANDS_MODULE.config,
					"conf",
					{"debugLog": {}, "general": {"loggingLevel": "INFO"}},
					create=True,
				),
				mock.patch.object(
					_COMMANDS_MODULE.globalVars,
					"appArgs",
					SimpleNamespace(logFileName=str(logPath)),
					create=True,
				),
				mock.patch.object(
					_COMMANDS_MODULE.logging,
					"getLevelNamesMapping",
					return_value={"DEBUG": 10, "INFO": 20},
				),
				mock.patch.object(_COMMANDS_MODULE.logging, "getLogger", return_value=rootLogger),
				mock.patch.object(
					_COMMANDS_MODULE.logHandler,
					"isLogLevelForced",
					return_value=False,
					create=True,
				),
				mock.patch.object(
					_COMMANDS_MODULE.logHandler,
					"setLogLevelFromConfig",
					create=True,
				) as restoreLevel,
			):
				commands._logCaptureStart({"level": "DEBUG"})
				commands.handleConfigReset(factoryDefaults=False)
			self.assertIsNone(commands._logCapture)
			rootLogger.setLevel.assert_called_once_with(10)
			restoreLevel.assert_called_once()

	def test_logCapturePreservesNativeFragmentMarker(self) -> None:
		class FakeLog:
			fragmentStart = 41

			def markFragmentStart(self) -> bool:
				self.fragmentStart = 100
				return True

		commands = self._commands()
		commands._logCapture = None
		commands._logInfo = lambda: {"active": True}
		commands._callMain = lambda function, **_kwargs: function()
		commands._operationGeneration = lambda: 0
		commands._checkOperation = lambda _generation: None
		fakeLog = FakeLog()
		conf = {
			"general": {"loggingLevel": "INFO"},
			"debugLog": {"MSAA": False, "UIA": False},
		}
		with tempfile.TemporaryDirectory() as temporaryDirectory:
			logPath = Path(temporaryDirectory) / "nvda.log"
			logPath.write_text("before\n", encoding="utf-8")
			appArgs = SimpleNamespace(logFileName=str(logPath))
			with (
				mock.patch.object(_COMMANDS_MODULE, "log", fakeLog),
				mock.patch.object(_COMMANDS_MODULE.config, "conf", conf, create=True),
				mock.patch.object(_COMMANDS_MODULE.globalVars, "appArgs", appArgs, create=True),
				mock.patch.object(
					_COMMANDS_MODULE.logHandler,
					"setLogLevelFromConfig",
					create=True,
				),
			):
				capture = commands._logCaptureStart({})
				self.assertEqual(41, fakeLog.fragmentStart)
				capturedText = "x" * (64 * 1024 - 1) + "你tail"
				with logPath.open("a", encoding="utf-8") as stream:
					stream.write(capturedText)
				fakeLog.fragmentStart = 77
				result = commands._logCaptureStop({"captureId": capture["captureId"], "maxBytes": 7})
				self.assertEqual("你tail", result["text"])
				self.assertEqual(len(capturedText.encode("utf-8")), result["bytes"])
				self.assertEqual(7, result["returnedBytes"])
				self.assertTrue(result["truncated"])
				self.assertEqual(77, fakeLog.fragmentStart)

				commands._logCaptureStart({})
				fakeLog.fragmentStart = 88
				commands._logCaptureCancel({})
				self.assertEqual(88, fakeLog.fragmentStart)

	def test_unsafePythonFunctionsCanUseProvidedNvdaGlobals(self) -> None:
		commands = self._commands()
		focus = object()
		with (
			mock.patch.object(_COMMANDS_MODULE.api, "getFocusObject", return_value=focus, create=True),
			mock.patch.object(_COMMANDS_MODULE.api, "getForegroundObject", return_value=None, create=True),
			mock.patch.object(_COMMANDS_MODULE.api, "getNavigatorObject", return_value=None, create=True),
		):
			result = commands._unsafePython(
				{
					"mode": "exec",
					"code": "def getFocus():\n\treturn api.getFocusObject()\nresult = getFocus() is focus",
				},
			)
		self.assertIs(True, result["result"])

	def test_addonRemoveCancelsPendingUpgradeBeforeRemovingInstalledVersion(self) -> None:
		order = mock.Mock()
		pending = SimpleNamespace(
			name="example",
			version="2.0.0",
			isInstalled=False,
			isPendingInstall=True,
			requestRemove=order.pending,
		)
		installed = SimpleNamespace(
			name="example",
			version="1.0.0",
			isInstalled=True,
			isPendingInstall=False,
			requestRemove=order.installed,
		)
		commands = self._commands()
		with mock.patch.object(
			_COMMANDS_MODULE.addonHandler,
			"getAvailableAddons",
			side_effect=[[pending, installed], [installed]],
			create=True,
		):
			result = commands._addonRemove({"name": "example"})
		self.assertEqual([mock.call.pending(), mock.call.installed()], order.mock_calls)
		self.assertEqual(["2.0.0"], result["canceledPendingVersions"])
		self.assertEqual(["1.0.0"], result["pendingRemoveVersions"])
		self.assertTrue(result["requiresRestart"])


if __name__ == "__main__":
	unittest.main()
