game.onMove=()=>{if(game.pellets.delete(`${game.player.x},${game.player.y}`))game.score+=10;game.checkContact();if(game.status==='playing'&&game.pellets.size===0)game.status='won';};
