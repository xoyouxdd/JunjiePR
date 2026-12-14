"""Exercise the formal board and screen rendering."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


NODE = shutil.which("node")
ROOT = Path(__file__).parents[1]


@pytest.mark.skipif(not NODE, reason="Node is needed for the real JavaScript renderers")
def test_forecast_shows_unclaimed_meal_badge_on_posts_and_pool_cards():
    script = r"""
const fs=require('fs'),vm=require('vm'),files=JSON.parse(fs.readFileSync(0,'utf8'));
const ctx=vm.createContext({window:{addEventListener:()=>{},matchMedia:()=>({matches:false,addEventListener:()=>{}})},location:{pathname:'/rotation-board'},localStorage:{getItem:()=>null},
  document:{body:{classList:{contains:()=>false}},querySelectorAll:()=>[],getElementById:()=>null,addEventListener:()=>{}},isManager:()=>true});
for(const file of files)vm.runInContext(fs.readFileSync(file,'utf8'),ctx);
vm.runInContext(`
  const p={pid:'1',name:'员工',state:'onpost',start:435,end:826,flags:[],tags:[],canMarkUnclaimedMeal:true};
  const post={key:'A#0',name:'入口',open:true,occ:p.pid};
  const line={id:'A',active:true,posts:[post]};
  RT.data={day:{ruleVersion:2,persons:[p],lines:[line]}};
  const board=()=>forecastLineCard(line,600,true).includes('未休饭');
  const pool=()=>forecastPoolCard(p,'rest',600).includes('未休饭');
  output=[board()];
  post.occ=null;p.state='rest';output.push(pool());
  RT.data.day.personNameMarks={1:{meal:false,away:true}};output.push(pool());
  output.push(forecastNameMarkBadges(RT.data.day,p).includes('出圈'));
  RT.data.day.personNameMarks[1].meal=true;output.push(pool());
  p.mealEligible=true;p.ate=false;
  p.canMarkUnclaimedMeal=false;output.push(pool());
  delete p.canMarkUnclaimedMeal;output.push(pool());
  RT.data.day.personNameMarks[1].meal=false;output.push(pool());
  delete RT.data.day.personNameMarks[1];p.ate=true;output.push(pool());
`,ctx);
process.stdout.write(JSON.stringify(ctx.output));
"""
    files = [str(ROOT / 'app/static/js' / f'rotation-{name}.js') for name in ('common', 'workflow', 'forecast')]
    result = subprocess.run([NODE, '-e', script], input=json.dumps(files), encoding='utf-8', capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [True, True, False, False, True, False, True, False, False]


@pytest.mark.skipif(not NODE, reason="Node is needed for the real JavaScript renderers")
def test_formal_arrival_log_uses_recorded_outcomes():
    script = r"""
const fs=require('fs'),vm=require('vm');
const file=JSON.parse(fs.readFileSync(0,'utf8'));
const ctx=vm.createContext({RT:{},esc:value=>String(value??'')});
vm.runInContext(fs.readFileSync(file,'utf8'),ctx);
vm.runInContext(`
  const log=(type,outcome)=>detailText({type,detail:{reason:'轮岗',outcome}});
  output=[log('pushed_off','done'),log('pushed_off','walkback'),log('pushed_out','away'),log('pushed_out')];
`,ctx);
process.stdout.write(JSON.stringify(ctx.output));
"""
    records = str(ROOT / "app/static/js/rotation-records.js")
    result = subprocess.run([NODE, "-e", script], input=json.dumps(records), encoding="utf-8", capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["轮岗，结束当日轮岗", "轮岗，回休息室确认", "轮岗，出圈", "轮岗"]


@pytest.mark.skipif(not NODE, reason="Node is needed for the real JavaScript renderer")
@pytest.mark.parametrize('state,board_label,screen_label',[
    ('future','待加岗','待加岗'),('matching','等待接替','等待接替'),('preparing','等待接替','等待接替'),
    ('occupied','worker','worker'),('vacant','空岗','空岗'),('cancelled','未开岗','未开岗'),
])
def test_opening_status_is_visible_on_board_and_screen(state, board_label, screen_label):
    script=r"""
const fs=require('fs'),vm=require('vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
let screen=false;
const ctx=vm.createContext({console,window:{addEventListener:()=>{},matchMedia:()=>({matches:false,addEventListener:()=>{}})},location:{pathname:'/rotation-board'},
  sessionStorage:{getItem:()=>null},document:{body:{classList:{contains:()=>screen}},querySelectorAll:()=>[],getElementById:()=>null,addEventListener:()=>{}},input,isManager:()=>true});
for(const file of input.files)vm.runInContext(fs.readFileSync(file,'utf8'),ctx);
vm.runInContext(`
const post={name:'new-post',key:'new-key',open:!['future','cancelled'].includes(input.state),
  openAt:['future','matching','preparing'].includes(input.state)?'10:00':null,opened:input.state!=='future',occ:input.state==='occupied'?'worker':null,
  openingStatus:['matching','preparing'].includes(input.state)?input.state:null};
const line={id:'A1',active:true,posts:[post]};
const day={ruleVersion:2,persons:[{pid:'worker',name:'worker',state:'onpost',start:420,end:830,flags:[],tags:[]}],lines:[line]};
RT.data={day};
output=[forecastLineCard(line,599,true)];
`,ctx);
screen=true;
vm.runInContext('output.push(forecastLineCard(line,599,false));',ctx);
process.stdout.write(JSON.stringify(ctx.output));
"""
    files = [str(ROOT / 'app/static/js' / f'rotation-{name}.js') for name in ('common', 'workflow', 'forecast')]
    result = subprocess.run([NODE, '-e', script], input=json.dumps({'state': state, 'files': files}), encoding='utf-8', capture_output=True)
    assert result.returncode==0,result.stderr
    board, screen = json.loads(result.stdout)
    assert board_label in board
    assert screen_label in screen
    if state in ('future', 'matching', 'preparing'):
        assert '<time>10:00</time>' in board
        assert 'title="计划加岗时间">10:00</time>' in screen
        assert f'>{screen_label}</span>' in screen
        assert '>空岗</span>' not in board and '>空岗</span>' not in screen
