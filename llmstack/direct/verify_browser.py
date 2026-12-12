"""Fixed cumulative browser checks. Only run with explicit generated-JavaScript consent.

Network disabled, fresh nonpersistent browser context, no file:// or host-directory
server. Chromium sandbox requested; software 2D canvas avoids GPU startup/context
loss in headless checks. Process timeout is enforced by the caller.
This is not a formal security audit or a complete gameplay test.
"""
from __future__ import annotations
import argparse
from collections import deque
import json
import os
from pathlib import Path
import sys
from .taskpack import MAP,TILE

CSP="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; worker-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"


def _launch_options(executable):
    # This verifier checks 2D pixels and game behavior, not GPU performance.
    # Keep the browser sandbox enabled and render the canvas in software on
    # every host, including macOS headless Chromium's first launch.
    opts={'headless':True,'chromium_sandbox':True,
          'args':['--disable-accelerated-2d-canvas']}
    executable = executable or os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH')
    if executable:opts['executable_path']=executable
    return opts


def browser_doctor(*,executable=None):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser=pw.chromium.launch(**_launch_options(executable))
        try:
            context=browser.new_context(offline=True,service_workers='block',accept_downloads=False)
            page=context.new_page();page.goto('about:blank')
            page.set_content('<p>local verifier ready</p><canvas width="2" height="2"></canvas>')
            canvas=page.evaluate("""() => {
                const ctx=document.querySelector('canvas').getContext('2d');
                if(!ctx)return {context_lost:true,pixel:[]};
                ctx.fillStyle='#214dcc';ctx.fillRect(0,0,2,2);
                return {context_lost:ctx.isContextLost(),pixel:Array.from(ctx.getImageData(0,0,1,1).data)};
            }""")
            canvas_verified=not canvas['context_lost'] and canvas['pixel']==[33,77,204,255]
            return {'passed':page.inner_text('p')=='local verifier ready' and canvas_verified,
                    'canvas_verified':canvas_verified,'canvas_evidence':canvas,'browser_version':browser.version,
                    'chromium_sandbox_requested':True,'model_inference':False}
        finally:browser.close()


def route_path(start,finish):
    q=deque([(start,[])])
    seen={start}
    while q:
        (x,y),p=q.popleft()
        if (x,y)==finish:return p
        for dx,dy in ((1,0),(0,1),(-1,0),(0,-1)):
            nx,ny=x+dx,y+dy
            if 0<=ny<len(MAP) and 0<=nx<len(MAP[0]) and MAP[ny][nx]!='#' and (nx,ny) not in seen:
                seen.add((nx,ny));q.append(((nx,ny),p+[(dx,dy)]))
    raise ValueError('No route in verifier map')


