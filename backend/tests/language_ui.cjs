// Real shell, synthetic users and responses. No backend, production data or writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium, webkit} = require('./support/browser-runtime.cjs');
const {routeFrontend, staticRoot} = require('./support/frontend-page.cjs');

const shell = file => fs.readFileSync(path.join(staticRoot,file),'utf8').replaceAll('__STATIC_CACHE_VERSION__','language-test');
const options = {
  recognition_venues:[{id:3,name:'测试景点'}], attractions:[{id:3,name:'测试景点'}],
  recognition_types:[{id:7,code:'safety',name:'安全'}], deduction_types:[],
};
const news = {id:3,title:'搜索',summary:'登录工作台',category:'通知',scope_label:'测试范围',
  version:1,current_version:1,status:'published',effective:true,attachments:[],confirmation_level:1,
  receipt:{status:'pending'},published_at:'2026-10-11',updated_at:'2026-10-11'};
const data = {
  '/api/me':{id:5,name:'保存',employee_no:'T1001',role_name:'CM',role_code:'CM',
    base_role_code:'CM',permissions:['SELF_RECOGNITION'],attraction_id:3,attraction_name:'测试景点'},
  '/api/options':options, '/api/recognizers':[], '/api/scoring/recognition-options':options.recognition_types,
  '/api/dashboard':{records:[],category_scores:{}}, '/api/activity-points/me':{earned:4,total:0,items:[]},
  '/api/recognition-inbox':{unread_count:0,items:[],total:0,page:1,page_size:10},
  '/api/action-center':{items:[],total:0,month:'2026-10'}, '/api/deduction-upgrades/recovery':{items:[]},
  '/api/announcements/options':{categories:[],counts:{pending:1,messages:0},initial_page:{items:[news],total:1,pages:1}},
  '/api/export-tasks':{items:[]}, '/api/changelog/announcement':{read:true},
  '/api/changelog':{app_version:'1.2.3',version_count:45,releases:[]},
  '/api/about-system':{maintainers:'关闭',feedback:'搜索',can_edit:false},
};

