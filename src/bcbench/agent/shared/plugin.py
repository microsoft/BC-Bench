import json
import logging
import shutil
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path

from bcbench_core.exceptions import AgentError
from bcbench_core.filesystem import remove_tree

from bcbench.types import AgentConfig, PluginConfig

logger = logging.getLogger(__name__)

# Where both Copilot CLI and Claude Code look for a plugin's manifest
PLUGIN_MANIFEST = Path(".claude-plugin") / "plugin.json"


def write_agent_plugin(plugin_root: Path, folder: str, manifest: Mapping[str, object], files: Mapping[str, object]) -> Path:
    """Write a plugin folder and return its path.

    Args:
        plugin_root: Directory holding generated and cloned plugins, outside the repo under evaluation.
        folder: Directory name under the plugin root.
        manifest: Manifest written to ``.claude-plugin/plugin.json``.
        files: Plugin-relative paths mapped to JSON-serializable content.

    Returns:
        The plugin directory path for ``--plugin-dir``.
    """
    plugin_dir: Path = plugin_root / folder

    (plugin_dir / PLUGIN_MANIFEST.parent).mkdir(parents=True, exist_ok=True)
    (plugin_dir / PLUGIN_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    for rel_path, content in files.items():
        target: Path = plugin_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content, indent=2), encoding="utf-8")

    logger.info(f"Wrote agent plugin '{folder}': {plugin_dir}")
    return plugin_dir


def remove_agent_plugin(plugin_root: Path, folder: str) -> None:
    plugin_dir = plugin_root / folder
    if plugin_dir.exists():
        shutil.rmtree(plugin_dir)
        logger.info(f"Removed stale agent plugin '{folder}': {plugin_dir}")


def resolve_config_plugins(agent_config: AgentConfig, plugin_root: Path, *, allow_copilot_manifest: bool = False) -> list[tuple[PluginConfig, Path]]:
    """Resolve the config's enabled plugin entries to loadable plugin folders.

    A plugin is either `local` (an absolute path on this machine) or `github` (cloned from its repo
    at a pinned revision into the plugin root).

    Resolved folders are handed to the CLI as ``--plugin-dir`` and so are loaded for a single session only.

    Args:
        agent_config: Parsed `config.yaml`.
        plugin_root: Directory GitHub plugins are cloned into, outside the repo under evaluation.
        allow_copilot_manifest: Also accept a root ``plugin.json`` - a layout only Copilot CLI loads.

    Returns:
        Each enabled plugin, in config order, paired with the folder it resolved to.

    Raises:
        AgentError: If two enabled plugins share a name, or a plugin does not resolve to a folder
            holding a plugin manifest.
    """
    plugins = [PluginConfig.model_validate(entry) for entry in agent_config.plugins if entry.get("enabled", False)]

    # A GitHub plugin clones into ``<plugin_root>/<name>`` and every plugin is recorded as
    # ``<name>@<revision|source>``, so two enabled plugins sharing a name would clobber each other's
    # clone and collide on their record. There is no reason to enable the same-named plugin twice, so
    # reject duplicate names up front.
    names = [plugin.name for plugin in plugins]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise AgentError(f"Duplicate plugin name(s) among enabled plugins: {', '.join(duplicates)}")

    return [(plugin, _resolve_plugin(plugin, plugin_root, allow_copilot_manifest)) for plugin in plugins]


def _has_plugin_manifest(plugin_dir: Path, allow_copilot_manifest: bool) -> bool:
    """True if the folder holds a plugin manifest in a location the target agent can load.

    Claude Code loads only ``.claude-plugin/plugin.json``. GitHub Copilot CLI loads that layout too
    but also accepts a ``plugin.json`` at the plugin root, so a root-only manifest is honored only
    when ``allow_copilot_manifest`` is set (Copilot runs) - never for a Claude run, which would otherwise
    forward the plugin via ``--plugin-dir`` only for Claude to ignore it.
    """
    if (plugin_dir / PLUGIN_MANIFEST).is_file():
        return True
    return allow_copilot_manifest and (plugin_dir / PLUGIN_MANIFEST.name).is_file()


def _resolve_plugin(plugin: PluginConfig, plugin_root: Path, allow_copilot_manifest: bool) -> Path:
    match plugin.source:
        case "local":
            plugin_dir = Path(plugin.path).expanduser().resolve()
        case "github":
            clone_dir: Path = _clone_dir(plugin, plugin_root)
            _fetch_with_retries(str(plugin.repo), str(plugin.revision), clone_dir)
            plugin_dir = _plugin_dir_in_clone(clone_dir, plugin)

    if not _has_plugin_manifest(plugin_dir, allow_copilot_manifest):
        nested: Path = plugin_dir / PLUGIN_MANIFEST
        locations: str = f"{nested} or {plugin_dir / PLUGIN_MANIFEST.name}" if allow_copilot_manifest else str(nested)
        raise AgentError(f"Plugin '{plugin.name}' has no manifest at {locations}")

    logger.info(f"Loading plugin {plugin.record} from {plugin_dir}")
    return plugin_dir


def fetch_github_revision(repo: str, revision: str, destination: Path) -> None:
    """Check out `revision` of the public GitHub repository `repo` into `destination`, replacing it.

    Fetches anonymously over HTTPS with plain git, so evaluation agents need neither the GitHub CLI nor a token.
    """
    logger.info(f"Fetching {repo} @ {revision} into {destination}")
    if destination.exists():
        remove_tree(destination)
    destination.mkdir(parents=True)
    for args in (["init", "--quiet"], ["fetch", "--quiet", "--depth=1", f"https://github.com/{repo}.git", revision], ["checkout", "--quiet", "FETCH_HEAD"]):
        try:
            subprocess.run(["git", "-C", str(destination), *args], capture_output=True, encoding="utf-8", check=True)
        except subprocess.CalledProcessError as e:
            logger.exception(f"git {args[0]} of {repo} @ {revision} failed: {e.stderr}")
            raise


def _fetch_with_retries(repo: str, revision: str, clone_dir: Path, attempts: int = 3) -> None:
    # A network blip while fetching would otherwise fail the whole entry before the agent runs
    for attempt in range(1, attempts + 1):
        try:
            fetch_github_revision(repo, revision, clone_dir)
        except subprocess.CalledProcessError:
            if attempt == attempts:
                raise
            logger.warning(f"Fetching {repo} failed (attempt {attempt} of {attempts}); retrying")
            time.sleep(5 * attempt)
        else:
            return


def _clone_dir(plugin: PluginConfig, plugin_root: Path) -> Path:
    """Resolve the clone destination, rejecting names that escape the plugin root."""
    root: Path = plugin_root.resolve()
    clone_dir: Path = (root / plugin.name).resolve()
    if clone_dir.parent != root:
        raise AgentError(f"Plugin '{plugin.name}': name must be a single directory directly under {root}")
    return clone_dir


def _plugin_dir_in_clone(clone_dir: Path, plugin: PluginConfig) -> Path:
    """Resolve the plugin folder inside its clone, rejecting paths that escape the clone."""
    plugin_dir: Path = (clone_dir / plugin.path).resolve()
    if not plugin_dir.is_relative_to(clone_dir):
        raise AgentError(f"Plugin '{plugin.name}': path '{plugin.path}' resolves outside its clone at {clone_dir}")
    return plugin_dir