def verify(html_path,stage,out_dir,*,executable=None):
    from playwright.sync_api import sync_playwright
    html_path,out_dir=Path(html_path),Path(out_dir)
    html=html_path.read_text(encoding='utf-8')
    report={'stage':stage,'passed':False,'checks':[],'errors':[],'network_attempts':[],
            'scope':'fixed cumulative DOM/canvas/state/keyboard checks; manual gameplay review still required'}
    out_dir.mkdir(parents=True,exist_ok=True)
    def check(name,fn):
        try:
            fn();report['checks'].append({'name':name,'passed':True})
        except Exception as e:report['checks'].append({'name':name,'passed':False,'error':str(e)[:1200]})
    def require(value,message):
        if not value:raise AssertionError(message)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(**_launch_options(executable))
        try:
            context=browser.new_context(offline=True,service_workers='block',accept_downloads=False,
                                        viewport={'width':500,'height':640})
            def block(route):
                report['network_attempts'].append(route.request.url[:120]);route.abort()
            context.route('**/*',block)
            page=context.new_page();page.set_default_timeout(2500)
            page.on('pageerror',lambda e:report['errors'].append(str(e)[:1000]))
            page.on('dialog',lambda d:d.dismiss())
            html=html.replace('<head>','<head><meta http-equiv="Content-Security-Policy" content="'+CSP+'">',1)
            page.set_content(html,wait_until='load',timeout=5000)
            report['browser_version']=browser.version
            def state():return page.evaluate("""() => ({map:game.map,player:{...game.player},ghost:{...game.ghost},score:game.score,status:game.status,paused:game.paused,pellets:[...game.pellets],ghostEnabled:game.ghostEnabled})""")
            initial=state()
            # Save the rendered page before exercising the game.
            page.screenshot(path=str(out_dir/'render.png'),full_page=True)
            def scene():
                require(page.locator('canvas').count()==1,'Exactly one canvas required')
                require(not page.evaluate('() => ctx.isContextLost()'),'Canvas rendering context was lost')
                require(initial['map']==MAP,'Map changed from task fixture')
                require(initial['player']=={'x':1,'y':1},'Incorrect player spawn')
                require(len(initial['pellets'])==sum(row.count('.') for row in MAP),'Incorrect initial pellets')
                pixels=page.evaluate("""() => [[16,16],[48,48],[80,48]].map(([x,y])=>Array.from(ctx.getImageData(x,y,1,1).data))""")
                wall,player,pellet=pixels
                require(wall[2]>80 and wall[2]>wall[0],f'Walls not visibly blue: {wall}')
                require(player[0]>120 and player[1]>100 and player[2]<150,f'Player not visibly yellow: {player}')
                require(pellet[0]>120 and pellet[1]>100,f'Pellet not visible at expected cell: {pellet}')
            check('static maze, player and pellets',scene)
            if stage>=4:
                before=state()['ghost'];page.wait_for_timeout(370);after=state()['ghost']
                check('ghost advances on real interval',lambda:require(before!=after,'Timer did not advance ghost'))
            page.evaluate('() => {if(game.timer!==null)clearInterval(game.timer);game.resetBase();game.draw();}')
            if stage>=2:
                def movement():
                    page.keyboard.press('ArrowRight');require(state()['player']=={'x':2,'y':1},'ArrowRight did not move one tile')
                    page.keyboard.press('ArrowDown');require(state()['player']=={'x':2,'y':1},'Player crossed wall')
                    page.keyboard.press('ArrowLeft');require(state()['player']=={'x':1,'y':1},'ArrowLeft did not return')
                    require(page.evaluate('() => game.move(2,0)') is False,'Non-cardinal step accepted')
                check('keyboard movement and wall collision',movement)
            if stage>=3:
                def pellets():
                    page.evaluate('() => {game.resetBase();game.draw();}')
                    for key in ('ArrowRight','ArrowLeft','ArrowRight'):page.keyboard.press(key)
                    require(state()['score']==10,'Revisiting pellet changed score')
                    require('2,1' not in state()['pellets'],'Collected pellet still exists')
                    # Isolate pellet logic from the later ghost collision feature.
                    page.evaluate('() => {game.resetBase();game.ghost={x:-1,y:-1};}')
                    position=(1,1)
                    for y,row in enumerate(MAP):
                        for x,c in enumerate(row):
                            if c=='.':
                                steps=route_path(position,(x,y))
                                page.evaluate('(steps)=>{for(const [dx,dy] of steps)game.move(dx,dy);}',steps)
                                position=(x,y)
                    s=state();require(s['score']==10*sum(row.count('.') for row in MAP),'Total pellet score incorrect')
                    require(s['status']=='won' and not s['pellets'],'All pellets did not win')
                    old=s['player'];page.keyboard.press('ArrowLeft');require(state()['player']==old,'Movement continued after win')
                check('collect once, full maze route, win and stopped movement',pellets)
            if stage>=4:
                def ghost():
                    page.evaluate('() => {game.resetBase();game.tickGhost();}')
                    s=state();g=s['ghost'];require(s['ghostEnabled'] is True,'Ghost not enabled')
                    require(abs(g['x']-7)+abs(g['y']-5)==1,'Ghost must move one cardinal tile')
                    require(MAP[g['y']][g['x']]!='#','Ghost crossed a wall')
                    page.evaluate('() => {game.resetBase();game.ghost={x:2,y:1};game.move(1,0);}')
                    require(state()['status']=='lost','Player contact did not lose')
                    page.evaluate('() => {game.resetBase();game.ghost={x:2,y:1};game.tickGhost();}')
                    require(state()['status']=='lost','Ghost contact did not lose')
                check('legal ghost steps and collision in both directions',ghost)
            if stage>=5:
                def controls():
                    page.locator('#restart').click();s=state()
                    require(s['score']==0 and s['status']=='playing' and s['player']=={'x':1,'y':1},'Restart did not reset game')
                    require(len(s['pellets'])==sum(row.count('.') for row in MAP),'Restart did not restore pellets')
                    page.keyboard.press('Space');require(state()['paused'] is True,'Space did not pause')
                    p,g=state()['player'],state()['ghost']
                    page.keyboard.press('ArrowRight');page.evaluate('() => game.tickGhost()')
                    require(state()['player']==p and state()['ghost']==g,'Game moved while paused')
                    page.keyboard.press('Space');page.keyboard.press('ArrowRight');require(state()['score']==10,'Resume failed')
                    page.keyboard.press('r');require(state()['score']==0 and state()['player']=={'x':1,'y':1},'R did not restart')
                    require('arrow' in page.inner_text('#help').lower(),'Visible control help missing')
                check('pause/resume and button/keyboard restart',controls)
            check('no JavaScript runtime errors',lambda:require(not report['errors'],'; '.join(report['errors'])))
            check('no external requests',lambda:require(not report['network_attempts'],'External request attempted'))
            report['passed']=bool(report['checks']) and all(c['passed'] for c in report['checks'])
        finally:browser.close()
    return report


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--html',type=Path);p.add_argument('--stage',type=int,choices=range(1,6));p.add_argument('--out',type=Path,required=True)
    p.add_argument('--doctor',action='store_true');p.add_argument('--allow-browser-execution',action='store_true')
    a=p.parse_args(argv)
    if not a.doctor and (not a.allow_browser_execution or not a.html or not a.stage):p.error('A stage/file and explicit --allow-browser-execution are required.')
    try:report=browser_doctor() if a.doctor else verify(a.html,a.stage,a.out.parent)
    except Exception as e:report={'passed':False,'infrastructure_error':str(e),'exception_type':type(e).__name__}
    a.out.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return 0 if report['passed'] else 1

if __name__=='__main__':raise SystemExit(main())
