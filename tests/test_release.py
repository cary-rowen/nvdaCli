"""Release metadata contract tests."""

from __future__ import annotations

import ast
import json
import re
import tomllib
import unittest
from pathlib import Path

import yaml


_ROOT = Path(__file__).parents[1]


class ReleaseMetadataTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		buildVars = (_ROOT / "buildVars.py").read_text(encoding="utf-8")
		versionMatch = re.search(r'^\s*addon_version="([^"]+)"', buildVars, re.MULTILINE)
		if versionMatch is None:
			raise AssertionError("buildVars.py does not define addon_version")
		cls.version = versionMatch.group(1)
		cls.project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
		cls.plugin = json.loads(
			(_ROOT / "plugins" / "nvda-cli" / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"),
		)
		cls.marketplace = json.loads(
			(_ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8"),
		)

	def test_public_versionsMatch(self) -> None:
		self.assertEqual(self.version, self.project["project"]["version"])
		self.assertEqual(self.version, self.plugin["version"])
		client = (_ROOT / "plugins" / "nvda-cli" / "scripts" / "nvdacli.py").read_text(encoding="utf-8")
		self.assertRegex(client, rf'(?m)^__version__ = "{re.escape(self.version)}"$')
		changelog = (_ROOT / "changelog.md").read_text(encoding="utf-8")
		self.assertRegex(changelog, rf"(?m)^## {re.escape(self.version)}$")
		methods = (
			_ROOT / "plugins" / "nvda-cli" / "skills" / "nvda-addon-qa" / "references" / "methods.md"
		).read_text(encoding="utf-8")
		self.assertTrue(methods.startswith(f"# NVDACli {self.version} method reference\n"))

	def test_methodReferenceCoversPublicRpcSurface(self) -> None:
		commandsSource = (_ROOT / "addon" / "globalPlugins" / "nvdaCli" / "commands.py").read_text(
			encoding="utf-8",
		)
		module = ast.parse(commandsSource)
		methodParams = next(
			node
			for node in module.body
			if isinstance(node, ast.AnnAssign)
			and isinstance(node.target, ast.Name)
			and node.target.id == "METHOD_PARAMS"
		)
		self.assertIsInstance(methodParams.value, ast.Dict)
		methodNames = [
			key.value
			for key in methodParams.value.keys
			if isinstance(key, ast.Constant) and isinstance(key.value, str)
		]
		self.assertEqual(len(methodNames), len(set(methodNames)))

		methods = (
			_ROOT / "plugins" / "nvda-cli" / "skills" / "nvda-addon-qa" / "references" / "methods.md"
		).read_text(encoding="utf-8")
		documented = [line.split("`", 2)[1] for line in methods.splitlines() if line.startswith("| `")]
		self.assertEqual(len(documented), len(set(documented)))
		localMethods = {"discover", "wait-ready", "restart-ready"}
		self.assertEqual(set(methodNames), set(documented) - localMethods)

	def test_marketplaceUsesPublicIdentity(self) -> None:
		self.assertEqual("nvdacli", self.marketplace["name"])
		self.assertEqual("NVDACli", self.marketplace["interface"]["displayName"])
		entries = [entry for entry in self.marketplace["plugins"] if entry["name"] == self.plugin["name"]]
		self.assertEqual(1, len(entries))
		self.assertEqual(
			{"source": "local", "path": "./plugins/nvda-cli"},
			entries[0]["source"],
		)
		self.assertEqual(
			{"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
			entries[0]["policy"],
		)
		self.assertEqual("Developer Tools", entries[0]["category"])

	def test_codexPluginManifestContract(self) -> None:
		pluginRoot = _ROOT / "plugins" / "nvda-cli"
		self.assertEqual(pluginRoot.name, self.plugin["name"])
		self.assertEqual(
			{
				"name",
				"version",
				"description",
				"author",
				"homepage",
				"repository",
				"license",
				"keywords",
				"skills",
				"interface",
			},
			set(self.plugin),
		)
		self.assertRegex(self.plugin["name"], r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
		self.assertRegex(self.plugin["version"], r"^\d+\.\d+\.\d+$")
		self.assertEqual("./skills/", self.plugin["skills"])
		for field in ("description", "homepage", "repository", "license"):
			self.assertIsInstance(self.plugin[field], str)
			self.assertTrue(self.plugin[field].strip())
		self.assertEqual({"name", "email", "url"}, set(self.plugin["author"]))
		self.assertTrue(all(isinstance(value, str) and value.strip() for value in self.plugin["keywords"]))

		interface = self.plugin["interface"]
		self.assertEqual(
			{
				"displayName",
				"shortDescription",
				"longDescription",
				"developerName",
				"category",
				"capabilities",
				"websiteURL",
				"defaultPrompt",
			},
			set(interface),
		)
		for field in (
			"displayName",
			"shortDescription",
			"longDescription",
			"developerName",
			"category",
			"websiteURL",
		):
			self.assertIsInstance(interface[field], str)
			self.assertTrue(interface[field].strip())
		for field in ("capabilities", "defaultPrompt"):
			self.assertTrue(interface[field])
			self.assertTrue(all(isinstance(value, str) and value.strip() for value in interface[field]))

	def test_codexSkillManifestContract(self) -> None:
		skillRoot = _ROOT / "plugins" / "nvda-cli" / "skills" / "nvda-addon-qa"
		contents = (skillRoot / "SKILL.md").read_text(encoding="utf-8")
		self.assertTrue(contents.startswith("---\n"))
		frontmatterEnd = contents.find("\n---\n", 4)
		self.assertGreater(frontmatterEnd, 4)
		frontmatter = yaml.safe_load(contents[4:frontmatterEnd])
		self.assertEqual({"name", "description"}, set(frontmatter))
		self.assertEqual(skillRoot.name, frontmatter["name"])
		self.assertRegex(frontmatter["name"], r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
		self.assertLessEqual(len(frontmatter["name"]), 64)
		self.assertIsInstance(frontmatter["description"], str)
		self.assertTrue(frontmatter["description"].strip())
		self.assertLessEqual(len(frontmatter["description"]), 1024)
		self.assertNotRegex(frontmatter["description"], r"[<>]")

		agent = yaml.safe_load((skillRoot / "agents" / "openai.yaml").read_text(encoding="utf-8"))
		self.assertEqual({"interface"}, set(agent))
		self.assertEqual(
			{"display_name", "short_description", "default_prompt"},
			set(agent["interface"]),
		)
		for value in agent["interface"].values():
			self.assertIsInstance(value, str)
			self.assertTrue(value.strip())
		self.assertIn("$nvda-addon-qa", agent["interface"]["default_prompt"])

	def test_codexPluginContainsRequiredFiles(self) -> None:
		pluginRoot = _ROOT / "plugins" / "nvda-cli"
		for relativePath in (
			".codex-plugin/plugin.json",
			"scripts/nvdacli.py",
			"skills/nvda-addon-qa/SKILL.md",
			"skills/nvda-addon-qa/agents/openai.yaml",
			"skills/nvda-addon-qa/references/methods.md",
		):
			with self.subTest(path=relativePath):
				self.assertTrue((pluginRoot / relativePath).is_file())


if __name__ == "__main__":
	unittest.main()
