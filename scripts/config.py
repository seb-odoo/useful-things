import importlib.util
import pathlib


def _load_machine_config():
    """devcontainer/config.py, under another name than this module."""
    path = pathlib.Path(__file__).resolve().parents[1] / "devcontainer" / "config.py"
    spec = importlib.util.spec_from_file_location("odoo_dev_config", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MACHINE = _load_machine_config()
_CONFIG = _MACHINE.load()
node_modules_key = _MACHINE.node_modules_key
_ROOT = _CONFIG["REPO_ROOT"]
BUNDLE_SUFFIX = _CONFIG["BUNDLE_SUFFIX"]
DECK_WINDOW = _CONFIG.get("DECK_WINDOW")
HOST_BOX = _CONFIG.get("HOST_BOX")
HOST_FOLDER = _CONFIG.get("BUNDLE_CTL_HOST_FOLDER")
HOST_PROJECT = _CONFIG["HOST_PROJECT"]
REPO_ROOT = _ROOT
folder_by_repo = {
    "design-themes": f"{_ROOT}/design-themes",
    "documentation": f"{_ROOT}/documentation",
    "enterprise": f"{_ROOT}/enterprise",
    "o-sfu": f"{_ROOT}/o-sfu",
    "o-spreadsheet": f"{_ROOT}/o-spreadsheet",
    "odoo": f"{_ROOT}/odoo",
    "owl": f"{_ROOT}/owl",
    "runbot": f"{_ROOT}/runbot",
    "sfu": f"{_ROOT}/sfu",
    "upgrade-util": f"{_ROOT}/upgrade-util",
    "upgrade": f"{_ROOT}/upgrade",
}
remote_by_repo = {
    "design-themes": "odoo",
    "documentation": "odoo",
    "enterprise": "odoo",
    "o-sfu": "origin",
    "o-spreadsheet": "origin",
    "odoo": "odoo",
    "owl": "origin",
    "runbot": "odoo",
    "sfu": "origin",
    "upgrade-util": "odoo",
    "upgrade": "odoo",
}
remote_dev_by_repo = {
    "design-themes": "odoo-dev",
    "documentation": "odoo-dev",
    "enterprise": "odoo-dev",
    "o-sfu": "origin",
    "o-spreadsheet": "origin",
    "odoo": "odoo-dev",
    "owl": _CONFIG["OWL_DEV_REMOTE"],
    "runbot": "odoo-dev",
    "sfu": "origin",
    "upgrade-util": "odoo-dev",
    "upgrade": "odoo-dev",
}
fixed_base_by_repo = {
    "o-sfu": "master",
    "owl": "master",
    "runbot": "19.0",
    "sfu": "master",
    "upgrade-util": "master",
    "upgrade": "master",
}
BUNDLE_DB_CONTAINER = f"{_CONFIG['SHARE_ROOT']}/bundle-db"
CLAUDE_CONFIG_CONTAINER = f"{_CONFIG['CACHE_ROOT']}/devcontainer/claude-config"
# The transcripts of each bundle, a folder per bundle (devcontainer/README.md, "Claude").
TRANSCRIPTS_CONTAINER = f"{_CONFIG['SHARE_ROOT']}/claude-transcripts"
EXTENSIONS_CONTAINER = f"{_CONFIG['CACHE_ROOT']}/devcontainer/vscode-extensions"
FILESTORE_CONTAINER = f"{_CONFIG['SHARE_ROOT']}/Odoo/filestore"
OPTIONAL_REPOS = ("design-themes", "documentation", "o-sfu", "o-spreadsheet", "runbot")
STATE_ROOT = _CONFIG["STATE_ROOT"]
DELETING = f"{STATE_ROOT}/bundle-ctl/deleting"
WORKTREE_CONTAINER = _CONFIG["WORKTREE_ROOT"]
STICKY_BUNDLES = [
    "master",
    "saas-20.1",
    "20.0",
    "saas-19.4",
    "saas-19.3",
    "saas-19.2",
    "saas-19.1",
    "19.0",
    "saas-18.4",
    "saas-18.3",
    "saas-18.2",
    "18.0",
    "17.0",
    "16.0",
]
