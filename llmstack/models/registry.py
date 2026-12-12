import copy

from .dflash import DFlashBackend
from .mlx import MLXBackend
from .turboquant import TurboQuantBackend
from .m4_native import PackedBonsaiBackend, LlamaCppIQ2Backend
from .omlx import OMLXBackend


from .official_catalog import OFFICIAL_LIBRARY_MODELS


DEFAULT_MODELS = copy.deepcopy(OFFICIAL_LIBRARY_MODELS)


BACKEND_BY_TYPE = {
    "omlx": OMLXBackend,
    "mlx_packed": PackedBonsaiBackend,
    "llamacpp_iq2": LlamaCppIQ2Backend,
    "dflash": DFlashBackend,
    "mlx": MLXBackend,
    "turboquant": TurboQuantBackend,
}


def load_model_registry(config):
    models = config.get("models")
    if isinstance(models, dict) and models:
        return models
    return copy.deepcopy(DEFAULT_MODELS)


def active_model_name(config, registry=None):
    registry = registry or load_model_registry(config)
    active = config.get("active_model")
    if active in registry:
        return active
    return next(iter(registry.keys()))


def build_backend(model_name, model_cfg):
    backend_type = str(model_cfg.get("type") or "dflash")
    cls = BACKEND_BY_TYPE.get(backend_type)
    if cls is None:
        raise ValueError(f"Unsupported backend type '{backend_type}' for model '{model_name}'")
    if not model_cfg.get("target"):
        raise ValueError(f"Model '{model_name}' is missing 'target'")
    return cls(model_name=model_name, model_cfg=model_cfg)


def load_active_backend(config):
    registry = load_model_registry(config)
    model_name = active_model_name(config, registry)
    model_cfg = copy.deepcopy(registry[model_name])
    backend_type = str(model_cfg.get("type") or "").strip().lower()

    # Priority: model-local < global backend_stability_* < type-specific *_stability_*
    profile = config.get("backend_stability_profile")
    type_profile = config.get(f"{backend_type}_stability_profile") if backend_type else None
    if type_profile:
        profile = type_profile
    if profile:
        model_cfg["stability_profile"] = profile

    merged_overrides = dict(model_cfg.get("stability_overrides") or {})
    global_overrides = config.get("backend_stability_overrides")
    if isinstance(global_overrides, dict) and global_overrides:
        merged_overrides.update(global_overrides)
    type_overrides = config.get(f"{backend_type}_stability_overrides") if backend_type else None
    if isinstance(type_overrides, dict) and type_overrides:
        merged_overrides.update(type_overrides)
    if merged_overrides:
        model_cfg["stability_overrides"] = merged_overrides

    model_cfg["serve_host"] = config.get("local_host")
    model_cfg["serve_port"] = int(config.get("inference_port", 8787))
    model_cfg["inference_health_url"] = config.get("inference_health_url")
    model_cfg["inference_chat_url"] = config.get("inference_chat_url")
    model_cfg["headroom_chat_url"] = config.get("headroom_chat_url")

    backend = build_backend(model_name, model_cfg)
    return model_name, backend, registry
