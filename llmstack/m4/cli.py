"""Deprecated command names; all configuration and execution are unified."""
import sys
from llmstack.managed_config import load_config
from llmstack.managed_control import dispatch
from .common import LocalError


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if '--config' in args:
        raise LocalError('Separate M4 configs are retired. Use llmstack_config.json and normal Kowalski commands.')
    if not args or args[0] in ('-h','--help'):
        print('Use llmstack model list/use, run, dashboard, interactive, probe, fetch-evals and eval. Only llmstack_config.json is read.')
        return 0
    cfg=load_config()
    command=args.pop(0)
    if command=='init':
        raise LocalError('No separate M4 initialization. Edit the supplied llmstack_config.json.')
    if '--model' in args:
        at=args.index('--model'); name=args[at+1]; del args[at:at+2]
        if name!=cfg['active_model']: raise LocalError('Use llmstack model use while stopped; one-off model overrides are retired.')
    if command=='models': command='model';args=['list',*args]
    if command=='claude': command='interactive'
    print('Compatibility alias: using llmstack_config.json and the common managed session.', file=sys.stderr)
    return dispatch(cfg,command,args)