async function run(browser,width) {
  const context=await browser.newContext({viewport:{width,height:width===320?568:844},reducedMotion:'reduce'});
  const page=await context.newPage();
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**', route=>{
    const url=new URL(route.request().url());
    if (route.request().method()!=='GET'||!data[url.pathname]) errors.push(route.request().method()+' '+url.pathname);
    return route.fulfill({json:data[url.pathname]||{}});
  });
  const root=await routeFrontend(page,{html:shell('index.html')});
  await page.route(root+'?*', route=>route.fulfill({contentType:'text/html',body:shell('index.html')}));
  await page.route(root+'login', route=>route.fulfill({contentType:'text/html',body:shell('login.html')}));
  const mobile=width<=760;
  const dialog=page.locator('[data-about-dialog]');
  async function openAbout() {
    if(mobile)await page.locator('[data-open-more]').click();
    await page.locator('[data-open-about]:visible').click();
    await dialog.locator('[data-about-version]').filter({hasText:'1.2.3'}).waitFor();
    await dialog.locator('[data-about-maintainers]').filter({hasText:'关闭'}).waitFor();
  }
  async function choose(lang) {
    const button=dialog.locator('[data-language="'+lang+'"]');
    await button.click();
    await page.locator('html[lang="'+lang+'"] .about-language [aria-pressed="true"][data-language="'+lang+'"]').waitFor();
    assert.equal(await dialog.locator('[data-about-feedback]').textContent(),'搜索');
    assert.equal(await dialog.locator('[data-about-maintainers]').textContent(),'关闭');
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth));
  }
  const checkLayout=async name=>{
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+' horizontal overflow '+width);
    if(process.env.LANGUAGE_PREVIEW){
      await page.screenshot({path:path.join(process.env.LANGUAGE_PREVIEW,name+'-'+width+'.png')});
    }
  };
  const navigate=async tab=>{
    if(!await page.locator('[data-tab="'+tab+'"]:visible').count())await page.locator('[data-open-more]').click();
    await page.locator('[data-tab="'+tab+'"]:visible').click();
  };
  await page.goto(root);
  await page.locator('.personal-center').waitFor();
  await openAbout();
  assert.equal(await dialog.locator('#aboutSystemTitle').textContent(),'关于系统');
  assert.equal(await dialog.locator('[data-language="zh-CN"]').getAttribute('aria-pressed'),'true');
  await checkLayout('about-zh');
  if(width===390) {
    // Simulate the language file failing once, then allow an ordinary retry.
    await page.route('**/language-en.json*',route=>route.fulfill({status:503}),{times:1});
    await dialog.locator('[data-language="en"]').click();
    await dialog.locator('[data-language-status]').filter({hasText:'英语加载失败'}).waitFor();
    assert.equal(await page.locator('html').getAttribute('lang'),'zh-CN');
    assert.equal(await page.evaluate(()=>localStorage.getItem('junjiepr.language')),null);
  }
  await choose('en');
  assert.equal(await dialog.locator('#aboutSystemTitle').textContent(),'About');
  assert.equal(await dialog.locator('[data-about-version]').textContent(),'Version 1.2.3');
  assert.equal(await dialog.locator('[data-about-close]').getAttribute('aria-label'),'Close About');
  await checkLayout('about-en');
  await dialog.locator('summary').click();
  assert.equal(await dialog.locator('li strong').first().textContent(),'July 2026 · Pilot launch');
  await page.keyboard.press('Escape');
  await page.locator('.personal-score-main h2').filter({hasText:'Recognition this month'}).waitFor();
  assert.equal(await page.locator('.personal-profile-main h2').innerText(),'保存');
  await checkLayout('home');
  await navigate('actionCenter');
  await page.locator('.action-center-empty').filter({hasText:'You’re all caught up'}).waitFor();
  await checkLayout('tasks');
  await page.reload();
  await page.locator('.workbench-heading h1').filter({hasText:'Today’s work'}).waitFor();
  await page.locator('#refreshActionCenter').click();
  await page.locator('.action-center-empty').filter({hasText:'You’re all caught up'}).waitFor();
  await navigate('announcements');
  await page.locator('[data-ann-card]').waitFor();
  assert.equal(await page.locator('#ann-tab-pending span').first().textContent(),'Pending');
  assert.equal(await page.locator('.announcement-search input').getAttribute('placeholder'),'Search notices');
  assert.equal(await page.locator('.announcement-card-main h3').innerText(),'搜索');
  assert.equal(await page.locator('.announcement-card-main p').textContent(),'登录工作台');
  await checkLayout('news');
  await navigate('register');
  const input=page.locator('[name=content]').first();
  await input.fill('搜索');
  await page.locator('option[value="7"]').first().waitFor({state:'attached'});
  assert.equal(await input.getAttribute('placeholder'),'Up to 20 characters');
  await checkLayout('entry');
  // Labels and validity messages must change without mutating business keys.
  const fixture = page.locator('#language-runtime-fixture');
  await page.evaluate(async () => {
    const section = document.createElement('section');
    section.id = 'language-runtime-fixture';
    section.innerHTML = '<select><option>已确认</option><option value="pending">待复核</option></select>'+
      '<input placeholder="开始日期"><textarea placeholder="结束日期">保存</textarea>'+
      '<p translate="no">撤销最近一次写入？</p><div role="alert"></div>'+
      '<table><tr><td data-label="员工号">保存</td></tr></table>';
    document.body.append(section);
    const map = JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
    const {setUiValidity} = await import(map['./static/js/language.js']);
    setUiValidity(section.querySelector('input'),'两次输入的新密码不一致');
    section.querySelector('[role=alert]').textContent =
      '该员工已存在 2026-10-01 至 2026-10-03 的缺勤登记；日期有交集，不能重复提交。请先作废或更正原记录后再登记。';
  });
  const optionsInForm=fixture.locator('select');
  assert.deepEqual(await optionsInForm.evaluate(el=>[el.value,...Array.from(el.options,x=>x.label)]),
    ['已确认','Confirmed','Pending review']);
  assert.equal(await fixture.locator('input').evaluate(el=>el.validationMessage),'The new passwords do not match.');
  assert.equal(await fixture.locator('textarea').inputValue(),'保存');
  assert.equal(await fixture.locator('textarea').getAttribute('placeholder'),'End date');
  assert.equal(await fixture.locator('p').textContent(),'撤销最近一次写入？');
  assert.equal(await fixture.locator('td').getAttribute('data-label'),'Employee ID');
  assert.match(await fixture.locator('[role=alert]').textContent(),/2026-10-01 to 2026-10-03\. Dates cannot overlap/);
  await fixture.locator('[role=alert]').evaluate(el=>el.firstChild.data='操作过于频繁，请稍候再试。');
  assert.equal(await fixture.locator('[role=alert]').textContent(),'Too many requests. Please try again later.');
  const messages=await page.evaluate(()=>[
    '恢复此版本？今天 06:30 前的修改会同步到当天，未来日期照常同步。',
    '将 2026-10-10 草稿带入 2026-10-11 重新核对？不会直接写入。',
    '数据刚刚被其他操作更新，请刷新页面确认最新状态后再试。',
    '2026年10月13日','FZ · 月度回忆','珍藏于 2026年10月',
    '当前输入将单独存入待处理草稿。\n确定放弃这份未提交草稿？',
    '要是早上没顾上吃东西，希望你过一会儿就能吃上一口热乎的。',
  ].map(window.FZLanguage.text));
  assert.doesNotMatch(messages.join(' '),/[一-龥]/);
  assert.match(messages[1],/2026-10-10.*2026-10-11/);
  assert.match(messages[2],/Refresh/);
  assert.equal(messages[3],'Oct 13, 2026');
  if(width===390) {
    const formats=Object.keys(JSON.parse(shell('js/language-en.json')).$formats);
    const failures=await page.evaluate(patterns=>{
      const translate=window.FZLanguage.text;
      return patterns.filter(pattern=>{
        const values=[];
        const message=pattern.replace(/\{(\d+)\}/g,(_,i)=>{
          const value=String(823+Number(i));
          values.push(value);
          return value;
        });
        const result=translate(message);
        return /[一-龥]/.test(result)||values.some(value=>!result.includes(value));
      });
    },formats);
    assert.deepEqual(failures,[],'Untranslated templates or missing variables');
    assert.deepEqual(await page.evaluate(()=>[
      '全部景点圈 · 2026-11 月结','来自 保存 的回复','保存 · 2026-12 · 2分',
      '已使用秋日金。当前浏览器会记住你的选择。',
    ].map(window.FZLanguage.text)),[
      'All attraction circles · Close 2026-11','Reply from 保存','保存 · 2026-12 · 2 pts',
      'Applied Autumn gold. This browser will remember your choice.',
    ]);
  }
  await openAbout();
  await choose('zh-CN');
  await page.keyboard.press('Escape');
  assert.deepEqual(await optionsInForm.evaluate(el=>[el.value,el.options[0].hasAttribute('label'),el.options[1].label]),
    ['已确认',false,'待复核']);
  assert.equal(await fixture.locator('input').evaluate(el=>el.validationMessage),'两次输入的新密码不一致');
  assert.equal(await fixture.locator('td').getAttribute('data-label'),'员工号');
  assert.equal(await fixture.locator('[role=alert]').textContent(),'操作过于频繁，请稍候再试。');
  await fixture.evaluate(el=>el.remove());
  assert.equal(await input.inputValue(),'搜索');
  assert.equal(await input.getAttribute('placeholder'),'请输入20字以内的认可内容');
  assert.equal(await page.locator('[name=recognition_type_id]').first().inputValue(),'7');
  await openAbout();
  await choose('en');
  await page.keyboard.press('Escape');
  assert.equal(await input.inputValue(),'搜索');
  assert.equal(await page.locator('[name=recognition_type_id]').first().inputValue(),'7');
  if(width===390) {
    const login=await page.context().newPage();
    await login.goto(await routeFrontend(login,{html:shell('login.html'),pathname:'/login'}));
    await login.locator('html[lang=en]').waitFor();
    await login.evaluate(()=>localStorage.setItem('junjiepr.language','zh-CN'));
    await page.locator('html[lang=zh-CN]').waitFor();
    assert.equal(await input.inputValue(),'搜索');
    await login.evaluate(()=>localStorage.setItem('junjiepr.language','en'));
    await page.locator('html[lang=en]').waitFor();
    await login.close();
  }
  await page.goto(root+'login');
  await page.locator('#loginForm [type=submit]').filter({hasText:'Sign in'}).waitFor();
  await page.locator('[data-password-toggle]').click();
  assert.equal(await page.locator('[data-password-toggle]').getAttribute('aria-label'),'Hide password');
  await checkLayout('login');
  if(width===320) {
    await page.addInitScript(()=>Object.defineProperty(window,'localStorage',{get(){throw new Error('blocked');}}));
    await page.goto(root+'?view=password');
    await page.locator('#passwordPageForm').waitFor();
    await openAbout();
    await choose('en');
    assert.match(await dialog.locator('[data-language-status]').textContent(),/this page only/);
    await page.keyboard.press('Escape');
    await page.locator('#passwordPageForm button').filter({hasText:'Save password'}).waitFor();
    await checkLayout('password');
  }
  assert.deepEqual(errors,[]);
  await context.close();
  console.log('PASS language',width);
}

(async()=>{
  const browser=await (process.env.FRONTEND_TEST_ENGINE==='webkit'
    ? webkit.launch({headless:true}) : chromium.launch({channel:'msedge',headless:true}));
  try {for(const width of [390,320,820,1366])await run(browser,width);}
  finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
