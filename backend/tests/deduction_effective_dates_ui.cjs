'use strict';

const assert = require('node:assert/strict');
const { chromium } = require('./support/browser-runtime.cjs');
const { routeFrontend } = require('./support/frontend-page.cjs');

const INCIDENT = '2026-11-28';
const DECEMBER = '2026-12-03';
const NOVEMBER = '2026-11-30';
const token = 'a'.repeat(64);
const levels = [
  {id:1, code:'STATEMENT', name:'声明', points:1},
  {id:2, code:'MEMO', name:'备忘录', points:3},
  {id:3, code:'WARNING_1', name:'一级警告', points:5},
  {id:4, code:'WARNING_2', name:'二级警告', points:10},
];
const types = [{id:1, code:'OTHER', name:'其他'}];
const attraction = {id:3, name:'示例景点圈'};
const employee = {id:17, name:'示例员工', employee_no:'DEMO17', role_name:'组员', attraction_id:3};
const html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
  + '<link rel="stylesheet" href="/static/css/style.css"><link rel="stylesheet" href="/static/css/workspace-ui.css"><link rel="stylesheet" href="/static/css/workbench.css">'
  + '<main id="app" data-workspace-ui></main><div id="tabs"></div><div id="toast"></div>'
  + '<script type="module" src="/fixture.js"></script></html>';
const startup = [
  "import {app,state} from '/static/js/app/state.js';",
  "import {configureViews,render} from '/static/js/app/context.js';",
  "import {deductionForm,bindDeductionUpgradeHint,bindDeductionV2244} from '/static/js/app/deductions.js';",
  "import {bindEmployeeSearches} from '/static/js/app/employee-picker.js';",
  "import {renderEntries} from '/static/js/app/entries.js';",
  "import {renderDeclarationStatistics} from '/static/js/app/declarations.js';",
  "const register=()=>{app.innerHTML=deductionForm();bindDeductionUpgradeHint();bindEmployeeSearches(app);bindDeductionV2244();app.querySelector('details').open=true;};",
  "configureViews({register,entries:renderEntries,declarationStatistics:renderDeclarationStatistics});",
  "window.openFixture=(role,tab,id)=>{state.me={id:role==='GSM'?5:role==='SUPERVISOR'?6:7,role_code:role,base_role_code:role,permissions:['DECLARATION_STATS_VIEW',role==='GSM'?'DEDUCTION_ALL':role==='SUPERVISOR'?'DEDUCTION_DIRECT':'SYSTEM_ADMIN']};",
  "state.options={deduction_levels:" + JSON.stringify(levels) + ",deduction_types:" + JSON.stringify(types) + ",deduction_effective_date_levels:role==='GSM'?['STATEMENT','MEMO','WARNING_1','WARNING_2']:['STATEMENT']};",
  "if(id)state.declarationRecordFocus={id,month:'2026-12'};state.tab=tab;return render();};",
  "await window.openFixture('GSM','register');",
].join('\n');

