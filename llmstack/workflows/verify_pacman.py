"""Independent functional checker. No model inference; generated JS is executed.

Run only with an explicitly reviewed plan in a disposable account. A sandboxed,
network-disabled browser is not a complete OS-isolation proof.
"""
import argparse
from collections import deque
import json
from pathlib import Path
import sys

MAP=["#########","#.......#","#.###.#.#","#...#...#","#.#.###.#","#.......#","#########"]


def verify(path,stage,browser_path=None):
    from playwright.sync_api import sync_playwright
    raw=Path(path).read_text()
    if not raw.strip() or len(raw.encode())>131072:raise AssertionError('Missing or oversized index.html')
    errors=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,chromium_sandbox=True,executable_path=browser_path)
        try:
            context=browser.new_context(offline=True,service_workers='block',accept_downloads=False)
            page=context.new_page();page.set_default_timeout(5000)
            page.on('pageerror',lambda e:errors.append(str(e)))
            # An about:blank document cannot navigate to local filesystem/server
            # contents. Preserve the documented ?test=1 query for timer control.
            context.route('**/*', lambda r: r.abort())
            def load():
                page.goto('about:blank?test=1')
                page.set_content(raw, wait_until='load', timeout=5000)
            load()
            state=lambda:page.evaluate('({map:game.map,player:game.player,pellets:Array.from(game.pellets),score:game.score,status:game.status,paused:game.paused,ghost:game.ghost})')
            s=state();assert s['map']==MAP,'Wrong fixed map'
            assert s['player']=={'x':1,'y':1},'Wrong player start'
            assert s['score']==0 and s['status']=='playing','Wrong initial state'
            assert page.locator('#gameCanvas').count()==1,'Missing canvas'
            assert page.evaluate("""() => {
                const c=document.getElementById('gameCanvas'), d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;
                const colors=new Set(); for(let i=0;i<d.length;i+=4) if(d[i+3]) colors.add(`${d[i]},${d[i+1]},${d[i+2]}`);
                return colors.size >= 3;
            }"""),'Canvas lacks distinct visible maze/player/pellet rendering'
            if stage>=2:
                page.keyboard.press('ArrowLeft');assert state()['player']=={'x':1,'y':1},'Wall collision'
                page.keyboard.press('ArrowRight');assert state()['player']=={'x':2,'y':1},'Arrow movement'
            if stage>=3:
                assert state()['score']==10,'Pellet did not add 10'
                page.evaluate('move(-1,0);move(1,0)');assert state()['score']==10,'Pellet counted twice'
                # Walk the full connected maze using legal moves, with timers disabled.
                if stage>=4:page.evaluate('game.ghost=null')
                current=(2,1)
                targets=[(x,y) for y,row in enumerate(MAP) for x,c in enumerate(row) if c!='#' and (x,y)!=(1,1)]
                for target in targets:
                    queue=deque([(current,[])]);seen={current};pathmoves=None
                    while queue:
                        cell,moves=queue.popleft()
                        if cell==target:pathmoves=moves;break
                        for dx,dy in [(1,0),(-1,0),(0,1),(0,-1)]:
                            nxt=(cell[0]+dx,cell[1]+dy)
                            if 0<=nxt[1]<len(MAP) and 0<=nxt[0]<len(MAP[0]) and MAP[nxt[1]][nxt[0]]!='#' and nxt not in seen:
                                seen.add(nxt);queue.append((nxt,moves+[(dx,dy)]))
                    assert pathmoves is not None,'Disconnected maze'
                    for dx,dy in pathmoves:page.evaluate('([dx,dy])=>move(dx,dy)',[dx,dy])
                    current=target
                assert state()['status']=='won' and not state()['pellets'],'Missing win behavior'
            if stage>=4:
                load();before=state()['ghost'];assert before=={'x':7,'y':5},'Wrong ghost start'
                page.evaluate('tickGhost()');after=state()['ghost']
                assert abs(after['x']-before['x'])+abs(after['y']-before['y'])==1 and MAP[after['y']][after['x']]!='#','Illegal ghost move'
                page.evaluate('game.player={...game.ghost};tickGhost()');assert state()['status']=='lost','Missing contact loss'
            if stage>=5:
                page.click('#restart');assert state()['score']==0 and state()['status']=='playing' and state()['player']=={'x':1,'y':1},'Restart failed'
                page.click('#pause');assert state()['paused'] is True,'Pause failed'
                before=state();page.keyboard.press('ArrowRight');page.evaluate('tickGhost()');after=state()
                assert before['player']==after['player'] and before['ghost']==after['ghost'],'Pause did not freeze movement'
                page.keyboard.press('Space');assert state()['paused'] is False,'Space did not resume'
                page.keyboard.press('ArrowRight');page.keyboard.press('r');assert state()['score']==0 and state()['player']=={'x':1,'y':1},'R did not restart'
            assert not errors,'JavaScript errors: '+str(errors)
            return {'passed':True,'stage':stage,'checks':'cumulative state/keyboard/collision/score/controls','manual_gameplay_review':'pending'}
        finally:browser.close()


def main():
    p=argparse.ArgumentParser();p.add_argument('--file',type=Path,required=True);p.add_argument('--stage',type=int,choices=range(1,6),required=True);p.add_argument('--browser',help='Explicit existing Chromium path for verifier validation only');a=p.parse_args()
    try:report=verify(a.file,a.stage,a.browser)
    except Exception as e:print(json.dumps({'passed':False,'error':str(e),'stage':a.stage}));return 1
    print(json.dumps(report));return 0

if __name__=='__main__':raise SystemExit(main())
