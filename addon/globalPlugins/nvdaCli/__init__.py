"""NVDA global plugin entry point for NVDACli."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import addonHandler
import buildVersion
import config
import core
import globalPluginHandler
import globalVars
from logHandler import log
import nvwave
from speech import extensions as speechExtensions
import synthDriverHandler
import tones
from utils import security
from winAPI import secureDesktop

try:
	from braille import extensions as brailleExtensions
except ImportError:
	# NVDA 2026.1 exposes pre_writeCells directly from the braille module.
	import braille as brailleExtensions

from .commands import Commands
from .server import BridgeServer


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Start the local bridge and observe NVDA output."""

	def __init__(self) -> None:
		super().__init__()
		try:
			addon = addonHandler.getCodeAddon(GlobalPlugin)
		except addonHandler.AddonError:
			addon = None
		addonVersion = addon.version if addon is not None else "unknown"
		self._commands = Commands(addonVersion)
		self._subscriptions: list[tuple[Any, Callable[..., Any]]] = []
		self._server: BridgeServer | None = None
		self._terminating = False
		self._metadata = {
			"addon": "nvdaCli",
			"addonVersion": addonVersion,
			"configPath": str(globalVars.appArgs.configPath),
			"nvdaVersion": buildVersion.version,
		}
		try:
			self._registerObservers()
			if self._commands.isRestricted:
				log.warning("NVDACli bridge is disabled on a secure or locked desktop")
			else:
				self._startBridge()
		except Exception:
			self._cleanup()
			raise

	def __getattr__(self, name: str) -> Any:
		if not name.startswith("event_"):
			raise AttributeError(name)
		eventName = name.removeprefix("event_")

		def handler(obj: Any, nextHandler: Callable[[], None], **kwargs: Any) -> None:
			try:
				commands = self.__dict__.get("_commands")
				if commands is not None:
					commands.recordEvent(eventName, obj, kwargs)
			finally:
				nextHandler()

		setattr(self, name, handler)
		return handler

	def terminate(self) -> None:
		self._cleanup()
		super().terminate()

	def _register(self, extensionPoint: Any, handler: Callable[..., Any]) -> None:
		extensionPoint.register(handler)
		self._subscriptions.append((extensionPoint, handler))

	def _registerObservers(self) -> None:
		self._register(speechExtensions.pre_speech, self._commands.recordSpeechAttempt)
		self._register(speechExtensions.pre_speechQueued, self._commands.recordSpeechQueued)
		self._register(speechExtensions.speechCanceled, self._commands.recordSpeechCanceled)
		self._register(speechExtensions.post_speechPaused, self._commands.recordSpeechPaused)
		self._register(synthDriverHandler.pre_synthSpeak, self._commands.recordSynthSpeak)
		self._register(synthDriverHandler.synthDoneSpeaking, self._commands.recordSynthDone)
		self._register(brailleExtensions.pre_writeCells, self._commands.recordBraille)
		self._register(tones.decide_beep, self._commands.recordBeep)
		self._register(nvwave.decide_playWaveFile, self._commands.recordWave)
		self._register(config.pre_configReset, self._commands.handleConfigReset)
		self._register(core.postNvdaStartup, self._onStartup)
		self._register(security.post_sessionLockStateChanged, self._onSessionLockStateChanged)
		self._register(secureDesktop.post_secureDesktopStateChange, self._onSecureDesktopStateChanged)

	def _onStartup(self, **kwargs: Any) -> None:
		self._commands.recordLifecycle("nvdaStartup", kwargs)

	def _onSessionLockStateChanged(self, isNowLocked: bool) -> None:
		self._applySecurityState(isNowLocked=isNowLocked)

	def _onSecureDesktopStateChanged(self, isSecureDesktop: bool) -> None:
		self._applySecurityState(isSecureDesktop=isSecureDesktop)

	def _applySecurityState(
		self,
		*,
		isNowLocked: bool | None = None,
		isSecureDesktop: bool | None = None,
	) -> None:
		restricted = self._commands.updateSecurityState(
			isNowLocked=isNowLocked,
			isSecureDesktop=isSecureDesktop,
		)
		if self._terminating:
			return
		try:
			if restricted:
				self._stopBridge()
				log.info("NVDACli bridge stopped on a secure or locked desktop")
			else:
				self._startBridge()
				self._commands.recordLifecycle(
					"securityStateChanged",
					{
						"isNowLocked": isNowLocked,
						"isSecureDesktop": isSecureDesktop,
					},
				)
		except Exception:
			log.exception("Failed to update the NVDACli bridge for a security state change")

	def _startBridge(self) -> None:
		if self._terminating or self._commands.isRestricted or self._server is not None:
			return
		server = BridgeServer(self._commands.dispatch, self._metadata)
		server.start()
		self._server = server
		self._commands.recordLifecycle("bridgeStarted")

	def _stopBridge(self) -> None:
		server, self._server = self._server, None
		if server is not None:
			server.stop()

	def _cleanup(self) -> None:
		self._terminating = True
		try:
			self._commands.shutdown()
		except Exception:
			log.exception("Failed to clear NVDACli state during shutdown")
		try:
			self._stopBridge()
		except Exception:
			log.exception("Failed to stop the NVDACli bridge")
		for extensionPoint, handler in reversed(self._subscriptions):
			try:
				extensionPoint.unregister(handler)
			except Exception:
				log.exception("Failed to unregister an NVDACli observer")
		self._subscriptions.clear()