async function exercise(browser, width) {
  const page = await browser.newPage({viewport:{width,height:900}, reducedMotion:'reduce'});
  page.setDefaultTimeout(8000);
  await page.clock.setFixedTime(new Date(2026, 11, 3, 12));
  const errors = [], requests = [], registrations = [], corrections = [], records = [];
  let closed = '', actor = 'GSM', warningRate = 5;
  let delayedEntryRefresh;
  const entryPoints = level => level.code==='WARNING_1' ? warningRate : level.points;
  const entryToken = level => level.code==='WARNING_1'&&warningRate===7 ? 'b'.repeat(64) : token;
  page.on('pageerror', error => errors.push(error.stack || error.message));
  await page.route('**/fixture.js', route => route.fulfill({contentType:'text/javascript', body:startup}));
  const blocked = (route, month) => route.fulfill({status:423, json:{detail:{code:'MONTH_CLOSED', month, message:month+' 已月结，不能更正。'}}});

  function payload(record, mode) {
    return {...record, effective_date_correction:{mode,locked:closed===record.deduction_month}};
  }

  await page.route('**/api/**', async route => {
    const request = route.request();
    const {pathname, searchParams:query} = new URL(request.url());
    requests.push(pathname);
    if (pathname === '/api/employee-targets') return route.fulfill({json:{items:[employee],total:1}});
    if (pathname === '/api/scoring/deduction-options') return route.fulfill({json:{levels,types}});
    if (pathname.endsWith('/event-check')) return route.fulfill({json:{records:[]}});
    if (pathname.endsWith('/pending-materials')) return route.fulfill({json:{items:[]}});
    if (pathname.endsWith('/effective-date-preview')) {
      const day = query.get('effective_on'), month = day.slice(0,7);
      if (month === closed) return blocked(route, month);
      const level = levels[Number(query.get('deduction_level_id'))-1];
      return route.fulfill({json:{effective_on:day,month,points:entryPoints(level),confirmation:entryToken(level)}});
    }
    if (pathname === '/api/deductions') {
      const form = await new Request('http://fixture.test/upload', {method:'POST',headers:request.headers(),body:request.postDataBuffer()}).formData();
      const effective = form.get('effective_on'), incident = form.get('occurred_on'), level = levels[Number(form.get('deduction_level_id'))-1];
      if (form.get('effective_date_confirmation') !== entryToken(level)) {
        return route.fulfill({status:409,json:{detail:{code:'DEDUCTION_ENTRY_PREVIEW_CHANGED',message:'计分预览已变化，请重新确认。'}}});
      }
      const points = entryPoints(level);
      registrations.push({actor, effective, incident, level:level.code});
      const record = {
        id:100+registrations.length, record_type:'deduction', employee_id:employee.id, employee_name:employee.name,
        employee_no:employee.employee_no, status:'active', raw_status:'active', business_status:'已生效',
        status_name:'已生效', material_status:'ready', points, actual_points:points, registered_points:points,
        occurred_on:effective, incident_on:incident, deduction_month:effective.slice(0,7), description:'示例材料',
        deduction_type:'其他', deduction_level:level.name, submitted_at:DECEMBER+' 10:00:00', available_actions:[],
        submitter_id:actor==='GSM'?5:6, submitter_name:'示例登记人', attraction_id:3, attraction_name:attraction.name,
        type_id:1, type_name:'其他', level_id:level.id, level_name:level.name, level_code:level.code,
      };
      records.unshift(record);
      return route.fulfill({json:{record}});
    }
    if (pathname === '/api/my-entries') {
      const owner = actor==='GSM'?5:6;
      if (query.get('start_date') === NOVEMBER && delayedEntryRefresh) await delayedEntryRefresh;
      const items = records.filter(row=>row.submitter_id===owner && (!query.get('start_date') || row.occurred_on>=query.get('start_date')) && (!query.get('end_date') || row.occurred_on<=query.get('end_date'))).map(row=>payload(row,'self'));
      return route.fulfill({json:{items,total:items.length,page:1,page_size:100}});
    }
    if (pathname === '/api/declaration-statistics') {
      const month = query.get('month'), rows = records.filter(row=>row.deduction_month===month).map(row=>payload(row,'admin'));
      return route.fulfill({json:{month,total_records:rows.length,employee_count:rows.length?1:0,levels,types,attractions:[attraction],circles:[],statuses:{已生效:rows.length},records:rows}});
    }
    if (pathname.endsWith('/effective-date')) {
      const record = records.find(row=>row.id===Number(pathname.split('/')[3]));
      assert.ok(record);
      if (request.method()==='PATCH') {
        const body = request.postDataJSON();
        corrections.push({actor,id:record.id,...body});
        record.occurred_on=body.effective_on;
        record.deduction_month=body.effective_on.slice(0,7);
        return route.fulfill({json:{record}});
      }
      const effective = query.get('effective_on')||record.occurred_on, month = effective.slice(0,7);
      if (closed===record.deduction_month) return blocked(route,closed);
      if (closed===month) return blocked(route,closed);
      return route.fulfill({json:{
        id:record.id, mode:actor==='SYSTEM_ADMIN'?'admin':'self', employee_name:record.employee_name,
        employee_no:record.employee_no, submitted_at:record.submitted_at, level_name:record.level_name,
        incident_on:record.incident_on, current_effective_on:record.occurred_on, effective_on:effective,
        old_month:record.deduction_month, new_month:month, old_points:record.points, new_points:record.points,
        today:DECEMBER, confirmation:token, revision:record.occurred_on, history:[],
      }});
    }
    throw new Error('Unexpected fixture API: '+pathname);
  });
  const dialog = page.getByRole('dialog');
  const day = dialog.locator('[name=effective_on]');
  const open = async (role, view, id) => {
    actor = role;
    await page.evaluate(([role,view,id])=>openFixture(role,view,id),[role,view,id]);
  };
  const prepare = async level => {
    await page.locator('[data-employee-search]').fill('DEMO17');
    await page.locator('[data-result-index="0"]').click();
    await page.locator('#deductionOccurredOn').fill(INCIDENT);
    await page.locator('#deductionLevelSelect').selectOption(String(level.id));
    await page.locator('[name=description]').fill('隔离测试');
    await page.locator('#deductionSubmit').click();
    await dialog.getByRole('heading',{name:'确认提交扣分'}).waitFor();
    assert.equal(await day.inputValue(),level.code==='STATEMENT'?INCIDENT:DECEMBER);
  };
  const chooseDate = async (date, match) => {
    await day.fill(date);
    await dialog.locator('[data-date-preview]').getByText(match).waitFor();
  };
  const submit = async date => {
    await chooseDate(date, /本条计分月份/);
    await dialog.getByRole('button',{name:'确认提交'}).click();
    await dialog.getByText('扣分生效日：'+date,{exact:false}).waitFor();
  };
  const editButton = id => page.locator('[data-entry-deduction="'+id+'"]:visible [data-correct-deduction-date]');

  try {
    await page.goto(await routeFrontend(page,{html}));
    for (const level of levels) {
      await open('GSM','register');
      await prepare(level);
      if (level.code==='WARNING_1') {
        await chooseDate(DECEMBER, /5\.00/);
        warningRate=7;
        await dialog.getByRole('button',{name:'确认提交'}).click();
        await dialog.locator('[data-date-preview]').getByText(/7\.00/).waitFor();
        assert.equal(registrations.length,2);
        await submit(DECEMBER);
        assert.equal(records[0].points,7);
        await dialog.getByRole('button',{name:'查看登记记录'}).click();
        await editButton(records[0].id).click();
        await dialog.getByRole('heading',{name:'更正扣分日期'}).waitFor();
        records[0].occurred_on='2026-12-02';
        await chooseDate(NOVEMBER, /最新生效日为 2026-12-02/);
        assert.ok(await dialog.getByRole('button',{name:'确认更正'}).isDisabled());
        assert.equal(corrections.length,0);
        await dialog.getByRole('button',{name:'取消'}).click();
        await editButton(records[0].id).click();
        await dialog.getByText(/当前生效日 2026-12-02/).waitFor();
        await chooseDate(NOVEMBER, /本条记录的月度扣分/);
        assert.equal(await dialog.locator('table tbody tr').count(),2);
        assert.ok(await dialog.evaluate(node=>node.scrollWidth===node.clientWidth));
        await dialog.locator('[name=reason]').fill('GSM 自行更正');
        await dialog.getByRole('button',{name:'确认更正'}).click();
        await dialog.waitFor({state:'detached'});
        await page.locator('[data-entry-deduction="'+records[0].id+'"]:visible').getByText(/计分 2026-11/).waitFor();
      } else {
        await submit(DECEMBER);
        await dialog.getByRole('button',{name:'继续登记'}).click();
        await dialog.waitFor({state:'detached'});
      }
    }
    await open('SUPERVISOR','register');
    assert.equal(await page.locator('#deductionLevelSelect option').count(),1);
    closed='2026-11';
    await prepare(levels[0]);
    await dialog.locator('[data-date-preview]').getByText(/已月结/).waitFor();
    assert.ok(await dialog.getByRole('button',{name:'确认提交'}).isDisabled());
    await submit(DECEMBER);
    const supervisorId = records[0].id;
    await dialog.getByRole('button',{name:'查看登记记录'}).click();
    await editButton(supervisorId).click();
    await chooseDate(NOVEMBER, /已月结/);
    assert.ok(await dialog.getByRole('button',{name:'确认更正'}).isDisabled());
    await dialog.getByRole('button',{name:'取消'}).click();
    closed='2026-12';
    await open('SUPERVISOR','entries');
    await editButton(supervisorId).waitFor();
    assert.ok(await editButton(supervisorId).isDisabled());
    await page.getByText('已月结 · 不可更正',{exact:true}).filter({visible:true}).waitFor();
    closed='';
    await open('SUPERVISOR','entries');
    await editButton(supervisorId).click();
    await chooseDate(NOVEMBER, /本条记录的月度扣分/);
    await dialog.locator('[name=reason]').fill('主管自行更正');
    const adminRecord = records.find(record=>record.level_code==='MEMO');
    let finishEntryRefresh;
    delayedEntryRefresh = new Promise(resolve => { finishEntryRefresh = resolve; });
    const entryRefresh = page.waitForRequest(request => {
      const url = new URL(request.url());
      return url.pathname === '/api/my-entries' && url.searchParams.get('start_date') === NOVEMBER;
    });
    try {
      await dialog.getByRole('button',{name:'确认更正'}).click();
      await dialog.waitFor({state:'detached'});
      await entryRefresh;
      await open('SYSTEM_ADMIN','declarationStatistics',adminRecord.id);
    } finally {
      finishEntryRefresh();
      delayedEntryRefresh = null;
    }
    await page.locator('[data-declaration-record="'+adminRecord.id+'"]').getByRole('button',{name:'代为更正扣分日期'}).click();
    await chooseDate(NOVEMBER, /本条记录的月度扣分/);
    await dialog.locator('[name=reason]').fill('管理员代改');
    await dialog.getByRole('button',{name:'确认更正'}).click();
    await dialog.waitFor({state:'detached'});
    await page.locator('[data-declaration-record="'+adminRecord.id+'"]').getByText(/绩效月份 2026-11/).waitFor();
    assert.deepEqual(registrations.map(row=>row.level),['STATEMENT','MEMO','WARNING_1','WARNING_2','STATEMENT']);
    assert.deepEqual(corrections.map(row=>row.actor),['GSM','SUPERVISOR','SYSTEM_ADMIN']);
    assert.ok(corrections.every(row=>row.effective_on===NOVEMBER && row.confirmation===token));
    assert.deepEqual(errors,[]);
  } catch (error) {
    console.error({errors, requests, toast:await page.locator('#toast').textContent()});
    throw error;
  } finally {
    await page.close();
  }
}

(async()=>{
  const browser = await chromium.launch({channel:'msedge',headless:true});
  try {
    for (const width of [1280,320]) {
      await exercise(browser,width);
      console.log('Deduction date workflow passed at '+width+'px');
    }
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
