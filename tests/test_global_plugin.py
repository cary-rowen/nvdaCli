"""Compatibility smoke tests for the NVDA global plugin entry point."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock


_PLUGIN = Path(__file__).parents[1] / "addon" / "globalPlugins" / "nvdaCli" / "__init__.py"


def _loadGlobalPlugin(name: str, braille: ModuleType) -> ModuleType:
	globalPluginHandler = ModuleType("globalPluginHandler")
	globalPluginHandler.GlobalPlugin = type("GlobalPlugin", (), {})
	addonHandler = ModuleType("addonHandler")
	addonHandler.AddonError = type("AddonError", (Exception,), {})
	speech = ModuleType("speech")
	speech.extensions = ModuleType("speech.extensions")
	utils = ModuleType("utils")
	utils.security = ModuleType("utils.security")
	winAPI = ModuleType("winAPI")
	winAPI.secureDesktop = ModuleType("winAPI.secureDesktop")
	commands = ModuleType(f"{name}.commands")
	commands.Commands = type("Commands", (), {})
	server = ModuleType(f"{name}.server")
	server.BridgeServer = type("BridgeServer", (), {})
	logHandler = ModuleType("logHandler")
	logHandler.log = SimpleNamespace()
	spec = importlib.util.spec_from_file_location(name, _PLUGIN, submodule_search_locations=[])
	if spec is None or spec.loader is None:
		raise RuntimeError(f"Unable to load {_PLUGIN}")
	module = importlib.util.module_from_spec(spec)
	stubs = {
		name: module,
		"addonHandler": addonHandler,
		"braille": braille,
		"buildVersion": ModuleType("buildVersion"),
		"config": ModuleType("config"),
		"core": ModuleType("core"),
		"globalPluginHandler": globalPluginHandler,
		"globalVars": ModuleType("globalVars"),
		"logHandler": logHandler,
		"nvwave": ModuleType("nvwave"),
		"speech": speech,
		"synthDriverHandler": ModuleType("synthDriverHandler"),
		"tones": ModuleType("tones"),
		"utils": utils,
		"winAPI": winAPI,
		f"{name}.commands": commands,
		f"{name}.server": server,
	}
	with mock.patch.dict(sys.modules, stubs):
		spec.loader.exec_module(module)
	return module


class GlobalPluginCompatibilityTests(unittest.TestCase):
	def test_legacyBrailleModuleLayout(self) -> None:
		braille = ModuleType("braille")
		braille.pre_writeCells = object()
		module = _loadGlobalPlugin("nvdacli_legacy_import", braille)
		self.assertIs(braille, module.brailleExtensions)

	def test_currentBraillePackageLayout(self) -> None:
		braille = ModuleType("braille")
		extensions = ModuleType("braille.extensions")
		extensions.pre_writeCells = object()
		braille.extensions = extensions
		module = _loadGlobalPlugin("nvdacli_current_import", braille)
		self.assertIs(extensions, module.brailleExtensions)


if __name__ == "__main__":
	unittest.main()
