"""Internal compatibility view; the sole source is llmstack_config.json."""
from pathlib import Path
import os
import secrets
from .common import LocalError
from llmstack.managed_config import CHOICES, load_config, default_config, write_config
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / 'llmstack_config.json'


def create_config(path, lab, llama):
    content = default_config(lab, llama)
    write_config(path, content, exclusive=True)
    return content


def key_file(cfg) -> Path:
    return Path(cfg['state_dir']) / 'gateway.key'


def get_key(cfg, *, create=False) -> str:
    path = key_file(cfg)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise LocalError('Refusing symlinked gateway key.')
    if not path.exists() and create:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_hex(32) + '\n')
    try:
        key = path.read_text().strip()
    except OSError as e:
        raise LocalError('Gateway key missing. Start Kowalski normally first.') from e
    if len(key) < 32 or any(c.isspace() for c in key):
        raise LocalError('Invalid gateway key.')
    if path.stat().st_mode & 0o077:
        raise LocalError(f'Key is accessible by other users. Run chmod 600 {path}')
    return key
