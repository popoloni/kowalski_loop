"""Adapter for an explicitly selected, externally owned oMLX service."""
from .base import InferenceBackend
from llmstack.m4.common import LocalError
from llmstack.omlx import validate_model
from urllib.parse import urlsplit


class OMLXBackend(InferenceBackend):
    def __init__(self, model_name, model_cfg):
        super().__init__(model_name, validate_model(model_cfg))

    def model_target(self):
        return self.cfg['api_model']

    def serve_host(self):
        return urlsplit(self.cfg['base_url']).hostname

    def serve_port(self):
        return urlsplit(self.cfg['base_url']).port or 80

    def build_serve_cmd(self):
        raise LocalError('oMLX is externally owned. Start its reviewed service separately; Kowalski does not launch or stop it.')

    def health_url(self):
        if self.cfg.get('transport') == 'host-relay-v1':
            return self.cfg['base_url'][:-3] + '/relay/attestation'
        return self.cfg['base_url'] + '/models'

    def chat_url(self):
        if self.cfg.get('transport') == 'host-relay-v1':
            raise LocalError('Host relay inference requires the managed OMLXClient contract; raw backend URL access is unsupported.')
        return self.cfg['base_url'] + '/chat/completions'
