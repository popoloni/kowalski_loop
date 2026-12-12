"""Shared original loop modes; watchdog is needed only when WatchMode is used."""
from .base import LoopMode
from .plan_mode import PlanMode
from .continuous_mode import ContinuousMode
from .supervised_mode import SupervisedMode

__all__=['LoopMode','PlanMode','ContinuousMode','SupervisedMode','WatchMode']

def __getattr__(name):
    if name=='WatchMode':
        from .watch_mode import WatchMode
        return WatchMode
    raise AttributeError(name)
