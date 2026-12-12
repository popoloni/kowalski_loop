"""Native single-model adapters for the measured 16 GB shortlist.

These intentionally do not inherit the legacy 64 GB stability/cache presets.
No downloads, sysctl changes, draft models, or automatic provider fallbacks.
"""
from pathlib import Path
import json
from .base import InferenceBackend


class PackedBonsaiBackend(InferenceBackend):
    def build_serve_cmd(self):
        return [
            str(Path(self.cfg['runtime_python']).expanduser()), '-m', 'mlx_lm.server',
            '--model', str(Path(self.model_target()).expanduser()),
            '--host', self.serve_host(), '--port', str(self.serve_port()),
            '--temp', str(self.cfg.get('temp', 0.7)), '--top-p', str(self.cfg.get('top_p', 0.95)), '--top-k', str(self.cfg.get('top_k', 20)),
            '--max-tokens', str(self.cfg.get('max_tokens', 1024)),
            '--chat-template-args', json.dumps({'enable_thinking': False}),
            '--prompt-concurrency', '1', '--decode-concurrency', '1',
            '--prefill-step-size', str(self.cfg.get('prefill_step_size', 128)), '--prompt-cache-size', str(self.cfg.get('prompt_cache_entries', 1)),
        ]


class LlamaCppIQ2Backend(InferenceBackend):
    def build_serve_cmd(self):
        return [
            str(Path(self.cfg['runtime_executable']).expanduser()),
            '-m', str(Path(self.model_target()).expanduser()),
            '--host', self.serve_host(), '--port', str(self.serve_port()),
            *(['--fit','off'] if self.cfg.get('_bounded_profile') else []), '--alias', self.cfg.get('api_model', self.model_name), '-ngl', 'all' if self.cfg.get('_bounded_profile') else 'auto', '-fa', 'on',
            '-c', str(self.cfg.get('context_window', 4096)), '-np', '1',
            '--jinja', '--temp', str(self.cfg.get('temp', 0.7)), '--top-p', str(self.cfg.get('top_p', 0.8)), '--top-k', str(self.cfg.get('top_k', 20)),
            '--min-p', '0', '--presence-penalty', str(self.cfg.get('presence_penalty', 1.5)), '--repeat-penalty', str(self.cfg.get('repeat_penalty', 1.0)),
            '--chat-template-kwargs', json.dumps({'enable_thinking': False, 'preserve_thinking': False}),
            '-b', str(self.cfg.get('prefill_step_size', 128)), '-ub', str(self.cfg.get('prefill_step_size', 128)), '--offline', '--cache-ram', str(self.cfg.get('host_cache_mib', 256)),
        ]
